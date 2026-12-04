"""chinadrugtrials: разбор доставленного браузером сырья (список и карточки)."""

import json
from pathlib import Path

import pytest

import parsers.cli as cli
from parsers.domains.chinadrugtrials import build_record, collect_delivered, parse_detail, parse_list
from parsers.runner import SourceSpec, run_source

from helpers import load_fixture

LIST = load_fixture("chinadrugtrials_list.html")
DETAIL = load_fixture("chinadrugtrials_detail.html")


def test_parse_list_reads_counter_and_rows():
    total, items = parse_list(LIST)
    assert total == 417 and len(items) == 3
    first = items[0]
    assert first["reg_no"] == "CTR20264467"
    assert first["hash"] == "8db21e6156ba49e59c526c9ba0765674" and first["row"] == "1"
    assert first["drug"] == "注射用JNJ-98768111" and first["indication"] == "前列腺癌"
    assert first["status"] == "进行中 尚未招募"


def test_parse_list_without_rows():
    assert parse_list("<html><body>разметка изменилась</body></html>") == (None, [])


def test_parse_detail_reads_whitelisted_fields_and_countries():
    fields = parse_detail(DETAIL)
    assert fields["reg_no"] == "CTR20264467"
    assert fields["sponsor"] == "强生（中国）投资有限公司"
    assert fields["first_posted"] == "2026-11-25"
    assert fields["protocol_version_date"] == "2026-07-29"
    assert fields["phase"] == "I期" and fields["trial_scope"] == "国际多中心试验"
    assert fields["countries"] == ["中国", "美国"]
    assert fields["target_enrollment"] == "国内: 12 ； 国际: 100 ；"


def test_drug_loses_empty_former_name_tail():
    assert build_record({"drug": "片剂甲 曾用名:"}, None, None).extra["drug"] == "片剂甲"
    assert build_record({"drug": "片剂乙"}, None, None).extra["drug"] == "片剂乙"


def test_private_contacts_never_leave_the_card():
    page = """<html><body><table class="searchDetailTable">
    <tr><th>登记号</th><td>CTR1</td><th>试验状态</th><td>进行中</td></tr>
    <tr><th>申请人联系人</th><td>Иванов Иван</td><th>首次公示信息日期</th><td>2026-11-25</td></tr>
    <tr><th>申请人名称</th><td>Синтетическая компания</td></tr></table>
    <table class="searchDetailTable"><tr><td>1</td><td>姓名</td><td>Петров Пётр</td><td>学位</td><td>博士</td></tr>
    <tr><td>电话</td><td>+7-999-000-00-00</td><td>Email</td><td>person@example.org</td></tr></table>
    <table class="searchDetailTable"><tr><th>序号</th><th>机构名称</th><th>主要研究者</th><th>国家或地区</th></tr>
    <tr><td>1</td><td>Клиника</td><td>Сидорова Анна</td><td>中国</td></tr></table>
    </body></html>"""
    record = build_record(None, parse_detail(page), None)
    dumped = str(record.extra) + str(record.org) + record.title
    for private in ("Иванов", "Петров", "Сидорова", "+7-999", "person@example.org", "Клиника"):
        assert private not in dumped, private
    assert record.dates == {"first_posted": "2026-11-25"} and record.extra["countries"] == ["中国"]
    assert record.org == "Синтетическая компания"


def delivered_dir(base, with_card=True):
    base.mkdir(parents=True, exist_ok=True)
    folder = base / "前列腺癌"
    folder.mkdir()
    (folder / "list.html").write_text(LIST, encoding="utf-8", newline="")
    if with_card:
        (folder / "detail_CTR20264467.html").write_text(DETAIL, encoding="utf-8", newline="")
    return folder


def delivered_fetcher(folder):
    fetcher = __import__("helpers").FakeFetcher()
    fetcher.source_id = "cn_chinadrugtrials"
    fetcher.scope = {"from_dir": str(folder)}
    return fetcher


def test_delivered_records_are_full_when_cards_present(tmp_path):
    fetcher = delivered_fetcher(delivered_dir(tmp_path))
    records = list(collect_delivered("前列腺癌", fetcher, 25))
    assert len(records) == 1  # карточка доставлена для одного исследования — выдана полная запись
    record = records[0]
    assert record.validate() == [] and record.source == "cn_chinadrugtrials" and record.record_type == "trial"
    assert record.record_id == "CTR20264467"
    assert record.title == "JNJ-98768111治疗晚期前列腺癌"
    assert record.org == "强生（中国）投资有限公司"
    assert record.indication == "前列腺癌"
    assert record.dates == {"first_posted": "2026-11-25", "protocol_version_date": "2026-07-29"}
    assert record.extra["phase"] == "I期" and record.extra["countries"] == ["中国", "美国"]
    assert fetcher.store.path(record.raw_ref).read_bytes() == DETAIL.encode("utf-8")  # ссылка на карточку
    assert fetcher.seen == 417 and any("карточки доставлены для 1" in n for n in fetcher.notes)


def test_without_cards_records_come_from_list_and_say_so(tmp_path):
    fetcher = delivered_fetcher(delivered_dir(tmp_path, with_card=False))
    records = list(collect_delivered("前列腺癌", fetcher, 25))
    assert [r.record_id for r in records] == ["CTR20264467", "CTR20264427", "CTR20264292"]
    assert records[0].org is None and records[0].dates == {}  # спонсор и даты есть только в карточке
    assert any("карточки не доставлены" in n for n in fetcher.notes)


def test_missing_list_is_an_error_not_empty_result(tmp_path):
    (tmp_path / "empty").mkdir()
    with pytest.raises(RuntimeError, match="нет list.html"):
        list(collect_delivered("", delivered_fetcher(tmp_path / "empty"), 25))


def test_changed_list_markup_is_an_error(tmp_path):
    folder = tmp_path / "changed"
    folder.mkdir()
    (folder / "list.html").write_text("<html><body>иная разметка</body></html>", encoding="utf-8")
    with pytest.raises(RuntimeError, match="разметка"):
        list(collect_delivered("", delivered_fetcher(folder), 25))


def test_browser_source_without_delivered_files_fails_with_instruction(tmp_path):
    spec = SourceSpec(id="b", title="Браузерный", country="cn", kind="trials", access="browser",
                      collect=collect_delivered)
    stats = run_source(spec, "", None, {}, tmp_path, 10, window_days=None)
    assert stats.status == "FAIL" and "сырьё не доставлено" in stats.errors[0]
    assert "browser-delivery.md" in stats.errors[0] and "--from" in stats.errors[0]
    assert not (tmp_path / "snapshots").exists()


def test_cli_from_requires_existing_directory(tmp_path):
    with pytest.raises(SystemExit, match="каталог не найден"):
        cli.plan_jobs(cli.build_parser().parse_args(["run", "--source", "cn_chinadrugtrials", "--from", str(tmp_path / "no")]),
                      details=False)


def test_cli_from_takes_only_browser_sources_and_names_run_after_folder(tmp_path):
    folder = delivered_dir(tmp_path)
    jobs = cli.plan_jobs(cli.build_parser().parse_args(["run", "--from", str(folder)]), details=False)
    assert sorted(j.spec.id for j in jobs) == ["cn_cde", "cn_chictr", "cn_chinadrugtrials"]  # все домены с доступом browser
    assert jobs[0].query == "前列腺癌" and jobs[0].scope["from_dir"] == str(folder) and jobs[0].baseline
    assert jobs[0].sphere is None  # сфера доставки неизвестна, пока не указана --sphere
    jobs = cli.plan_jobs(cli.build_parser().parse_args(["run", "--from", str(folder), "--sphere", "oncology"]), details=False)
    assert all(j.sphere == "oncology" for j in jobs)


def test_delivered_base_mode_plans_a_folder_per_sphere(tmp_path):
    root = tmp_path / "base"
    for sphere in ("cardiology", "oncology"):
        (root / sphere).mkdir(parents=True)
    jobs = cli.plan_jobs(cli.build_parser().parse_args(
        ["run", "--source", "cn_chinadrugtrials", "--from", str(root), "--base",
         "--sphere", "cardiology", "--sphere", "oncology"]), details=False)
    # один вызов браузера доставил все сферы: на сферу — своя папка, в имени прогона — сфера
    assert sorted((j.sphere, Path(j.scope["from_dir"]).name) for j in jobs) == [("cardiology", "cardiology"), ("oncology", "oncology")]
    assert all(j.spec.id == "cn_chinadrugtrials" and j.baseline for j in jobs)
    with pytest.raises(SystemExit, match="неизвестные сферы"):
        cli.plan_jobs(cli.build_parser().parse_args(["run", "--from", str(root), "--base", "--sphere", "nope"]), details=False)
    # обычные режимы браузерный источник не планируют: без сырья там нечего разбирать
    for argv in (["run", "--base"], ["run", "--query", "x"], ["run", "--all"]):
        assert "cn_chinadrugtrials" not in [j.spec.id for j in cli.plan_jobs(cli.build_parser().parse_args(argv), False)]


DELIVER = ["run", "--source", "cn_chinadrugtrials", "--window", "0", "--no-prune"]  # фикстура от 26.11.2026 — окно выключено


def delivered_records(out):
    report = json.loads(next(out.glob("runs/*/report.json")).read_text(encoding="utf-8"))
    snapshot = out / report["jobs"][0]["snapshot"]
    return snapshot, [json.loads(line) for line in snapshot.read_text(encoding="utf-8").splitlines()]


def test_run_and_check_on_delivered_files(tmp_path, monkeypatch, capsys):
    folder = delivered_dir(tmp_path / "delivery")
    monkeypatch.setattr(cli, "SOURCES", {"cn_chinadrugtrials": cli.SOURCES["cn_chinadrugtrials"]})
    out = tmp_path / "data"
    assert cli.main(DELIVER + ["--from", str(folder), "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "OK      cn_chinadrugtrials" in printed and "1 зап. из 417" in printed
    assert cli.main(["check", "--out", str(out)]) == 0
    assert "нарушений 0" in capsys.readouterr().out
    _, records = delivered_records(out)
    assert all((out / r["raw_ref"]).exists() for r in records)  # сырьё — на складе, по одному экземпляру
    assert not folder.exists()  # разбранное сырьё доставки больше не нужно


def test_check_finds_broken_delivered_snapshot(tmp_path, monkeypatch, capsys):
    folder = delivered_dir(tmp_path / "delivery")
    monkeypatch.setattr(cli, "SOURCES", {"cn_chinadrugtrials": cli.SOURCES["cn_chinadrugtrials"]})
    out = tmp_path / "data"
    cli.main(DELIVER + ["--from", str(folder), "--out", str(out)])
    _, records = delivered_records(out)
    (out / records[0]["raw_ref"]).unlink()
    assert cli.main(["check", "--out", str(out)]) == 1
    assert "сырой ответ не найден" in capsys.readouterr().out
