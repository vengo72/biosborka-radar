"""Адаптер PMDA на обрезанной фикстуре PDF."""

import pytest

from parsers.domains.pmda import collect_approvals, parse_date, parse_table, select

from helpers import FakeResponse, fixture_bytes, scripted_fetcher

PDF = fixture_bytes("pmda_new_drugs_head.pdf")


@pytest.mark.parametrize("value, expected", [("May 19, 2025", "2025-05-19"), ("Nov. 20, 2025", "2025-11-20"), ("нет", None)])
def test_parse_date(value, expected):
    assert parse_date(value) == expected


def test_parse_table_skips_header_and_rows_without_date():
    table = [
        ["Review Category", "Approval Date", "No.", "Brand Name\n(Applicant Company)", "New", "Active Ingredient", "Notes"],
        ["Oncology drugs", "Nov. 20, 2025", "2", "Braftovi Capsules\n(Японская компания)", "Change", "Encorafenib", "Drugs with a new indication"],
        ["1", "May 19, 2025", "1", "Slinda 28 Tablets\n(ASKA)", "Approval", "Drospirenone", "contra"],
        ["", "", "", "Continuation row", "", "", ""],
    ]
    rows = parse_table(table)
    assert [r["date"] for r in rows] == ["2025-11-20", "2025-05-19"]
    assert rows[0]["category"] == "Oncology drugs"


def test_select_oncology_by_category_and_words():
    rows = [
        {"category": "Oncology drugs", "date": "2025-11-20", "no": "1", "brand": "A", "event": "Change", "ingredient": "x", "notes": ""},
        {"category": "1", "date": "2025-10-20", "no": "2", "brand": "B", "event": "Approval", "ingredient": "y", "notes": "for breast cancer"},
        {"category": "2", "date": "2025-09-20", "no": "3", "brand": "C", "event": "Approval", "ingredient": "z", "notes": "cardiology"},
    ]
    assert [r["brand"] for r in select(rows, "", {"sphere": "oncology"})] == ["A", "B"]
    assert [r["brand"] for r in select(rows, "cardiology", {"sphere": "cardiology"})] == ["C"]
    assert [r["brand"] for r in select(rows, "", {})] == ["A", "B", "C"]
    assert [r["brand"] for r in select(rows, "zzz", {"text": "zzz"})] == []


def pmda_fetcher(content=PDF, status=200):
    fetcher = scripted_fetcher([FakeResponse(status, "", content)])
    fetcher.source_id = "jp_pmda"
    return fetcher


def test_collect_returns_newest_first_and_counts_seen():
    fetcher = pmda_fetcher()
    fetcher.scope = {"sphere": "oncology"}
    records = list(collect_approvals("", fetcher, 300))
    assert records and fetcher.seen == len(records)
    dates = [r.dates["approval"] for r in records]
    assert dates == sorted(dates, reverse=True)
    assert all(r.validate() == [] and r.record_type == "approval" for r in records)
    assert any(r.extra["review_category"] == "Oncology drugs" for r in records)


def test_ids_are_stable_between_runs():
    a = [r.record_id for r in collect_approvals("", pmda_fetcher(), 300)]
    b = [r.record_id for r in collect_approvals("", pmda_fetcher(), 300)]
    assert a == b and len(a) == len(set(a))


def test_non_pdf_answer_raises():
    with pytest.raises(RuntimeError, match="не является PDF"):
        list(collect_approvals("", pmda_fetcher(content=b"<html>"), 10))
