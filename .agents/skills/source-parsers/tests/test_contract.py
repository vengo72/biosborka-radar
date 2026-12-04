"""Контракт записи."""

from helpers import make_record


def test_valid_record_has_no_problems():
    assert make_record(dates={"registration": "2026-01-15"}).validate() == []


def test_empty_required_fields_flagged():
    assert any("title" in p for p in make_record(title="").validate())
    assert any("record_id" in p for p in make_record(record_id="").validate())
    assert any("url" in p for p in make_record(url="ftp://x").validate())


def test_unknown_record_type_flagged():
    assert any("record_type" in p for p in make_record(record_type="unknown").validate())


def test_dates_must_be_iso():
    assert any("approval" in p for p in make_record(dates={"approval": "май 2026"}).validate())


def test_json_roundtrip():
    import json

    data = json.loads(make_record(org="Org", extra={"a": 1}).finalize().to_json())
    assert data["org"] == "Org" and data["extra"] == {"a": 1} and data["collected_at"]
