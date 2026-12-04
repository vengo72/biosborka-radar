"""Оценка результата прогона: когда OK, WARN и FAIL — с учётом недельного окна и склада сырья."""

import json
from pathlib import Path

import pytest

from parsers.check import evaluate
from parsers.runner import RunStats, SourceSpec
from parsers.store import RawStore

SPEC = SourceSpec(id="t", title="Т", country="jp", kind="trials", access="api", collect=None)
MIRROR = SourceSpec(id="m", title="З", country="cn", kind="trials", access="api", collect=None, local_filter=True)


def stats(**overrides) -> RunStats:
    base = dict(source="t", query="q", records=5, seen=10,
                responses=[{"status": 200, "bytes": 5000, "raw": None, "url": "https://x", "sec": 1.0}])
    base.update(overrides)
    return RunStats(**base)


def run(out_root, s: RunStats, baseline=True, previous=None, spec=SPEC) -> RunStats:
    evaluate(spec, s, out_root, baseline=baseline, previous=previous)
    return s


@pytest.fixture
def out_root_with_snapshot(tmp_path):
    return tmp_path


def prepare(out_root, hollow: int, total: int = 5) -> RunStats:
    """Срез из total записей, из них hollow — без организации, показания и полей источника."""
    records = [
        {"record_id": f"R{i}", "org": None if i < hollow else "Организация", "indication": None,
         "extra": {"law": None} if i < hollow else {"law": "44-ФЗ", "price_rub": "10"}}
        for i in range(total)
    ]
    snapshot = Path(out_root) / "snapshots/2026-01-01/t/q/records.jsonl"
    snapshot.parent.mkdir(parents=True, exist_ok=True)
    snapshot.write_text(chr(10).join(json.dumps(r) for r in records), encoding="utf-8")
    s = stats(records=total, seen=total, snapshot="snapshots/2026-01-01/t/q/records.jsonl")
    evaluate(SPEC, s, out_root, baseline=True, previous=None)
    return s


def test_clean_run_is_ok(tmp_path):
    assert run(tmp_path, stats()).status == "OK"


def test_collection_error_is_fail(tmp_path):
    s = run(tmp_path, stats(records=0, seen=None, errors=["ConnectionError: сеть"]))
    assert s.status == "FAIL"


def test_http_error_is_fail(tmp_path):
    responses = [{"status": 405, "bytes": 300, "raw": None, "url": "https://x/search", "sec": 1.0}]
    s = run(tmp_path, stats(records=0, seen=None, responses=responses))
    assert s.status == "FAIL" and "HTTP 405" in s.errors[0]


@pytest.mark.parametrize("marker", ["Access Denied", "Request unsuccessful. Incapsula", "Attention Required! | Cloudflare"])
def test_antibot_page_on_store_is_fail_even_with_records(tmp_path, marker):
    ref = RawStore(tmp_path).put(f"<html>{marker}</html>".encode("utf-8"), ".html")
    responses = [{"status": 200, "bytes": 50, "raw": ref, "url": "https://x", "sec": 1.0}]
    s = run(tmp_path, stats(responses=responses))  # записи формально есть, но ответ — страница антибота
    assert s.status == "FAIL" and "антибот" in s.errors[0]


def test_ordinary_page_is_not_antibot(tmp_path):
    ref = RawStore(tmp_path).put(b"<html><table>data</table></html>" + b" " * 300, ".html")
    responses = [{"status": 200, "bytes": 340, "raw": ref, "url": "https://x", "sec": 1.0}]
    assert run(tmp_path, stats(responses=responses)).status == "OK"


# --- пустой результат ---

def test_baseline_query_with_nothing_parsed_is_fail(tmp_path):
    s = run(tmp_path, stats(records=0, seen=191), baseline=True)
    assert s.status == "FAIL" and "191" in s.errors[0]


def test_user_query_with_no_matches_is_not_failure(tmp_path):
    assert run(tmp_path, stats(records=0, seen=0), baseline=False).status == "OK"


def test_user_query_filtered_to_zero_warns(tmp_path):
    s = run(tmp_path, stats(records=0, seen=191), baseline=False)
    assert s.status == "WARN"


def test_source_returned_nothing_on_baseline_is_fail(tmp_path):
    assert run(tmp_path, stats(records=0, seen=0), baseline=True).status == "FAIL"


def test_no_request_and_no_report_is_fail(tmp_path):
    s = run(tmp_path, stats(records=0, seen=None, responses=[]), baseline=False)
    assert s.status == "FAIL" and "ни одного запроса" in s.errors[0]


def test_mirror_without_matches_is_warn_not_fail(tmp_path):
    s = stats(records=0, seen=1718, responses=[])  # выгрузка взята со склада: запросов не было
    evaluate(MIRROR, s, tmp_path, baseline=True, previous=None)
    assert s.status == "WARN" and "нет записей по этой сфере" in s.warnings[0]
    assert run(tmp_path, stats(records=0, seen=1718, responses=[]), baseline=True).status == "FAIL"


def test_all_records_invalid_is_fail(tmp_path):
    s = run(tmp_path, stats(records=0, seen=3, invalid=3))
    assert s.status == "FAIL" and "контракт" in s.errors[0]


# --- недельное окно ---

def test_everything_older_than_week_is_an_empty_result_not_failure(tmp_path):
    s = run(tmp_path, stats(records=0, seen=None, windowed=40), baseline=True)
    assert s.status == "OK" and not s.errors and not s.warnings


def test_baseline_snapshot_of_a_cumulative_list_is_not_failure(tmp_path):
    s = run(tmp_path, stats(records=0, seen=316, baseline_snapshot=True), baseline=True, previous=25)
    assert s.status == "OK" and not s.warnings  # и «меньше половины от прошлого прогона» — не сигнал


def test_undated_records_dropped_by_window_warn(tmp_path):
    s = run(tmp_path, stats(records=0, seen=None, windowed=2, undated=3), baseline=True)
    assert s.status == "WARN" and "без даты" in s.warnings[0]


# --- предупреждения ---

def test_limit_and_invalid_records_warn(tmp_path):
    s = run(tmp_path, stats(limit_reached=True, invalid=2))
    assert s.status == "WARN" and len(s.warnings) == 2


def test_sharp_drop_against_previous_run_warns(tmp_path):
    assert run(tmp_path, stats(records=60), previous=100).status == "OK"
    s = run(tmp_path, stats(records=20), previous=100)
    assert s.status == "WARN" and "половины" in s.warnings[0]
    assert run(tmp_path, stats(records=2), previous=8).status == "OK"  # малая база — не сигнал


def test_empty_response_warns(tmp_path):
    responses = [{"status": 200, "bytes": 10, "raw": None, "url": "https://x", "sec": 1.0}]
    assert run(tmp_path, stats(responses=responses)).status == "WARN"


def test_records_without_fields_look_like_changed_markup(tmp_path, out_root_with_snapshot):
    # 4 из 5 записей без организации, показания и сведений источника — разбор, похоже, сломался
    assert "почти без полей" in " ".join(prepare(out_root_with_snapshot, hollow=4).warnings)


def test_records_with_usual_fields_do_not_warn(tmp_path, out_root_with_snapshot):
    assert "почти без полей" not in " ".join(prepare(out_root_with_snapshot, hollow=0).warnings)


def test_error_outranks_warning(tmp_path):
    assert run(tmp_path, stats(errors=["boom"], limit_reached=True)).status == "FAIL"
