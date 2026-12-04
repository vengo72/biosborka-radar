"""CDE: разбор доставленного браузером каталога зарегистрированных препаратов."""

import json

import pytest

import parsers.cli as cli
from parsers.domains.cde import build_record, collect_delivered, parse_card, parse_list

from helpers import FakeFetcher, load_fixture

LIST = load_fixture("cde_list.json")
FIRST_ID = "e232e86144ad31bc631fde80c4896357"
CARD = load_fixture(f"cde_detail_{FIRST_ID}.json")


def test_parse_list_reads_total_and_records():
    total, records = parse_list(LIST)
    assert total == 17968 and len(records) == 3
    first = records[0]
    assert first["pzwh"] == "国药准字H20266628" and first["scpzrq"] == "2026-11-18"
    assert first["ypmc"] == "注射用硫酸多黏菌素B" and first["idCode"] == FIRST_ID


def test_parse_list_rejects_error_answer():
    with pytest.raises(RuntimeError, match="ответил ошибкой"):
        parse_list(json.dumps({"code": 500, "msg": "查询参数不能为空", "data": None}))


def test_parse_card_and_record_fields():
    card = parse_card(CARD)
    record = build_record(json.loads(LIST)["data"]["records"][0], card, "raw/0002.json")
    record.source, record.record_type = "cn_cde", "approval"  # в прогоне их ставит адаптер
    assert record.validate() == []
    assert record.record_id == "国药准字H20266628"
    assert record.title == "注射用硫酸多黏菌素B"
    assert record.org == "江苏迪赛诺制药有限公司"
    assert record.dates == {"approval": "2026-11-18"}
    assert record.url == "https://www.cde.org.cn/hymlj/detailPage/" + FIRST_ID
    assert record.extra["name_en"] == "Polymyxin B Sulfate for Injection"
    assert record.extra["ingredient"] == "硫酸多黏菌素B"
    assert record.extra["application_no"] == "CYHS2500724"
    assert record.extra["manufacturer"] == "江苏迪赛诺制药有限公司"
    assert record.extra["market_status"] is None  # в этой карточке сайт статус не указал
    assert parse_card(json.dumps({"code": 500, "msg": "x", "data": None})) is None


def delivered_dir(tmp_path, with_card=True):
    folder = tmp_path / "latest"
    folder.mkdir(parents=True)
    (folder / "list.json").write_text(LIST, encoding="utf-8")
    if with_card:
        (folder / f"detail_{FIRST_ID}.json").write_text(CARD, encoding="utf-8")
    return folder


def cde_fetcher(folder):
    fetcher = FakeFetcher()
    fetcher.source_id = "cn_cde"
    fetcher.scope = {"from_dir": str(folder)}
    return fetcher


def test_delivered_record_is_full_when_card_present(tmp_path):
    fetcher = cde_fetcher(delivered_dir(tmp_path))
    records = list(collect_delivered("latest", fetcher, 25))
    assert len(records) == 1  # карточка доставлена для одной записи из трёх
    record = records[0]
    assert record.source == "cn_cde" and record.record_type == "approval"
    assert record.extra["name_en"] and fetcher.store.path(record.raw_ref).read_text(encoding="utf-8") == CARD
    assert fetcher.seen == 17968 and any("карточки доставлены для 1" in n for n in fetcher.notes)


def test_without_cards_records_come_from_list(tmp_path):
    fetcher = cde_fetcher(delivered_dir(tmp_path, with_card=False))
    records = list(collect_delivered("latest", fetcher, 25))
    assert len(records) == 3
    assert all(not r.validate() and r.extra["name_en"] is None for r in records)


def test_missing_list_and_empty_list_are_errors(tmp_path):
    (tmp_path / "empty").mkdir()
    with pytest.raises(RuntimeError, match="нет list.json"):
        list(collect_delivered("", cde_fetcher(tmp_path / "empty"), 25))
    (tmp_path / "nothing").mkdir()
    (tmp_path / "nothing" / "list.json").write_text(json.dumps({"code": 200, "data": {"records": [], "total": 0}}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="нет записей"):
        list(collect_delivered("", cde_fetcher(tmp_path / "nothing"), 25))


def test_run_and_check_on_delivered_files(tmp_path, monkeypatch, capsys):
    folder = delivered_dir(tmp_path / "delivery")
    monkeypatch.setattr(cli, "SOURCES", {"cn_cde": cli.SOURCES["cn_cde"]})
    out = tmp_path / "data"
    assert cli.main(["run", "--source", "cn_cde", "--from", str(folder), "--out", str(out),
                     "--window", "0", "--no-prune"]) == 0  # фикстура от 26.11.2026 — окно выключено
    printed = capsys.readouterr().out
    assert "OK      cn_cde" in printed and "1 зап. из 17968" in printed
    assert cli.main(["check", "--out", str(out)]) == 0
    assert "нарушений 0" in capsys.readouterr().out


def test_browser_source_fails_with_instruction_without_delivery(tmp_path, capsys):
    assert cli.main(["run", "--source", "cn_cde", "--out", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "FAIL    cn_cde" in out and "сырьё не доставлено" in out
