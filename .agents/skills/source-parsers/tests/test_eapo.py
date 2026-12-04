"""ЕАПВ: поиск изобретений, карточка, запись без личных данных, недельное окно на сайте, отказы.

Фикстуры — сокращённые копии ответов открытого JSON-API реестра ЕАПВ от 01.12.2026 (поиск по
названию «абиратерон»: действующий и недействующий евразийские патенты и один национальный
патент РФ; карточка патента 054842). Из карточки убраны изобретатели, патентные поверенные,
адреса, описание и формула — в запись они не берутся."""

import json
from datetime import date, timedelta

import pytest

from parsers.domains import eapo
from parsers.domains.eapo import (CARD_URL, INFO_URL, SEARCH_URL, build_record, collect, item_summary, parse_card,
                                  parse_search, record_url, search_criteria)

from helpers import FakeResponse, load_fixture, scripted_fetcher

SEARCH = load_fixture("eapo_search.json")
CARD = load_fixture("eapo_card.json")
ITEMS = parse_search(SEARCH)[1]


def response(text, url=SEARCH_URL, status=200):
    resp = FakeResponse(status, text)
    resp.url = url
    return resp


def eapo_fetcher(responses, scope=None):
    fetcher = scripted_fetcher(responses)
    fetcher.source_id = "ru_eapo"
    fetcher.scope = {"details": True, **(scope or {})}
    return fetcher


def capture_posts(fetcher):
    bodies = []
    original = fetcher.post
    fetcher.post = lambda url, **kw: (bodies.append(kw.get("json_body")) or original(url, **kw))
    return bodies


# --- поиск ---

def test_parse_search_reads_total_and_items():
    total, items = parse_search(SEARCH)
    assert total == 6 and len(items) == 3
    first = items[0]
    assert first["patentNumberI11"] == "054842" and first["applicationNumberI21"] == "202590589"
    assert first["status"] == "ACTIVE" and first["region"] == "EA"
    assert [it["region"] for it in items] == ["EA", "EA", "RU"]  # третья запись — национальный патент РФ


def test_parse_search_rejects_unexpected_answer():
    for text in ('{"error": "bad request"}', "<html>502 Bad Gateway</html>", "[]"):
        with pytest.raises((RuntimeError, ValueError)):
            parse_search(text)


def test_criteria_search_title_and_cut_window_on_site():
    assert search_criteria("абиратерон", None) == [{"field": "title", "value": "абиратерон", "operator": "LIKE"}]
    criteria = search_criteria("рак", "2026-11-24")
    assert criteria[1] == {"field": "patentDate", "value": "2026-11-23", "operator": "AFTER"}  # ISO-дата, день раньше окна


def test_item_summary_fields_and_dates():
    summary = item_summary(ITEMS[0])
    assert summary["patent"] == "054842" and summary["application"] == "202590589" and summary["territory"] == "EA"
    assert summary["title"].startswith("ПЕРОРАЛЬНЫЕ КОМПОЗИЦИИ АБИРАТЕРОНА АЦЕТАТА")
    assert summary["title_en"].startswith("ORAL FORMULATIONS OF ABIRATERONE ACETATE")
    assert summary["applicants"] == ["БДР ФАРМАСЬЮТИКАЛЗ ИНТЕРНЭШНЛ ПРАЙВИТ ЛИМИТЕД (IN)"] == summary["owners"]
    assert summary["status"] == "ACTIVE"
    assert summary["dates"] == {"application": "2023-08-05", "publication": "2026-10-09", "grant": "2026-10-08"}
    ru = item_summary(ITEMS[2])
    assert ru["territory"] == "RU" and ru["patent"] == "2643515" and ru["application"] == "RU2014130446"
    assert ru["owners"] == ["НОВО НОРДИСК А/С (DK)"] and ru["applicants"] == [] and "publication" not in ru["dates"]
    with pytest.raises(RuntimeError, match="нет ни номера патента"):
        item_summary({"title": "без номеров"})


def test_record_url_follows_the_app_links():
    assert record_url("054842", "x") == INFO_URL + "/registry/inventions/patents/054842?ipType=InventionPatentCase"
    assert record_url(None, "202590589") == INFO_URL + "/publications/202590589"


# --- карточка ---

def test_parse_card_reads_classes_status_and_dates():
    card = parse_card(CARD)
    assert card["patent"] == "054842" and card["ipc"] == ["A61K 31/58", "A61K 9/14"]
    assert card["status_ru"] == "ACTIVE" and card["validity_end"] == "2043-08-05" and card["priority_date"] == "2022-08-05"
    assert eapo.card_matches(card, item_summary(ITEMS[0])) and not eapo.card_matches(card, item_summary(ITEMS[1]))
    with pytest.raises(RuntimeError, match="без номера патента"):
        parse_card(json.dumps({"status": "ACTIVE"}))


# --- запись ---

def test_build_record_full_without_card_and_for_application():
    record = build_record(item_summary(ITEMS[0]), parse_card(CARD), "raw/card.json")
    record.source, record.record_type = "ru_eapo", "patent"
    assert record.validate() == []
    assert record.record_id == "054842" and record.title.startswith("ПЕРОРАЛЬНЫЕ КОМПОЗИЦИИ")
    assert record.org == "БДР ФАРМАСЬЮТИКАЛЗ ИНТЕРНЭШНЛ ПРАЙВИТ ЛИМИТЕД (IN)" and record.indication is None
    assert record.dates == {"application": "2023-08-05", "publication": "2026-10-09", "grant": "2026-10-08",
                            "validity_end": "2043-08-05", "priority": "2022-08-05"}  # срок действия — плановый, не событие
    assert record.url == INFO_URL + "/registry/inventions/patents/054842?ipType=InventionPatentCase"
    assert record.extra == {"patent_no": "054842", "application_no": "202590589", "territory": "EA",
                            "title_en": "ORAL FORMULATIONS OF ABIRATERONE ACETATE AND METHOD OF MANUFACTURING SAME",
                            "applicants": ["БДР ФАРМАСЬЮТИКАЛЗ ИНТЕРНЭШНЛ ПРАЙВИТ ЛИМИТЕД (IN)"],
                            "owners": ["БДР ФАРМАСЬЮТИКАЛЗ ИНТЕРНЭШНЛ ПРАЙВИТ ЛИМИТЕД (IN)"],
                            "ipc": ["A61K 31/58", "A61K 9/14"], "status": "ACTIVE", "status_ru": "ACTIVE"}

    inactive = build_record(item_summary(ITEMS[1]), None, "raw/search.json")
    assert inactive.record_id == "042117" and inactive.extra["status"] == "INACTIVE" and inactive.extra["ipc"] is None
    assert inactive.org == "ЯНССЕН ФАРМАЦЕВТИКА НВ (BE)" and inactive.dates["publication"] == "2023-01-17"

    application = build_record({"patent": None, "application": "202690001", "territory": "EA", "title": "Способ",
                                "title_en": None, "applicants": [], "owners": ["ООО «Пример»"], "status": "ACTIVE",
                                "dates": {"application": "2026-01-01"}}, None, None)
    assert application.record_id == "Заявка 202690001" and application.title == "Способ"
    assert application.org == "ООО «Пример»" and application.url == INFO_URL + "/publications/202690001"


def test_inventors_and_agents_never_reach_the_record():
    item = dict(ITEMS[0], currentInventorsI72=[{"nameRu": "Иванов Иван Иванович (RU)"}],
                agentsI74=[{"nameRu": "Патентный поверенный Петров (RU)"}],
                currentApplicantsI71=[{"nameRu": "ООО «Держатель» (RU)", "addressRu": "г. Москва, ул. Секретная, 1", "agentId": "5"}])
    card = json.loads(CARD)
    card.update(currentInventorsI72=[{"nameRu": "Иванов Иван Иванович (RU)"}], agentsI74=[{"nameRu": "Патентный поверенный Петров (RU)"}],
                representsAddress="пер. Грохольский, д. 28, г. Москва")
    record = build_record(item_summary(item), parse_card(json.dumps(card)), None)
    dumped = record.to_json()
    assert "Иванов" not in dumped and "Петров" not in dumped and "Секретная" not in dumped and "Грохольский" not in dumped
    assert record.org == "ООО «Держатель» (RU)"


# --- сбор ---

def full_responses(limit_cards=3):
    out = [response(SEARCH)]
    for item in ITEMS[:limit_cards]:
        if item["region"] == "RU":
            out.append(response("", url=CARD_URL, status=404))  # у национального патента РФ карточки нет
        else:
            out.append(response(CARD.replace('"054842"', f'"{item["patentNumberI11"]}"'), url=CARD_URL))
    return out


def test_collect_reads_page_and_cards():
    fetcher = eapo_fetcher(full_responses())
    records = list(collect("абиратерон", fetcher, 25))
    assert len(records) == 3 and fetcher.seen == 6
    for record in records:
        assert record.source == "ru_eapo" and record.record_type == "patent" and record.validate() == []
        assert record.extra["status"] and record.url.startswith(INFO_URL + "/")
    assert records[0].extra["ipc"] == ["A61K 31/58", "A61K 9/14"] and records[0].raw_ref != records[2].raw_ref
    assert records[1].extra["status"] == "INACTIVE"
    assert records[2].extra["territory"] == "RU" and records[2].extra["ipc"] is None and records[2].extra["applicants"] is None
    assert any("всего по запросу 6; на странице 3; карточки разобраны: 2; без карточки (национальные патенты РФ): 1" in n
               for n in fetcher.notes)


def test_collect_without_details_only_searches():
    fetcher = eapo_fetcher([response(SEARCH)], scope={"details": False})
    records = list(collect("абиратерон", fetcher, 25))
    assert len(records) == 3 and fetcher.raw_counter == 1 and all(r.extra["ipc"] is None for r in records)


def test_cards_are_fetched_for_first_limit_rows_only():
    fetcher = eapo_fetcher(full_responses(limit_cards=1))
    records = list(collect("абиратерон", fetcher, 1))
    assert len(records) == 3 and fetcher.raw_counter == 2 and records[1].extra["ipc"] is None


def test_week_window_is_filtered_on_the_site_and_reported():
    fetcher = eapo_fetcher([response(SEARCH)], scope={"details": False, "window_start": (date.today() - timedelta(days=7)).isoformat()})
    bodies = capture_posts(fetcher)
    records = list(collect("рак", fetcher, 25))
    assert len(records) == 3
    criteria = bodies[0]["criterias"]
    assert criteria[0]["field"] == "title" and criteria[0]["value"] == "рак"
    assert criteria[1]["field"] == "patentDate" and criteria[1]["operator"] == "AFTER"
    assert criteria[1]["value"] == (date.today() - timedelta(days=8)).isoformat()
    assert bodies[0]["page"] == 0 and bodies[0]["sorted"] == "" and bodies[0]["pageSize"] == 25
    assert any("на сайте отобраны публикации после" in n for n in fetcher.notes)


def test_user_query_has_no_date_filter_and_empty_query_uses_default():
    fetcher = eapo_fetcher([response(SEARCH)], scope={"details": False, "window_start": None})
    bodies = capture_posts(fetcher)
    list(collect("", fetcher, 25))
    assert bodies[0]["criterias"] == [{"field": "title", "value": eapo.DEFAULT_QUERY, "operator": "LIKE"}]
    assert bodies[0]["pageSize"] == 25


def test_nothing_found_is_zero_with_note():
    empty = json.dumps({"content": [], "totalElements": 0, "totalPages": 0, "numberOfElements": 0, "empty": True})
    fetcher = eapo_fetcher([response(empty)])
    assert list(collect("несуществующее", fetcher, 25)) == [] and fetcher.seen == 0
    assert any("ничего не найдено" in n for n in fetcher.notes)


def test_http_error_and_changed_format_are_errors():
    with pytest.raises(RuntimeError, match="HTTP 503"):
        list(collect("x", eapo_fetcher([response("", status=503)]), 25))
    with pytest.raises(RuntimeError, match="без content"):
        list(collect("x", eapo_fetcher([response('{"message": "error"}')]), 25))
    with pytest.raises(RuntimeError, match="карточка ЕАПВ 054842: HTTP 500"):
        list(collect("x", eapo_fetcher([response(SEARCH), response("", url=CARD_URL, status=500)]), 25))


def test_card_of_another_patent_is_an_error():
    fetcher = eapo_fetcher([response(SEARCH), response(CARD.replace('"054842"', '"099999"').replace('"202590589"', '"209900001"'), url=CARD_URL)])
    with pytest.raises(RuntimeError, match="принадлежит другой записи"):
        list(collect("x", fetcher, 25))


def test_registry_entry_and_planning():
    import parsers.cli as cli
    from parsers.profile import SPHERES
    from parsers.registry import SOURCES
    spec = SOURCES["ru_eapo"]
    assert spec.access == "api" and spec.user_query and spec.sphere_lang == "ru" and spec.collect is eapo.collect
    jobs = cli.plan_jobs(cli.build_parser().parse_args(["run", "--base", "--source", "ru_eapo"]), details=True)
    terms = {s["id"]: s["terms"]["ru"] for s in SPHERES}
    assert {j.sphere: j.query for j in jobs} == terms  # каждая базовая сфера — русским термином в названии
    jobs = cli.plan_jobs(cli.build_parser().parse_args(["run", "--query", "энзалутамид", "--source", "ru_eapo"]), details=True)
    assert [(j.query, j.baseline) for j in jobs] == [("энзалутамид", False)]


def test_empty_week_on_site_is_ok_not_failure(tmp_path, monkeypatch, capsys):
    """За неделю по узкой сфере на сайте действительно пусто: OK с заметкой, не FAIL."""
    empty = json.dumps({"content": [], "totalElements": 0, "totalPages": 0, "numberOfElements": 0, "empty": True})
    import parsers.cli as cli
    from parsers.runner import SourceSpec

    def collect(query, fetcher, limit):
        fetcher.site_window = True  # неделю отфильтровал сайт
        fetcher.seen = 0
        fetcher.note(f"по запросу {query!r} в реестре ЕАПВ ничего не найдено за недельное окно")
        return
        yield  # pragma: no cover

    monkeypatch.setattr(cli, "SOURCES", {"t": SourceSpec(id="t", title="Т", country="ru", kind="patents",
                                                          access="api", collect=collect, sphere_lang="ru")})
    assert cli.main(["run", "--base", "--sphere", "oncology", "--source", "t", "--out", str(tmp_path), "--no-prune"]) == 0
    out = capsys.readouterr().out
    assert "OK      t" in out and "новых записей нет" in out
    assert "FAIL    t" not in out
