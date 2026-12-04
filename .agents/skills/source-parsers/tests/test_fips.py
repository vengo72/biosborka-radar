"""ФИПС: открытый реестр — поиск по номеру, карточка патента со статусом, запись без личных данных.

Фикстуры — сокращённые копии страниц new.fips.ru/registers-web от 01.12.2026 (форма реестра
изобретений, результат поиска и карточка патента 2643515); авторы и адрес для переписки скрыты."""

import pytest

from parsers.domains import fips
from parsers.domains.fips import (DEFAULT_QUERY, DOCUMENT_URL, OPEN_URL, REGISTER_URL, SEARCH_URL, build_record, collect,
                                  lookup, open_register, parse_document, parse_search, patent_numbers)

from helpers import FakeResponse, load_fixture, scripted_fetcher

REGISTER = load_fixture("fips_register.html")
SEARCH = load_fixture("fips_search.html")
DOCUMENT = load_fixture("fips_document.html")


def fips_fetcher(responses):
    fetcher = scripted_fetcher(responses)
    fetcher.source_id = "ru_fips"
    fetcher.scope = {"details": True}
    return fetcher


def test_patent_numbers_from_query():
    assert patent_numbers("2643515, RU2660349C2 и 2 643 515; дата 20.12.2012") == ["2643515", "2660349"]
    assert patent_numbers("абиратерон") == [] and patent_numbers("2014130446") == ["2014130446"]


def test_parse_search_count_and_missing_counter():
    assert parse_search(SEARCH) == 1
    with pytest.raises(RuntimeError, match="Найдено N документ"):
        parse_search("<html><body>сессия истекла</body></html>")


def test_parse_document_fields_and_status():
    patent = parse_document(DOCUMENT)
    assert patent["number"] == "2643515" and patent["kind"] == "C2"
    assert patent["title"] == "ДИПЕПТИД, СОДЕРЖАЩИЙ НЕПРОТЕИНОГЕННУЮ АМИНОКИСЛОТУ"
    assert patent["patentees"] == ["НОВО НОРДИСК А/С (DK)"]
    assert patent["application_no"] == "2014130446"
    assert (patent["filing_date"], patent["registration_date"], patent["publication_date"], patent["application_publication_date"]) == \
        ("2012-12-20", "2018-02-02", "2018-02-02", "2016-02-20")
    assert patent["ipc"] == ["C07K 1/107", "C07K 5/078", "C07K 14/605"]
    assert patent["status"] == "действует" and patent["status_changed"] == "2025-01-14"


def test_document_without_number_or_status_is_an_error():
    with pytest.raises(RuntimeError, match="нет номера"):
        parse_document("<html><body><table><tr><td>Статус:</td><td>действует</td></tr></table></body></html>")
    with pytest.raises(RuntimeError, match="нет строки «Статус:»"):
        parse_document(DOCUMENT.replace("Статус:", "Состояние:"))


def test_fixture_hides_authors_and_address():
    assert "<скрыто>" in DOCUMENT and "КРИСТЕНСЕН" not in DOCUMENT and "Грохольский" not in DOCUMENT and "197101" not in DOCUMENT


def test_build_record():
    record = build_record(parse_document(DOCUMENT), "raw/doc.html")
    record.source, record.record_type = "ru_fips", "patent"
    assert record.validate() == []
    assert record.record_id == "2643515" and record.url == DOCUMENT_URL.format(number="2643515")
    assert record.org == "НОВО НОРДИСК А/С (DK)" and record.title.startswith("ДИПЕПТИД")
    assert record.dates == {"application": "2012-12-20", "registration": "2018-02-02", "publication": "2018-02-02",
                            "application_publication": "2016-02-20", "status_change": "2025-01-14"}
    assert record.extra == {"kind": "C2", "application_no": "2014130446", "territory": "RU",
                            "patentees": ["НОВО НОРДИСК А/С (DK)"], "ipc": ["C07K 1/107", "C07K 5/078", "C07K 14/605"],
                            "status": "действует"}


def test_open_register_needs_the_search_form():
    opened = fips_fetcher([FakeResponse(200, "<html>каталог</html>"), FakeResponse(200, REGISTER)])
    open_register(opened)
    broken = fips_fetcher([FakeResponse(200, "<html>каталог</html>"), FakeResponse(200, "<html>нет формы</html>")])
    with pytest.raises(RuntimeError, match="форма поиска реестра изобретений не открылась"):
        open_register(broken)


def test_collect_two_numbers_then_one_missing():
    import re
    other = DOCUMENT.replace("2 643 515", "2 660 349")  # в тексте страницы номер записан с пробелами
    nothing = re.sub(r"Найдено\s+1 документ", "Найдено 0 документов", SEARCH)
    assert parse_search(nothing) == 0
    fetcher = fips_fetcher([FakeResponse(200, "<html>каталог</html>"), FakeResponse(200, REGISTER),
                            FakeResponse(200, SEARCH), FakeResponse(200, DOCUMENT),
                            FakeResponse(200, SEARCH), FakeResponse(200, other),
                            FakeResponse(200, nothing)])
    records = list(collect("2643515, RU2660349C2, 9999999", fetcher, 25))
    assert len(records) == 2 and fetcher.seen == 2
    assert all(r.source == "ru_fips" and r.record_type == "patent" and r.validate() == [] for r in records)
    assert [r.record_id for r in records] == ["2643515", "2660349"]
    assert fetcher.store.path(records[0].raw_ref).read_text(encoding="utf-8") == DOCUMENT
    assert any("9999999 в реестре изобретений не найден" in n for n in fetcher.notes)


def test_query_without_number_is_an_error_with_a_hint():
    with pytest.raises(RuntimeError, match="нет номера патента"):
        list(collect("абиратерон", fips_fetcher([]), 25))


def test_lookup_rejects_card_of_another_patent():
    fetcher = fips_fetcher([FakeResponse(200, SEARCH), FakeResponse(200, DOCUMENT.replace("2 643 515", "1 111 111"))])
    with pytest.raises(RuntimeError, match="другого патента"):
        lookup(fetcher, "2643515")


def test_default_query_is_a_number_and_registry_is_runnable():
    from parsers.registry import SOURCES
    spec = SOURCES["ru_fips"]
    assert patent_numbers(DEFAULT_QUERY) == ["2643515"] and spec.access == "html" and spec.user_query
    assert spec.default_query == DEFAULT_QUERY and spec.collect is collect
    assert SOURCES["ru_google_patents"].access == "blocked" and "automated queries" in SOURCES["ru_google_patents"].notes
