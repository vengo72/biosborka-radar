"""Командный интерфейс: планирование запросов, недельное окно, прогон, отчёт недели, уборка."""

import json
import subprocess
import sys

import pytest

import parsers.cli as cli
from parsers.runner import SourceSpec, week_key
from parsers.store import RawStore

from helpers import days_ago, make_record, this_week_ago

SPHERE = {"oncology": "Онкология", "cardiology": "Кардиология"}


def args(*argv):
    return cli.build_parser().parse_args(list(argv))


def plan(*argv):
    return cli.plan_jobs(args(*argv), details=True)


# --- планирование: что и с каким запросом выполняется ---

def test_base_mode_gives_each_source_the_sphere_term_in_its_language():
    jobs = plan("run", "--base", "--sphere", "oncology", "--source", "jp_pmda")
    assert [(j.query, j.sphere, j.baseline) for j in jobs] == [("cancer", "oncology", True)]
    assert jobs[0].scope["terms"]["ja"] == "がん" and jobs[0].scope["details"] is True


def test_base_mode_keeps_jrct_to_one_feed_instead_of_many_searches():
    jobs = plan("run", "--base", "--source", "jp_jrct")
    assert len(jobs) == 10 and {j.query for j in jobs} == {""}  # одна лента свежих, сферы — локально


def test_base_mode_mirror_sources_keep_prefix_and_get_terms_in_scope():
    jobs = plan("run", "--base", "--source", "jp_uminctr")
    assert len(jobs) == 10 and {j.query for j in jobs} == {"JPRN*"}
    assert all(j.scope["terms"]["zh"] for j in jobs)


def test_base_mode_maps_spheres_only_where_source_can_select():
    jobs = plan("run", "--base", "--source", "ru_zakupki", "--source", "jp_mhlw")
    mhlw = [j for j in jobs if j.spec.id == "jp_mhlw"]
    zakupki = [j for j in jobs if j.spec.id == "ru_zakupki"]
    assert len(mhlw) == 10 and [j.query for j in mhlw] == [j.sphere for j in mhlw]
    assert len(zakupki) == 1 and zakupki[0].sphere is None  # не ищет по сферам — один раз


def test_query_mode_sends_user_text_to_sources_that_accept_it():
    jobs = plan("run", "--query", "  абиратерон ", "--source", "jp_jrct", "--source", "jp_uminctr", "--source", "cn_nmpa")
    assert [(j.spec.id, j.query, j.text, j.baseline) for j in jobs] == [
        ("jp_jrct", "абиратерон", "абиратерон", False),
        ("jp_uminctr", "JPRN*", "абиратерон", False),  # зеркало ищет по словам локально
    ]  # cn_nmpa закрыт и не принимает запросы пользователя


def test_all_mode_uses_default_queries():
    jobs = plan("run", "--all", "--source", "jp_pmda", "--source", "ru_zakupki")
    assert [(j.spec.id, j.query, j.sphere) for j in jobs] == [("jp_pmda", "", None), ("ru_zakupki", "абиратерон", None)]


def test_all_mode_skips_blocked_and_key_sources():
    ids = {j.spec.id for j in plan("run", "--all")}
    assert not ids & {"cn_nmpa", "cn_cde", "cn_chinadrugtrials"}
    assert {"jp_jrct", "jp_uminctr", "ru_zakupki", "ru_grls"} <= ids


def test_unknown_source_and_sphere_are_rejected():
    with pytest.raises(SystemExit, match="неизвестные источники"):
        plan("run", "--all", "--source", "nope")
    with pytest.raises(SystemExit, match="неизвестные сферы"):
        plan("run", "--base", "--sphere", "nope")
    with pytest.raises(SystemExit, match="пустой запрос"):
        plan("run", "--query", "   ")


def test_no_details_flag_reaches_scope():
    assert cli.plan_jobs(args("run", "--base", "--source", "jp_jrct", "--no-details"), details=False)[0].scope["details"] is False


def test_delivered_mode_takes_browser_sources_and_names_run_after_folder(tmp_path):
    (tmp_path / "前列腺癌").mkdir()
    jobs = plan("run", "--from", str(tmp_path / "前列腺癌"))
    assert sorted(j.spec.id for j in jobs) == ["cn_cde", "cn_chictr", "cn_chinadrugtrials"]  # все домены с доступом browser
    assert jobs[0].query == "前列腺癌" and jobs[0].scope["from_dir"] == str(tmp_path / "前列腺癌") and jobs[0].baseline


# --- недельное окно ---

def test_window_is_a_week_everywhere_except_user_query():
    assert cli.window_for(args("run", "--base")) == 7
    assert cli.window_for(args("run", "--all")) == 7
    assert cli.window_for(args("run", "--query", "x")) is None  # запрос пользователя ищет за всё время
    assert cli.window_for(args("run", "--query", "x", "--window", "30")) == 30
    assert cli.window_for(args("run", "--base", "--window", "0")) is None


def test_runs_apply_week_window(tmp_path, monkeypatch, capsys):
    def collect(query, fetcher, limit):
        fetcher.seen = 2
        yield make_record(record_id="fresh", dates={"registration": this_week_ago(2)})
        yield make_record(record_id="old", dates={"registration": days_ago(30)})

    monkeypatch.setattr(cli, "SOURCES", {"t": SourceSpec(id="t", title="Т", country="jp", kind="trials",
                                                          access="api", collect=collect)})
    assert cli.main(["run", "--source", "t", "--out", str(tmp_path), "--no-prune"]) == 0
    out = capsys.readouterr().out
    assert "1 зап. из 2" in out and "за пределами недели: 1" in out and "Окно: 7 дн." in out
    assert "в отчёт недели добавлено: 1" in out and f"Отчёт недели {week_key()}" in out


def test_user_query_runs_without_window(tmp_path, monkeypatch, capsys):
    def collect(query, fetcher, limit):
        fetcher.seen = 1
        yield make_record(record_id="old", dates={"registration": "2010-01-01"})

    monkeypatch.setattr(cli, "SOURCES", {"t": SourceSpec(id="t", title="Т", country="jp", kind="trials",
                                                          access="api", collect=collect, user_query=True)})
    assert cli.main(["run", "--query", "старое", "--source", "t", "--out", str(tmp_path), "--no-prune"]) == 0
    out = capsys.readouterr().out
    assert "1 зап." in out and "Окно: выключено" in out and "за пределами недели" not in out
    # событие не на этой неделе — в отчёт недели не попадает
    assert "в отчёт недели добавлено" not in out


# --- сквозной прогон на подменном реестре ---

def fake_registry(monkeypatch, collect) -> dict:
    specs = {"t_ok": SourceSpec(id="t_ok", title="Рабочий", country="jp", kind="trials", access="api",
                                collect=collect, default_query="запрос", sphere_lang="en"),
             "t_blocked": SourceSpec(id="t_blocked", title="Закрытый", country="ru", kind="approvals",
                                     access="blocked", collect=None, notes="антибот")}
    monkeypatch.setattr(cli, "SOURCES", specs)
    return specs


def dated(dates):
    def collect(query, fetcher, limit):
        fetcher.seen = 7
        for i in range(7):
            yield make_record(record_id=f"R{i}", raw_ref=fetcher.save_raw(b"page", ".html"), dates=dates)

    return collect


def test_run_then_check_roundtrip(tmp_path, monkeypatch, capsys):
    fake_registry(monkeypatch, dated({"registration": this_week_ago(1)}))
    assert cli.main(["run", "--source", "t_ok", "--out", str(tmp_path), "--no-prune"]) == 0
    out = capsys.readouterr().out
    assert "OK      t_ok" in out and "7 зап. из 7" in out and "FAIL 0" in out
    report_file = next((tmp_path / "runs").glob("*/report.json"))
    report = json.loads(report_file.read_text(encoding="utf-8"))
    assert report["summary"] == {"OK": 1, "WARN": 0, "FAIL": 0, "BLOCKED": 0}
    assert report["window_days"] == 7 and report["jobs"][0]["title"] == "Рабочий"

    assert cli.main(["check", "--out", str(tmp_path)]) == 0
    assert "7 записей, нарушений 0" in capsys.readouterr().out


def test_failed_run_returns_nonzero_and_check_reports_it(tmp_path, monkeypatch, capsys):
    def broken(query, fetcher, limit):
        raise ConnectionError("сеть недоступна")
        yield  # pragma: no cover

    fake_registry(monkeypatch, broken)
    assert cli.main(["run", "--source", "t_ok", "--out", str(tmp_path), "--no-prune"]) == 1
    assert "FAIL    t_ok" in capsys.readouterr().out
    assert cli.main(["check", "--out", str(tmp_path)]) == 1


def test_all_mode_and_blocked_source(tmp_path, monkeypatch, capsys):
    fake_registry(monkeypatch, dated({"registration": this_week_ago(1)}))
    assert cli.main(["run", "--all", "--out", str(tmp_path), "--no-prune"]) == 0  # закрытый в общий прогон не входит
    assert "OK      t_ok" in capsys.readouterr().out
    assert cli.main(["run", "--source", "t_blocked", "--out", str(tmp_path), "--no-prune"]) == 0
    out = capsys.readouterr().out
    assert "BLOCKED t_blocked" in out and "BLOCKED 1" in out


def test_check_detects_tampered_snapshot(tmp_path, monkeypatch, capsys):
    fake_registry(monkeypatch, dated({"registration": this_week_ago(1)}))
    cli.main(["run", "--source", "t_ok", "--out", str(tmp_path), "--no-prune"])
    report = json.loads(next((tmp_path / "runs").glob("*/report.json")).read_text(encoding="utf-8"))
    (tmp_path / json.loads((tmp_path / report["jobs"][0]["snapshot"]).read_text(encoding="utf-8").splitlines()[0])["raw_ref"]).unlink()
    assert cli.main(["check", "--out", str(tmp_path)]) == 1
    assert "сырой ответ не найден" in capsys.readouterr().out


def test_check_without_reports(tmp_path, capsys):
    assert cli.main(["check", "--out", str(tmp_path)]) == 1
    assert "отчётов прогонов нет" in capsys.readouterr().out


def test_list_prints_every_domain(capsys):
    assert cli.cmd_list(args("list")) == 0
    out = capsys.readouterr().out
    for spec in cli.SOURCES.values():
        assert spec.id in out and spec.access in out
    assert cli.cmd_list(args("list", "--spheres")) == 0
    assert "онкология" in capsys.readouterr().out.lower()


# --- отчёт недели и уборка ---

def test_weekly_command_builds_report(tmp_path, monkeypatch, capsys):
    fake_registry(monkeypatch, dated({"registration": this_week_ago(1)}))
    cli.main(["run", "--source", "t_ok", "--out", str(tmp_path), "--no-prune"])
    capsys.readouterr()
    assert cli.main(["weekly", "--out", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert f"Неделя {week_key()}: 7 записей" in out
    assert (tmp_path / "weekly" / week_key() / "report.md").exists()
    assert cli.main(["weekly", "--week", "2000-W01", "--out", str(tmp_path)]) == 0
    assert "2000-W01: 0 записей" in capsys.readouterr().out


def test_run_prunes_data_older_than_keep_days(tmp_path, monkeypatch, capsys):
    import os
    import time
    from datetime import date, timedelta
    fake_registry(monkeypatch, dated({"registration": this_week_ago(1)}))
    stale = tmp_path / "snapshots" / (date.today() - timedelta(days=20)).isoformat()
    stale.mkdir(parents=True)
    assert cli.main(["run", "--source", "t_ok", "--out", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "Уборка (хранение 7 дн.)" in out and "срезов 1" in out
    assert not stale.exists()


def test_no_prune_keeps_everything(tmp_path, monkeypatch, capsys):
    fake_registry(monkeypatch, dated({"registration": this_week_ago(1)}))
    cli.main(["run", "--source", "t_ok", "--out", str(tmp_path), "--no-prune"])
    assert "Уборка" not in capsys.readouterr().out


def test_prune_command(tmp_path, capsys):
    assert cli.main(["prune", "--out", str(tmp_path)]) == 0
    assert "Удалено срезов 0" in capsys.readouterr().out


def test_delivered_folder_is_removed_after_successful_parsing(tmp_path, monkeypatch, capsys):
    folder = tmp_path / "delivery"
    folder.mkdir()
    (folder / "list.json").write_text("{}", encoding="utf-8")

    def collect(query, fetcher, limit):
        yield make_record(record_id="R1", raw_ref=fetcher.save_raw(b"{}", ".json"), dates={"approval": this_week_ago(1)})

    spec = SourceSpec(id="b", title="Браузерный", country="cn", kind="trials", access="browser", collect=collect)
    monkeypatch.setattr(cli, "SOURCES", {"b": spec})
    assert cli.main(["run", "--source", "b", "--from", str(folder), "--out", str(tmp_path), "--no-prune"]) == 0
    assert "OK      b" in capsys.readouterr().out and not folder.exists()


def test_radar_py_runs_as_script():
    from helpers import SCRIPTS

    listed = subprocess.run([sys.executable, str(SCRIPTS / "radar.py"), "list"], capture_output=True,
                            text=True, encoding="utf-8", timeout=60)
    assert listed.returncode == 0, listed.stderr
    assert "jp_jrct" in listed.stdout and "cn_cde" in listed.stdout
    bare = subprocess.run([sys.executable, str(SCRIPTS / "radar.py"), "run"], capture_output=True,
                          text=True, encoding="utf-8", timeout=60)
    assert bare.returncode != 0 and "--base" in bare.stderr + bare.stdout
