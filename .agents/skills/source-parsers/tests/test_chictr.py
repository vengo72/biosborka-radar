"""ChiCTR: разбор доставленного браузером списка и карточек (без личных контактов)."""

import json

import pytest

import parsers.cli as cli
from parsers.domains.chictr import build_record, collect_delivered, parse_detail, parse_list

from helpers import FakeFetcher, load_fixture

LIST = load_fixture("chictr_list.html")
DETAIL = load_fixture("chictr_detail.html")
FIRST = "355761"  # id карточки первой записи списка


def test_parse_list_reads_counter_and_rows():
    total, items = parse_list(LIST)
    assert total == 698 and len(items) == 3
    first = items[0]
    assert first["reg_no"] == "ChiCTR2600137587" and first["proj"] == FIRST
    assert first["registered"] == "2026-11-24" and first["study_type"] == "干预性研究"
    assert "PSMA-PET" in first["title_zh"]


def test_parse_list_on_changed_markup():
    assert parse_list("<html><body>иная разметка</body></html>") == (None, [])


def test_parse_detail_reads_whitelisted_fields():
    fields = parse_detail(DETAIL)
    assert fields["reg_no"] == "ChiCTR2600137587"
    assert fields["sponsor_en"] == "Peking University First Hospital" and fields["sponsor_zh"] == "北京大学第一医院"
    assert fields["disease_en"] == "Prostate cancer" and fields["phase_en"] == "2"
    assert fields["execute_time"].startswith("从 From 2026-12-08") and fields["study_end"] == "2032-12-08"
    assert fields["recruitment_status"] == "尚未开始 Not yet recruiting" and fields["sex"] == "男性"
    assert fields["title_en"].startswith("PSMA-PET-guided Investigation")


def test_record_is_full_with_card():
    item = parse_list(LIST)[1][0]
    record = build_record(item, parse_detail(DETAIL), "raw-store/aa/x.html")
    record.source, record.record_type = "cn_chictr", "trial"
    assert record.validate() == []
    assert record.record_id == "ChiCTR2600137587"
    assert record.url == "https://www.chictr.org.cn/showproj.html?proj=" + FIRST
    assert record.title.startswith("PSMA-PET-guided") and record.org == "Peking University First Hospital"
    assert record.indication == "Prostate cancer"
    assert record.dates["registered"] == "2026-11-24" and record.dates["refreshed"] == "2026-11-24"
    assert record.dates["study_start"] == "2026-12-08" and record.dates["recruiting_end"] == "2028-12-07"
    assert record.extra["title_zh"].startswith("基于 PSMA-PET/CT") and record.extra["phase"] == "2"


def test_private_contacts_never_leave_the_card():
    page = """<html><body><table>
    <tr><th>注册号：</th><td>ChiCTR1</td></tr>
    <tr><th>申请注册联系人：</th><td>Иванов Иван</td><th>研究负责人：</th><td>Петров Пётр</td></tr>
    <tr><th>申请注册联系人电话：</th><td>+7-999-000-00-00</td><th>研究负责人电子邮件：</th><td>person@example.org</td></tr>
    <tr><th>注册题目：</th><td>Синтетическое исследование</td><th>Public title：</th><td>Synthetic trial</td></tr>
    <tr><th>研究实施负责（组长）单位：</th><td>Синтетическая клиника</td><th>Primary sponsor：</th><td>Synthetic Clinic</td></tr>
    <tr><th>注册时间：</th><td>2026-11-24 00:00:00</td></tr>
    <tr><th>伦理委员会联系人：</th><td>Сидорова Анна</td><th>伦理委员会联系人电话：</th><td>+7-495-000-00-00</td></tr>
    </table></body></html>"""
    record = build_record({"reg_no": "ChiCTR1", "proj": "9"}, parse_detail(page), None)
    dumped = str(record.extra) + record.title + str(record.org) + str(record.dates)
    for private in ("Иванов", "Петров", "Сидорова", "+7-999", "+7-495", "person@example.org"):
        assert private not in dumped, private
    assert record.title == "Synthetic trial" and record.org == "Synthetic Clinic"
    assert record.dates == {"registered": "2026-11-24"}


def delivered_dir(base):
    base.mkdir(parents=True, exist_ok=True)
    folder = base / "前列腺癌"
    folder.mkdir()
    (folder / "list.html").write_text(LIST, encoding="utf-8", newline="")
    (folder / f"detail_{FIRST}.html").write_text(DETAIL, encoding="utf-8", newline="")
    return folder


def chictr_fetcher(folder, with_card=True):
    fetcher = FakeFetcher()
    fetcher.source_id, fetcher.scope = "cn_chictr", {"from_dir": str(folder)}
    if not with_card:
        (folder / f"detail_{FIRST}.html").unlink()
    return fetcher


def test_delivered_record_is_full_when_card_present(tmp_path):
    fetcher = chictr_fetcher(delivered_dir(tmp_path))
    records = list(collect_delivered("前列腺癌", fetcher, 25))
    assert len(records) == 1  # карточка доставлена для одного исследования из трёх
    record = records[0]
    assert record.source == "cn_chictr" and record.record_type == "trial" and record.validate() == []
    assert record.org == "Peking University First Hospital" and record.dates["registered"] == "2026-11-24"
    assert fetcher.store.path(record.raw_ref).read_bytes() == DETAIL.encode("utf-8")
    assert fetcher.seen == 698 and any("карточки доставлены для 1" in n for n in fetcher.notes)


def test_without_cards_records_come_from_list(tmp_path):
    fetcher = chictr_fetcher(delivered_dir(tmp_path), with_card=False)
    records = list(collect_delivered("前列腺癌", fetcher, 25))
    assert [r.record_id for r in records] == ["ChiCTR2600137587", "ChiCTR2600137546", "ChiCTR2600137351"]
    assert all(not r.validate() and r.org is None and r.dates == {"registered": "2026-11-24"} for r in records[:2])


def test_missing_list_and_empty_list_are_errors(tmp_path):
    (tmp_path / "empty").mkdir()
    with pytest.raises(RuntimeError, match="нет list.html"):
        list(collect_delivered("", chictr_fetcher(tmp_path / "empty"), 25))
    (tmp_path / "nothing").mkdir()
    (tmp_path / "nothing" / "list.html").write_text("<html><body>ничего</body></html>", encoding="utf-8")
    with pytest.raises(RuntimeError, match="нет строк"):
        list(collect_delivered("", chictr_fetcher(tmp_path / "nothing"), 25))


def test_run_and_check_on_delivered_files(tmp_path, monkeypatch, capsys):
    folder = delivered_dir(tmp_path / "delivery")
    monkeypatch.setattr(cli, "SOURCES", {"cn_chictr": cli.SOURCES["cn_chictr"]})
    out = tmp_path / "data"
    assert cli.main(["run", "--source", "cn_chictr", "--from", str(folder), "--out", str(out),
                     "--window", "0", "--no-prune"]) == 0  # фикстура от 26.11.2026 — окно выключено
    printed = capsys.readouterr().out
    assert "OK      cn_chictr" in printed and "1 зап. из 698" in printed
    assert cli.main(["check", "--out", str(out)]) == 0
    assert "нарушений 0" in capsys.readouterr().out
    assert not folder.exists()  # разобранное сырьё доставки удалено


def test_without_delivery_fails_with_instruction(tmp_path, capsys):
    assert cli.main(["run", "--source", "cn_chictr", "--out", str(tmp_path), "--no-prune"]) == 1
    out = capsys.readouterr().out
    assert "FAIL    cn_chictr" in out and "сырьё не доставлено" in out
