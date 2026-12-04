"""Адаптер jRCT на фикстурах выдачи и карточки."""

import pytest

from parsers.domains.jrct import (_build, collect_trials, en_date, parse_detail, parse_list,
                                   search_params)

from helpers import FakeResponse, load_fixture, scripted_fetcher

LIST = load_fixture("jrct_list.html")
DETAIL = load_fixture("jrct_detail.html")
BLOCKED_BODY = "<html><H1>403 ERROR</H1><P>Request blocked.</P></html>"


@pytest.mark.parametrize("value, expected", [
    ("Nov. 25, 2026", "2026-11-25"), ("July. 24, 2026", "2026-07-24"), ("Sept. 3, 2025", "2025-09-03"),
    ("не дата", None), ("", None),
])
def test_en_date(value, expected):
    assert en_date(value) == expected


def test_parse_list_reads_counter_and_rows():
    total, rows = parse_list(LIST)
    assert total == 63 and len(rows) == 3
    first = rows[0]
    assert first["id"] == "jRCT2031260590"
    assert first["status"] == "Recruiting"
    assert first["modified"] == "2026-11-17"
    assert "Phase 1" in first["title"] and "Prostate Cancer" in first["condition"]


def test_parse_list_on_page_without_table():
    assert parse_list("<html><body>ничего</body></html>") == (None, [])


def test_parse_detail_reads_fields_and_skips_private_tables():
    fields = parse_detail(DETAIL)
    assert fields["Trial ID"] == "jRCT2071260115"
    assert fields["Primary Sponsor"] == "BioNTech SE"
    assert fields["Date of registration"] == "Nov. 25, 2026"
    assert fields["Target sample size"] == "59"
    assert fields["Secondary ID(s)"] == "NCT07365995"
    assert fields["Study Design: allocation"] == "randomized controlled trial"
    assert not any(k.startswith(("Contact for", "Name of Certified")) for k in fields)
    assert fields["affiliations"] == []  # контактные блоки из фикстуры вырезаны
    assert fields["funding"] == ["DualityBio, Inc."]  # все источники финансирования, отдельным списком


def test_contact_blocks_yield_organisations_but_never_people():
    page = """<html><body>
    <table class="table table-bordered"><tr><td>Contact for Scientific Queries</td><td>Name</td><td>Иванов Иван</td></tr>
    <tr><td>Affiliation</td><td>Синтетическая клиника</td></tr><tr><td>Telephone</td><td>+7-000-000-00-00</td></tr>
    <tr><td>E-mail</td><td>person@example.org</td></tr></table>
    <table class="table table-bordered"><tr><td>Name of Certified Review Board</td><td>Синтетический комитет по этике</td></tr>
    <tr><td>E-Mail</td><td>board@example.org</td></tr></table>
    <table class="table table-bordered"><tr><td>Trial ID</td><td>jRCT2011260062</td></tr></table>
    </body></html>"""
    fields = parse_detail(page)
    assert fields["affiliations"] == ["Синтетическая клиника"]
    dumped = str(fields)
    for private in ("Иванов", "+7-000", "person@example.org", "board@example.org", "комитет по этике"):
        assert private not in dumped, private
    assert fields["Trial ID"] == "jRCT2011260062"


def test_investigator_initiated_trial_takes_org_from_funding():
    """Исследования врачей: спонсор 'none', заказчик указан в источнике финансирования."""
    fields = {"Trial ID": "jRCT2011260062", "Primary Sponsor": "none", "Scientific Title": "SIRIUS study",
              "Source of Monetary Support": "Shionogi & Co., Ltd.", "funding": ["Shionogi & Co., Ltd."],
              "affiliations": ["National Cancer Center Hospital East"], "Countries of Recruitment（Except Japan）": "none"}
    record = _build("jRCT2011260062", None, fields)
    assert record.org == "Shionogi & Co., Ltd."
    assert record.extra["primary_sponsor"] == "none" and record.extra["affiliations"] == fields["affiliations"]
    record = _build("jRCT2071260115", None, {"Primary Sponsor": "BioNTech SE", "funding": ["Other Co."]})
    assert record.org == "BioNTech SE" and record.extra["funding"] == ["Other Co."]


def detail_fetcher() -> object:
    return scripted_fetcher([FakeResponse(200, LIST)] + [FakeResponse(200, DETAIL)] * 3)


def test_collect_builds_records_from_list_and_cards():
    fetcher = detail_fetcher()
    fetcher.source_id = "jp_jrct"
    records = list(collect_trials("abiraterone", fetcher, 25))
    assert len(records) == 3 and fetcher.seen == 63
    for record in records:
        assert record.validate() == []
        assert record.source == "jp_jrct" and record.record_type == "trial"
        assert record.url.endswith(record.record_id)
        assert record.dates["registered"] == "2026-11-25"
    refs = [r.raw_ref for r in records]
    # одинаковые карточки в фикстуре ложатся на склад одним файлом — это и есть смысл склада
    assert set(refs) and fetcher.store.path(refs[0]).read_bytes() == DETAIL.encode("utf-8")
    first = records[0]
    assert first.org == "BioNTech SE"
    assert first.title.startswith("A Phase III")
    assert first.dates["modified"] == "2026-11-25"
    assert first.extra["secondary_ids"] == ["NCT07365995"]
    assert first.extra["study_design"]["allocation"] == "randomized controlled trial"
    assert "Telephone" not in str(first.extra)


def test_collect_without_details_makes_single_request():
    fetcher = scripted_fetcher([FakeResponse(200, LIST)])
    fetcher.scope = {"details": False}
    records = list(collect_trials("abiraterone", fetcher, 25))
    assert len(records) == 3 and fetcher.raw_counter == 1
    assert fetcher.store.path(records[0].raw_ref).read_bytes() == LIST.encode("utf-8")  # страница выдачи
    assert records[0].org is None  # спонсор есть только в карточке


def test_failed_card_falls_back_to_list_row():
    fetcher = scripted_fetcher([FakeResponse(200, LIST), FakeResponse(500, ""), FakeResponse(200, DETAIL), FakeResponse(200, DETAIL)])
    fetcher.scope = {"details": True}
    records = list(collect_trials("abiraterone", fetcher, 25))
    assert len(records) == 3 and fetcher.store.path(records[0].raw_ref).read_bytes() == LIST.encode("utf-8")
    assert any("HTTP 500" in note for note in fetcher.notes)


def test_changed_markup_raises_instead_of_empty_result():
    fetcher = scripted_fetcher([FakeResponse(200, "<html><body>разметка изменилась</body></html>")])
    with pytest.raises(RuntimeError, match="разметка"):
        list(collect_trials("abiraterone", fetcher, 25))


def test_http_error_raises():
    fetcher = scripted_fetcher([FakeResponse(503, "")])
    with pytest.raises(RuntimeError, match="HTTP 503"):
        list(collect_trials("abiraterone", fetcher, 25))


def list_page(total: int, rows: int | None = None, words: list[str] | None = None) -> str:
    """Страница выдачи по образцу фикстуры: счётчик и таблица с нужным числом строк."""
    words = words or ["Prostate Cancer"] * (rows or 3)
    body = "".join(
        f"<tr><td>jRCT20310{i:05d}</td><td class='space'>Study {i} in {word}</td>"
        f"<td class='space'>{word}</td><td>Recruiting</td><td>Nov. 17, 2026</td><td> </td></tr>"
        for i, word in enumerate(words))
    return (f"<html><body><div>{total} studies</div>"
            f"<table class='table table-sm table-search'><thead><tr><th>Trial ID</th></tr></thead>"
            f"<tbody>{body}</tbody></table></body></html>")


def test_full_page_with_limit_reached_makes_exactly_one_request():
    """Лимит набран на первой странице — вторая не запрашивается (лишний запрос и нагрузка на сайт)."""
    fetcher = scripted_fetcher([FakeResponse(200, list_page(total=2886, rows=50))])  # очередь из одного ответа
    fetcher.scope = {"details": False}
    records = list(collect_trials("cancer", fetcher, 10))
    # страницу целиком отдаёт адаптер, а до лимита режет ядро: иначе недельному окну не из чего отбирать
    assert len(records) == 50 and fetcher.seen == 2886 and fetcher.raw_counter == 1


def test_http_403_explains_site_restriction_and_does_not_retry():
    fetcher = scripted_fetcher([FakeResponse(403, BLOCKED_BODY)])
    fetcher.scope = {"details": False}
    with pytest.raises(RuntimeError, match="закрыл доступ"):
        list(collect_trials("cancer", fetcher, 10))


def test_empty_query_requests_latest_feed_without_search_word():
    params = search_params("", 1)
    assert "free" not in params and params["sort"] == "record_cert_date" and params["language"] == "en"
    assert search_params("abiraterone", 2)["free"] == "abiraterone"


def latest_fetcher(pages: list[str]):
    fetcher = scripted_fetcher([FakeResponse(200, p) for p in pages])
    fetcher.scope = {"details": False}
    return fetcher


def test_latest_feed_returns_newest_without_filtering():
    fetcher = latest_fetcher([list_page(total=50000, rows=3)])
    records = list(collect_trials("", fetcher, 10))
    assert len(records) == 3 and fetcher.seen == 3 and fetcher.raw_counter == 1


def test_latest_feed_selects_sphere_terms_locally():
    page = list_page(total=50000, words=["Breast Cancer study", "Heart failure with reduced ejection fraction",
                                         "糖尿病の治療"])
    fetcher = latest_fetcher([page])
    fetcher.scope = {"details": False, "sphere": "cardiology", "terms": {"en": "heart failure", "ja": "心不全"}}
    records = list(collect_trials("", fetcher, 10))
    assert [r.record_id for r in records] == ["jRCT2031000001"] and fetcher.seen == 3

    fetcher = latest_fetcher([page])
    fetcher.scope = {"details": False, "sphere": "endocrinology", "terms": {"en": "diabetes", "ja": "糖尿病"}}
    assert [r.record_id for r in collect_trials("", fetcher, 10)] == ["jRCT2031000002"]  # японский термин тоже работает


def test_latest_feed_is_cached_for_the_day(tmp_path):
    from parsers.store import RawStore

    store = RawStore(tmp_path)
    first = latest_fetcher([list_page(total=50000, rows=3)])
    first.store = store
    assert len(list(collect_trials("", first, 10))) == 3
    assert store.path(store.loaded_today("jrct-feed:page-1")).exists()  # страница ленты легла на склад

    second = latest_fetcher([])  # очередь пуста: новый запрос к сайту провалил бы тест
    second.store = store
    records = list(collect_trials("", second, 10))
    assert len(records) == 3 and second.raw_counter == 0  # без новых запросов и без копий
    assert any("со склада" in note for note in second.notes)
