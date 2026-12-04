"""Google Patents (запасной поиск патентов РФ): разбор выдачи, запись, статус из ФИПС, отказы.

Домен стоит со доступом blocked (антибот Google), поэтому тесты проверяют адаптер на фикстуре —
сокращённой копии настоящей выдачи от 01.12.2026 (три патента по «абиратерон», страна RU),
без имён изобретателей. Сеть не используется: реестр ФИПС подменяется."""

import json
from urllib.parse import quote, unquote

import pytest

import parsers.domains.google_patents as gp
from parsers.domains.google_patents import (DEFAULT_QUERY, PATENT_URL, PDF_URL, QUERY_URL, build_record, collect,
                                            google_status, inner_query, item_summary, parse_payload)

from helpers import FakeResponse, load_fixture, scripted_fetcher

SEARCH = load_fixture("google_patents_search.json")
TOTAL, ITEMS = parse_payload(SEARCH)
FIPS_PATENT = {"number": "2660349", "kind": "C2", "title": "КОМПОЗИЦИИ И СПОСОБЫ ДЛЯ ЛЕЧЕНИЯ ЗЛОКАЧЕСТВЕННОЙ ОПУХОЛИ",
               "patentees": ["Мерк Шарп и Доум Корп."], "application_no": "2013148330", "filing_date": "2013-11-22",
               "registration_date": "2018-07-05", "publication_date": "2018-07-05", "application_publication_date": "2015-05-20",
               "ipc": ["A61K 31/58"], "status": "действует", "status_changed": "2024-01-10"}


def gp_fetcher(responses, scope=None):
    fetcher = scripted_fetcher(responses)
    fetcher.source_id = "ru_google_patents"
    fetcher.scope = {"details": True, **(scope or {})}
    return fetcher


def page(items, total=200):
    """Страница выдачи с именами изобретателей: адаптер не должен их читать."""
    results = [{"patent": dict(p, inventor=[{"name": "Иванов И И"}])} for p in items]
    payload = {"results": {"total_num_results": total, "total_num_pages": 2, "cluster": [{"result": results}]}}
    return FakeResponse(200, json.dumps(payload, ensure_ascii=False))


# --- разбор ---

def test_inner_query_encodes_once_with_country_filter_and_sort_for_window():
    assert unquote(quote(inner_query("абиратерон", None, 0, 10), safe="")) == "q=абиратерон&country=RU&num=10"
    assert inner_query("abiraterone", "2026-11-24", 2, 50) == "q=abiraterone&country=RU&num=50&sort=new&page=2"


def test_parse_payload_reads_total_and_items_and_rejects_unexpected():
    assert TOTAL == 200 and len(ITEMS) == 3
    assert ITEMS[0]["publication_number"] == "RU2660349C2" and ITEMS[0]["language"] == "ru"
    for text in ('{"error": "unavailable"}', "<html>Sorry…</html>", '[]', '{"results": {"cluster": "x"}}'):
        with pytest.raises((RuntimeError, ValueError)):
            parse_payload(text)


def test_item_summary_cleans_markup_and_never_reads_inventors():
    summary = item_summary(dict(ITEMS[0], inventor=[{"name": "Иванов Иван Иванович"}], title=" <b>Композиции</b> &hellip; терапии "))
    assert summary["number"] == "RU2660349C2" and summary["kind"] == "C2" and summary["digits"] == "2660349"
    assert summary["title"] == "Композиции … терапии" and summary["assignee"] == "Мерк Шарп И Доум Корп."
    assert summary["google_status"] == "ACTIVE" and summary["pdf_url"] == PDF_URL + ITEMS[0]["pdf"]
    assert summary["dates"] == {"priority": "2012-11-28", "application": "2013-11-22", "grant": "2018-07-05", "publication": "2018-07-05"}
    assert "Иванов" not in json.dumps(summary, ensure_ascii=False)
    assert "Иванов" not in build_record(summary, None, None).to_json()
    assert google_status({"family_metadata": {"aggregated": {"country_status": [{"country_code": "EP", "best_patent_stage": {"state": "ACTIVE"}}]}}}) is None
    with pytest.raises(RuntimeError, match="изменился формат"):
        item_summary({"publication_number": "US1234567B2"})


def test_build_record_with_and_without_official_status():
    record = build_record(item_summary(ITEMS[0]), FIPS_PATENT, "raw/fips.html")
    record.source, record.record_type = "ru_google_patents", "patent"
    assert record.validate() == []
    assert record.record_id == "RU2660349C2" and record.url == PATENT_URL.format(number="RU2660349C2")
    assert record.title == FIPS_PATENT["title"] and record.org == "Мерк Шарп и Доум Корп."  # официальные данные важнее
    assert record.dates["registration"] == "2018-07-05" and record.dates["status_change"] == "2024-01-10" and record.dates["priority"] == "2012-11-28"
    assert record.extra["status"] == "действует" and record.extra["status_source"].startswith("ФИПС") and record.extra["ipc"] == ["A61K 31/58"]
    assert record.extra["application_no"] == "2013148330" and record.extra["territory"] == "RU" and record.extra["assignee"] == "Мерк Шарп И Доум Корп."

    plain = build_record(item_summary(ITEMS[1]), None, "raw/gp.json")
    assert plain.title == item_summary(ITEMS[1])["title"] and plain.org == item_summary(ITEMS[1])["assignee"]
    assert plain.extra["status"] == "ACTIVE" and plain.extra["status_source"].startswith("Google") and "registration" not in plain.dates


# --- сбор ---

def fake_fips(monkeypatch, found=("2660349", "2670157")):
    calls = {"opened": 0, "lookups": []}

    def open_register(fetcher):
        calls["opened"] += 1

    def lookup(fetcher, number):
        calls["lookups"].append(number)
        return (dict(FIPS_PATENT, number=number), f"raw-store/00/{number}.html") if number in found else (None, None)

    monkeypatch.setattr(gp.fips, "open_register", open_register)
    monkeypatch.setattr(gp.fips, "lookup", lookup)
    return calls


def test_collect_pages_until_limit_and_adds_official_status(monkeypatch):
    calls = fake_fips(monkeypatch)
    first = page((ITEMS * 17)[:50], total=200)  # полная страница (максимум 50) меньше лимита — листаем дальше
    second = page((ITEMS * 4)[:10])        # вторая страница добирает до лимита
    fetcher = gp_fetcher([first, second])
    records = list(collect("абиратерон", fetcher, 60))
    assert len(records) == 60 and fetcher.seen == 200 and len(fetcher.responses) == 2
    urls = [r["url"] for r in fetcher.responses]
    assert all(u.startswith(QUERY_URL + "?url=q%3D") and "%26country%3DRU" in u for u in urls)
    assert "page=" not in unquote(urls[0]) and "page=1" in unquote(urls[1]) and "num=50" in unquote(urls[0])
    pattern = ["2660349", "2670157", "2756892"]
    assert calls["opened"] == 1 and calls["lookups"] == (pattern * 17)[:50] + (pattern * 4)[:10]
    assert records[0].extra["status"] == "действует" and records[0].raw_ref == "raw-store/00/2660349.html"
    assert records[2].extra["status"] == "ACTIVE" and records[2].extra["status_source"].startswith("Google")  # нет в реестре ФИПС
    assert any("всего по запросу 200; взято 60 патентов; официальный статус из ФИПС: 41; нет в реестре ФИПС: 19" in n for n in fetcher.notes)
    assert all(r.source == "ru_google_patents" and r.record_type == "patent" and r.validate() == [] for r in records)


def test_collect_without_details_skips_fips(monkeypatch):
    calls = fake_fips(monkeypatch)
    fetcher = gp_fetcher([page(ITEMS)], scope={"details": False})
    records = list(collect("абиратерон", fetcher, 3))
    assert len(records) == 3 and calls == {"opened": 0, "lookups": []}
    assert any("без реестра ФИПС" in n for n in fetcher.notes)


def test_short_page_ends_paging(monkeypatch):
    fake_fips(monkeypatch)
    fetcher = gp_fetcher([page(ITEMS)])
    assert len(list(collect("абиратерон", fetcher, 25))) == 3 and len(fetcher.responses) == 1


def test_window_turns_on_newest_first_and_query_is_passed_as_is():
    fetcher = gp_fetcher([page(ITEMS[:1])], scope={"details": False, "window_start": "2026-11-24"})
    list(collect("TI=(абиратерон)", fetcher, 10))
    assert unquote(fetcher.responses[0]["url"]).endswith("url=q=TI=(абиратерон)&country=RU&num=10&sort=new&exp=")


def test_empty_answer_is_zero_with_note():
    fetcher = gp_fetcher([page([], total=0)])
    assert list(collect("несуществующий", fetcher, 25)) == [] and fetcher.seen == 0
    assert any("ничего не найдено" in n for n in fetcher.notes)


def test_http_error_and_antibot_page_are_failures():
    with pytest.raises(RuntimeError, match="HTTP 503"):
        list(collect("x", gp_fetcher([FakeResponse(503, "<html>Sorry…</html>")]), 25))
    with pytest.raises(RuntimeError, match="не JSON"):
        list(collect("x", gp_fetcher([FakeResponse(200, "<html><title>Sorry...</title></html>")]), 25))
    with pytest.raises(RuntimeError, match="без results.cluster"):
        list(collect("x", gp_fetcher([FakeResponse(200, '{"results": {"cluster": "x"}}')]), 25))


def test_fips_failures_degrade_to_google_status_unless_all_fail(monkeypatch):
    def broken(fetcher, number):
        raise RuntimeError("ФИПС: поиск по номеру: HTTP 503")
    monkeypatch.setattr(gp.fips, "open_register", lambda fetcher: None)
    monkeypatch.setattr(gp.fips, "lookup", broken)
    with pytest.raises(RuntimeError, match="не отдал ни один из 3 статусов"):
        list(collect("x", gp_fetcher([page(ITEMS)]), 25))
    monkeypatch.setattr(gp.fips, "lookup", lambda fetcher, number: (_ for _ in ()).throw(RuntimeError("HTTP 503")) if number == "2660349" else (dict(FIPS_PATENT, number=number), "raw"))
    fetcher = gp_fetcher([page(ITEMS)])
    records = list(collect("x", fetcher, 25))
    assert records[0].extra["status"] == "ACTIVE" and records[1].extra["status"] == "действует"
    assert any("ошибок ФИПС: 1" in n for n in fetcher.notes)


def test_broken_register_stops_further_lookups(monkeypatch):
    calls = {"lookups": 0}
    monkeypatch.setattr(gp.fips, "open_register", lambda fetcher: (_ for _ in ()).throw(RuntimeError("форма не открылась")))
    def lookup(fetcher, number):
        calls["lookups"] += 1
        return None, None
    monkeypatch.setattr(gp.fips, "lookup", lookup)
    with pytest.raises(RuntimeError, match="реестр ФИПС не открылся"):
        list(collect("x", gp_fetcher([page(ITEMS)]), 25))
    assert calls["lookups"] == 0


def test_empty_query_uses_default_and_registry_is_blocked_with_reason():
    fetcher = gp_fetcher([page([], total=0)])
    list(collect("", fetcher, 25))
    assert unquote(fetcher.responses[0]["url"]).startswith(QUERY_URL + "?url=q=" + DEFAULT_QUERY)
    from parsers.registry import SOURCES
    spec = SOURCES["ru_google_patents"]
    assert spec.access == "blocked" and spec.user_query and spec.default_query == DEFAULT_QUERY and spec.collect is collect
    assert "automated queries" in spec.notes and "Не обходился" in spec.notes
