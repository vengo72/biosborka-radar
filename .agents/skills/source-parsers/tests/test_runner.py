"""Прогон источника: срез, сырьё на складе, недельное окно, накопитель недели, ротация."""

import json
import os
import time
from datetime import date, timedelta

from parsers.runner import (SourceSpec, add_to_week, build_week_report, cutoff_day, in_window,
                            previous_ids, previous_records, prune, run_source, snapshot_name,
                            snapshot_problems, week_key, week_records)
from parsers.store import RawStore

from helpers import days_ago, make_record, this_week_ago

NO_WINDOW = {"window_days": None}  # в этих тестах окно не мешает


def make_spec(collect=None, **overrides) -> SourceSpec:
    base = dict(id="t_src", title="Тестовый", country="jp", kind="trials", access="api",
                collect=collect or (lambda query, fetcher, limit: iter([make_record(record_id="R1")])),
                default_query="запрос")
    base.update(overrides)
    return SourceSpec(**base)


def run(tmp_path, spec, query="запрос", sphere=None, limit=10, **kwargs):
    return run_source(spec, query, sphere, {}, tmp_path, limit, **kwargs)


def read(path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# --- срез и сырьё ---

def test_snapshot_name_separates_spheres():
    assert snapshot_name("prostate cancer", None) == "prostate-cancer"
    assert snapshot_name("JPRN*", "oncology") == "jprn.oncology"
    assert snapshot_name("", None) == "default" and snapshot_name("  ", "oncology") == "default.oncology"


def test_records_are_written_and_raw_lies_on_store(tmp_path):
    def collect(query, fetcher, limit):
        yield make_record(record_id="R1", raw_ref=fetcher.save_raw(b"x", ".txt"))
        yield make_record(record_id="R2", raw_ref=fetcher.save_raw(b"y", ".txt"))

    stats = run(tmp_path, make_spec(collect), **NO_WINDOW)
    assert (stats.records, stats.errors, stats.status) == (2, [], "OK")
    records = read(tmp_path / stats.snapshot)
    assert [r["record_id"] for r in records] == ["R1", "R2"]
    assert all(r["source"] == "t_src" and r["collected_at"] for r in records)
    for record in records:
        assert record["raw_ref"].startswith("raw-store/")  # в каталоге среза — только записи
        assert (tmp_path / record["raw_ref"]).exists()
    assert [p.name for p in (tmp_path / stats.snapshot).parent.iterdir()] == ["records.jsonl"]
    assert snapshot_problems(tmp_path, stats.snapshot) == (2, [])


def test_same_raw_is_not_duplicated_between_snapshots(tmp_path):
    def collect(query, fetcher, limit):
        yield make_record(raw_ref=fetcher.save_raw(b"same-big-export", ".csv"))

    first = run(tmp_path, make_spec(collect), sphere="oncology", **NO_WINDOW)
    second = run(tmp_path, make_spec(collect), sphere="cardiology", **NO_WINDOW)
    refs = {read(tmp_path / s.snapshot)[0]["raw_ref"] for s in (first, second)}
    assert len(refs) == 1 and len(list((tmp_path / "raw-store").rglob("*.csv"))) == 1


def test_limit_is_reported_not_silently_cut(tmp_path):
    def many(query, fetcher, limit):
        fetcher.seen = 50
        for i in range(50):
            yield make_record(record_id=f"R{i}")

    stats = run(tmp_path, make_spec(many), limit=5, **NO_WINDOW)
    assert stats.records == 5 and stats.limit_reached and stats.seen == 50


def test_invalid_records_are_counted_not_written(tmp_path):
    def mixed(query, fetcher, limit):
        yield make_record(record_id="OK")
        yield make_record(record_id="BAD", title="")

    stats = run(tmp_path, make_spec(mixed), **NO_WINDOW)
    assert stats.records == 1 and stats.invalid == 1
    assert len(read(tmp_path / stats.snapshot)) == 1


def test_crash_keeps_already_collected_records(tmp_path):
    def broken(query, fetcher, limit):
        yield make_record(record_id="R1")
        raise ConnectionError("сеть недоступна")

    stats = run(tmp_path, make_spec(broken), **NO_WINDOW)
    assert stats.records == 1 and len(read(tmp_path / stats.snapshot)) == 1
    assert stats.errors and stats.errors[0].startswith("ConnectionError")


def test_missing_raw_reference_is_pinned_to_last_response_with_warning(tmp_path):
    def loose(query, fetcher, limit):
        fetcher.save_raw(b"page", ".html")
        yield make_record(record_id="R1")
        yield make_record(record_id="R2")

    stats = run(tmp_path, make_spec(loose), **NO_WINDOW)
    assert stats.records == 2 and len(stats.warnings) == 1 and "подставлен последний ответ" in stats.warnings[0]
    assert snapshot_problems(tmp_path, stats.snapshot) == (2, [])


def test_empty_result_leaves_no_snapshot(tmp_path):
    def dead(query, fetcher, limit):
        fetcher.seen = 0
        return iter([])

    stats = run(tmp_path, make_spec(dead), **NO_WINDOW)
    assert stats.records == 0 and stats.snapshot is None
    assert not list((tmp_path / "snapshots").rglob("records.jsonl"))


def test_blocked_and_browser_without_delivery(tmp_path):
    blocked = run(tmp_path, make_spec(access="blocked", notes="антибот"), **NO_WINDOW)
    assert blocked.status == "BLOCKED" and blocked.notes == ["антибот"] and not (tmp_path / "snapshots").exists()
    browser = run(tmp_path, make_spec(access="browser"), **NO_WINDOW)
    assert browser.status == "FAIL" and "сырьё не доставлено" in browser.errors[0]


def test_snapshot_problems_detect_broken_contract(tmp_path):
    ref = RawStore(tmp_path).put(b"x", ".bin")
    rows = [
        dict(source="t", record_type="trial", record_id="A", url="https://x", title="A",
             collected_at="2026-01-01T00:00:00+00:00", raw_ref=ref, dates={"d": days_ago(0)}),
        dict(source="t", record_type="trial", record_id="A", url="https://x", title="B",
             collected_at="2026-01-01T00:00:00+00:00", raw_ref="raw-store/00/missing.bin", dates={"d": "01.01.2026"}),
        dict(source="t", record_type="trial", record_id="", url="https://x", title="C",
             collected_at="2026-01-01T00:00:00+00:00", raw_ref=None, dates={}),
    ]
    snapshot = tmp_path / "snapshots/2026-01-01/t/q/records.jsonl"
    snapshot.parent.mkdir(parents=True)
    snapshot.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    count, problems = snapshot_problems(tmp_path, "snapshots/2026-01-01/t/q/records.jsonl")
    assert count == 3
    joined = "\n".join(problems)
    assert "сырой ответ не найден" in joined and "не в YYYY-MM-DD" in joined
    assert "нет полей record_id" in joined and "повторяющиеся идентификаторы: A" in joined


def test_previous_records_finds_same_query_in_earlier_run(tmp_path):
    for run_id, n in (("20260101T000000Z", 40), ("20260102T000000Z", 9)):
        folder = tmp_path / "runs" / run_id
        folder.mkdir(parents=True)
        (folder / "report.json").write_text(json.dumps({"jobs": [
            {"source": "t", "query": "q", "sphere": None, "records": n, "status": "WARN"}]}), encoding="utf-8")
    assert previous_records(tmp_path, "t", "q", None, before_run="20260102T000000Z") == 40
    assert previous_records(tmp_path, "t", "q", None, before_run="20260102T000001Z") == 9
    assert previous_records(tmp_path, "t", "q", "cardiology", before_run="20260102T000001Z") is None
    assert previous_records(tmp_path, "t", "q", None, before_run="20260101T000000Z") is None


# --- недельное окно ---

def test_window_keeps_only_last_week(tmp_path):
    def collect(query, fetcher, limit):
        fetcher.seen = 3
        yield make_record(record_id="fresh", dates={"registration": days_ago(6)})
        yield make_record(record_id="old", dates={"registration": days_ago(8)})
        yield make_record(record_id="undated", dates={})

    stats = run(tmp_path, make_spec(collect), window_days=7)
    assert [r["record_id"] for r in read(tmp_path / stats.snapshot)] == ["fresh"]
    assert stats.windowed == 1 and stats.undated == 1 and stats.records == 1


def test_window_off_keeps_everything(tmp_path):
    def collect(query, fetcher, limit):
        yield make_record(record_id="old", dates={"registration": "2001-01-01"})
        yield make_record(record_id="undated", dates={})

    stats = run(tmp_path, make_spec(collect), window_days=None)
    assert stats.records == 2 and stats.windowed == 0 and stats.undated == 0


def test_scope_carries_window_start_for_site_side_date_filters(tmp_path):
    """Адаптер узнаёт начало окна, чтобы отбирать записи по дате на самом сайте (ЕАПВ, ЕИС)."""
    seen = {}

    def collect(query, fetcher, limit):
        seen.update(fetcher.scope)
        return
        yield  # pragma: no cover

    run(tmp_path, make_spec(collect), window_days=7)
    assert seen["window_start"] == (date.today() - timedelta(days=7)).isoformat()
    run(tmp_path, make_spec(collect), window_days=None)
    assert seen["window_start"] is None  # окно выключено — сайту фильтровать не по чему


def test_planned_dates_do_not_open_the_week_window(tmp_path):
    """Дата окончания исследования в 2032 году не делает исследование новым."""
    cutoff = cutoff_day(7)
    old = make_record(dates={"registered": days_ago(30), "study_end": "2032-12-08", "recruiting_start": "2026-12-08"})
    assert in_window(old, cutoff, None) is False
    assert in_window(make_record(dates={"study_start": "2026-12-08", "bid_deadline": "2026-12-01"}), cutoff, None) is None
    # плановые сроки зеркала ICTRP: включение первого пациента и завершение результатов
    assert in_window(make_record(dates={"registration": days_ago(40), "enrollment": "2027-03-31"}), cutoff, None) is False
    assert in_window(make_record(dates={"registration": days_ago(40), "results_completed": "2029-12-31"}), cutoff, None) is False
    fresh = make_record(dates={"registered": days_ago(2), "study_end": "2032-12-08"})
    assert in_window(fresh, cutoff, None) is True


def test_week_store_ignores_old_registration_with_future_end_date(tmp_path):
    week = week_key()
    old = {"source": "a", "record_id": "old", "title": "Старое", "url": "https://x", "record_type": "trial",
           "dates": {"registered": days_ago(30), "study_end": "2032-12-08"}, "raw_ref": None, "extra": {}}
    assert add_to_week(tmp_path, [old], "oncology", "r1") == 0 and week_records(tmp_path, week) == []


def test_nothing_new_this_week_is_an_empty_result_with_a_note(tmp_path):
    def collect(query, fetcher, limit):
        fetcher.seen = 2
        yield make_record(record_id="old", dates={"registration": days_ago(20)})
        yield make_record(record_id="older", dates={"registration": days_ago(30)})

    stats = run(tmp_path, make_spec(collect), window_days=7)
    assert stats.records == 0 and stats.snapshot is None and not stats.errors
    assert "новых записей нет" in stats.notes[-1] and "2 старше окна" in stats.notes[-1]


def test_cutoff_and_in_window_rules():
    cutoff = cutoff_day(7)
    assert cutoff == date.today() - timedelta(days=7)
    assert cutoff_day(0) is None
    assert in_window(make_record(dates={"d": days_ago(7)}), cutoff, None) is True
    assert in_window(make_record(dates={"d": days_ago(8)}), cutoff, None) is False
    assert in_window(make_record(dates={}), cutoff, None) is None
    assert in_window(make_record(dates={}), None, None) is True
    assert in_window(make_record(record_id="X"), cutoff, {"X"}) is False  # режим diff: было в прошлом срезе
    assert in_window(make_record(record_id="Y"), cutoff, {"X"}) is True


def listing(query, fetcher, limit):
    fetcher.seen = 3
    for rid in ("A", "B", "C"):
        yield make_record(record_id=rid, dates={})  # у накопительных списков даты события нет


STATE = snapshot_name("t_src запрос", None)


def test_diff_mode_first_run_is_baseline_and_remembers_all_ids(tmp_path):
    # в первый раз всё выглядит новым — это базовый срез, а не новости
    stats = run(tmp_path, make_spec(listing, window_mode="diff"), window_days=7)
    assert stats.records == 0 and stats.snapshot is None and not stats.errors and stats.baseline_snapshot
    assert any("базовый срез" in note for note in stats.notes)
    assert previous_ids(tmp_path, STATE) == {"A", "B", "C"}


def test_diff_mode_keeps_only_records_new_since_previous_state(tmp_path):
    run(tmp_path, make_spec(listing, window_mode="diff"), window_days=7)  # базовый срез
    stats = run(tmp_path, make_spec(listing, window_mode="diff"), window_days=7)
    assert stats.records == 0 and stats.windowed == 3  # файл не менялся — новых нет

    stats = run(tmp_path, make_spec(lambda q, f, l: iter([*listing(q, f, l), make_record(record_id="NEW", dates={})]),
                                    window_mode="diff"), window_days=7)
    assert [r["record_id"] for r in read(tmp_path / stats.snapshot)] == ["NEW"] and stats.windowed == 3
    assert previous_ids(tmp_path, STATE) == {"A", "B", "C", "NEW"}


def test_diff_state_survives_pruning_of_daily_snapshots(tmp_path):
    run(tmp_path, make_spec(listing, window_mode="diff"), window_days=7)
    prune(tmp_path, keep_days=7)  # суточные срезы уходят, состояние — остаётся
    stats = run(tmp_path, make_spec(listing, window_mode="diff"), window_days=7)
    assert stats.records == 0 and not any("базовый срез" in note for note in stats.notes)


def test_diff_mode_ignores_limit_so_nothing_looks_new_later(tmp_path):
    def big(query, fetcher, limit):
        for i in range(40):
            yield make_record(record_id=f"P{i}", dates={})

    run(tmp_path, make_spec(big, window_mode="diff"), window_days=7)
    stats = run(tmp_path, make_spec(big, window_mode="diff"), limit=5, window_days=7)
    assert stats.records == 0 and not stats.limit_reached
    assert len(previous_ids(tmp_path, STATE)) == 40


def test_price_list_uses_diff_mode():
    from parsers.registry import SOURCES
    assert SOURCES["jp_mhlw"].window_mode == "diff"


# --- накопитель недели и отчёт ---

def test_week_store_keeps_this_week_only_without_dups_and_raw(tmp_path):
    week = week_key()
    records = [
        {"source": "a", "record_id": "1", "title": "T", "url": "https://x", "record_type": "trial",
         "dates": {"registration": days_ago(0)}, "raw_ref": "raw-store/00/x.bin", "extra": {}, "org": None},
        {"source": "a", "record_id": "old", "title": "Прошлая неделя", "url": "https://x", "record_type": "trial",
         "dates": {"registration": days_ago(14)}, "raw_ref": None, "extra": {}},
    ]
    assert add_to_week(tmp_path, records, "oncology", "run-1") == 1
    stored = week_records(tmp_path, week)
    assert [r["record_id"] for r in stored] == ["1"]
    assert stored[0]["raw_ref"] is None and stored[0]["spheres"] == ["oncology"] and stored[0]["run_id"] == "run-1"
    # повтор — не дублирует; более полная запись — заменяет
    assert add_to_week(tmp_path, records, "oncology", "run-2") == 0
    # запись уже в отчёте без сферы, а пришла со сферой — сфера дополняется, запись не дублируется
    assert add_to_week(tmp_path, [records[0]], "cardiology", "run-2b") == 0
    assert week_records(tmp_path, week)[0]["spheres"] == ["oncology", "cardiology"]
    fuller = dict(records[0], org="Компания", indication="Рак предстательной железы")
    assert add_to_week(tmp_path, [fuller], "oncology", "run-3") == 0
    kept = week_records(tmp_path, week)
    assert len(kept) == 1 and kept[0]["org"] == "Компания" and kept[0]["spheres"] == ["oncology", "cardiology"]  # сферы не потерялись


def test_run_feeds_week_store_and_week_report(tmp_path):
    def collect(query, fetcher, limit):
        yield make_record(record_id="fresh", title="Новое исследование", org="Спонсор",
                          dates={"registration": this_week_ago(1)})  # событие текущей недели — попадает в накопитель

    stats = run(tmp_path, make_spec(collect), sphere="oncology", window_days=7, run_id="r1")
    assert stats.week_added == 1
    md, js, count = build_week_report(tmp_path, week_key(), {"t_src": "Тестовый источник"},
                                     {"oncology": "Онкология"})
    assert count == 1
    text = md.read_text(encoding="utf-8")
    assert f"# Радар: исследования недели {week_key()}" in text
    assert "Тестовый источник: 1" in text and "Новое исследование" in text and "Спонсор" in text
    assert "Онкология: 1" in text and "сфера: Онкология" in text
    assert json.loads(js.read_text(encoding="utf-8"))["records"] == 1


def test_empty_week_report(tmp_path):
    md, _, count = build_week_report(tmp_path, "2000-W01", {}, {})
    assert count == 0 and "За эту неделю записей нет" in md.read_text(encoding="utf-8")


# --- ротация ---

def dated_tree(tmp_path, days: int, record_id="R"):
    """Срез, отчёт прогона и файл сырья, созданные days дней назад."""
    day = (date.today() - timedelta(days=days)).isoformat()
    ref = RawStore(tmp_path).put(f"{record_id}-raw".encode(), ".bin")
    snapshot = tmp_path / "snapshots" / day / "t" / "q" / "records.jsonl"
    snapshot.parent.mkdir(parents=True)
    snapshot.write_text(json.dumps({"record_id": record_id, "raw_ref": ref}) + "\n", encoding="utf-8")
    run_id = day.replace("-", "") + "T000000Z"
    (tmp_path / "runs" / run_id).mkdir(parents=True)
    (tmp_path / "runs" / run_id / "report.json").write_text("{}", encoding="utf-8")
    for path in (snapshot, tmp_path / "runs" / run_id / "report.json", tmp_path / ref):
        stamp = time.time() - days * 86400
        os.utime(path, (stamp, stamp))
    return ref


def test_prune_removes_what_outlived_keep_days_and_keeps_the_rest(tmp_path):
    old_raw = dated_tree(tmp_path, 9)
    fresh_raw = dated_tree(tmp_path, 1, "F")
    (tmp_path / "cache").mkdir()
    (tmp_path / "cache" / "old.csv").write_text("x", encoding="utf-8")
    (tmp_path / "weekly" / "2000-W01").mkdir(parents=True)
    (tmp_path / "weekly" / "2000-W01" / "records.jsonl").write_text("{}", encoding="utf-8")

    removed = prune(tmp_path, keep_days=7)

    assert not (tmp_path / "snapshots" / days_ago(9)).exists()
    assert (tmp_path / "snapshots" / days_ago(1)).exists()
    assert removed["snapshots"] == 1 and removed["runs"] == 1
    assert not (tmp_path / old_raw).exists() and (tmp_path / fresh_raw).exists()  # сырьё без ссылок ушло
    assert not (tmp_path / "cache").exists()  # раскладка прежних версий
    assert (tmp_path / "weekly" / "2000-W01" / "records.jsonl").exists()  # результат недели не трогается
    assert removed["freed"] > 0
