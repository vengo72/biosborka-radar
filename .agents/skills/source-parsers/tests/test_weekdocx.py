"""Word-отчёты недели: история отчётов, списки исследований, новое с прошлого отчёта."""

from docx import Document

import parsers.cli as cli
from parsers.runner import (add_to_week, new_run_id, reports_root, week_key, write_week_docx)
from parsers.weekdocx import date_ru, describe, run_id_ru

from helpers import this_week_ago  # даты записей — текущей недели: накопитель не берёт прошлую

TITLES = {"a": "Источник А", "b": "Источник Б"}
NAMES = {"oncology": "Онкология", "cardiology": "Кардиология"}


def trial(rid, run_id, sphere="oncology", **extra):
    return {"source": "a", "record_id": rid, "title": f"Исследование {rid}", "url": f"https://x/{rid}",
            "record_type": "trial", "org": "Спонсор", "indication": "Рак предстательной железы",
            "dates": {"registered": this_week_ago(1)}, "raw_ref": None, "sphere": sphere, "run_id": run_id,
            "extra": {"phase": "2", "recruitment_status": "идёт набор", **extra}}


def report(out_root, week, run_id):
    return write_week_docx(out_root, week, run_id, TITLES, NAMES)


def texts(path) -> list[str]:
    doc = Document(str(path))
    return [p.text for p in doc.paragraphs] + [c.text for t in doc.tables for r in t.rows for c in r.cells]


def test_describe_by_record_type():
    assert describe({"record_type": "trial", "extra": {"phase": "2", "recruitment_status": "招募中"}}) == "фаза 2 · набор: 招募中"
    assert describe({"record_type": "trial", "extra": {"phase": "N/A"}}) == "—"
    assert describe({"record_type": "trial", "extra": {"phase": "Not applicable", "recruitment_status": "Recruiting"}}) == "набор: Recruiting"
    assert describe({"record_type": "purchase", "extra": {"law": "44-ФЗ", "price_rub": "9831968.00"}}) == "44-ФЗ · 9 831 968 ₽"
    assert describe({"record_type": "approval", "extra": {"market_status": "новое, не продаётся"}}) == "новое, не продаётся"
    assert describe({"record_type": "patent", "extra": {"status": "действует"}}) == "действует"


def test_date_in_tables_is_event_not_planned_end():
    from parsers.weekdocx import _sort_key, clip

    rec = {"record_id": "X", "dates": {"registered": "2026-11-20", "study_end": "2029-12-31"}}
    assert _sort_key(rec)[0] == "2026-11-20"
    assert clip("a &#39;quote&#39;   and   spaces", "title") == "a 'quote' and spaces"
    assert len(clip("x" * 1000, "indication")) == 241 and clip("x" * 1000, "indication").endswith("…")


def test_ru_formatting():
    assert date_ru("2026-11-27") == "27.11.2026" and date_ru(None) == "—"
    assert run_id_ru("20261127T164044Z") == "27.11.2026 16:40 по UTC"


def test_reports_folder_sits_beside_data(tmp_path):
    assert reports_root(tmp_path / "data") == (tmp_path / "reports").resolve()
    assert reports_root(tmp_path / "store") == (tmp_path / "store" / "reports").resolve()


def test_each_report_is_a_new_file_and_earlier_one_stays(tmp_path):
    out, week = tmp_path / "data", week_key()
    assert add_to_week(out, [trial("T1", "20260101T000000Z")], "oncology", "20260101T000000Z") == 1
    first = report(out, week, "20261127T100000Z")
    original = first.read_bytes()
    add_to_week(out, [trial("T2", "20261127T110000Z")], "cardiology", "20261127T110000Z")

    second = report(out, week, "20261127T110000Z")

    folder = tmp_path / "reports" / week
    assert sorted(p.name for p in folder.iterdir()) == [
        "20261127T100000Z-исследования-недели.docx", "20261127T110000Z-исследования-недели.docx"]
    assert first.read_bytes() == original  # история не переписывается
    first_text, second_text = texts(first), texts(second)
    assert any("Это первый отчёт недели" in t for t in first_text) and not any("Исследование T2" in t for t in first_text)
    assert any("Всего записей: 2." in t for t in second_text) and any("Исследование T2" in t for t in second_text)


def test_second_report_lists_what_is_new_since_previous(tmp_path):
    out, week = tmp_path / "data", week_key()
    add_to_week(out, [trial("T1", "20260101T000000Z"), trial("T2", "20260101T000000Z", "cardiology")], "oncology", "r0")
    report(out, week, "20261127T100000Z")
    add_to_week(out, [trial("T3", "20261127T110000Z")], "oncology", "20261127T110000Z")
    path = report(out, week, "20261127T110000Z")
    text = texts(path)
    assert any("Новое с прошлого отчёта (1)" in t for t in text)
    assert any("Предыдущий отчёт: 27.11.2026 10:00 по UTC" in t for t in text)
    new_table = next(t for t in Document(str(path)).tables if t.rows[1].cells[1].text == "Исследование T3")
    assert [c.text for c in new_table.rows[1].cells][:2] == [date_ru(this_week_ago(1)), "Исследование T3"]
    assert "Новых и обновлённых с прошлого отчёта: 1." in " ".join(text)


def table_rows(path) -> list[list[list[str]]]:
    return [[[c.text for c in r.cells] for r in t.rows] for t in Document(str(path)).tables]


def test_report_content_lists_studies_by_source_with_links(tmp_path):
    out, week = tmp_path / "data", week_key()
    add_to_week(out, [trial("T1", "20260101T000000Z")], "oncology", "r")
    add_to_week(out, [trial("T2", "20260101T000000Z")], "cardiology", "r")  # сфера задаётся вызовом
    add_to_week(out, [{"source": "b", "record_id": "P1", "title": "Поставка абиратерона", "url": "https://z/1",
                       "record_type": "purchase", "org": "Больница", "indication": None,
                       "dates": {"placed": this_week_ago(2)}, "raw_ref": None, "sphere": None, "run_id": "r",
                       "extra": {"law": "223-ФЗ", "price_rub": "1000000"}}], None, "r")
    path = report(out, week, "20261127T100000Z")

    doc = Document(str(path))
    headings = [p.text for p in doc.paragraphs if p.style.name.startswith("Heading")]
    assert headings[0] == f"Радар: исследования недели {week}"
    assert "Источник А (2)" in headings and "Источник Б (1)" in headings
    assert any(p.text.startswith("Неделя с ") and "Отчёт сформирован 27.11.2026 10:00 по UTC" in p.text
               for p in doc.paragraphs)

    rows = table_rows(path)
    # сводки
    assert [["Источник", "Записей"], ["Источник А", "2"], ["Источник Б", "1"]] in rows
    assert [["Сфера", "Записей"], ["Кардиология", "1"], ["Онкология", "1"]] in rows  # по одной в каждой сфере
    # список источника А: дата события, название, организация, показание, стадия, сфера, номер записи
    source_a = next(t for t in rows if t[0][0] == "Дата" and any(r[1] == "Исследование T1" for r in t))
    t1 = next(r for r in source_a if r[1] == "Исследование T1")
    assert t1 == [date_ru(this_week_ago(1)), "Исследование T1", "Спонсор", "Рак предстательной железы",
                  "фаза 2 · набор: идёт набор", "Онкология", "T1"]
    purchase = next(r for t in rows for r in t if r[1] == "Поставка абиратерона")
    assert purchase[4] == "223-ФЗ · 1 000 000 ₽" and purchase[5] == "—"
    # колонка «Запись» — гиперссылка на запись в реестре
    targets = {rel.target_ref for rel in doc.part.rels.values()}
    assert {"https://x/T1", "https://x/T2", "https://z/1"} <= targets
    assert "w:hyperlink" in doc.element.xml


def test_empty_week_report(tmp_path):
    path = report(tmp_path / "data", "2000-W01", "20261127T100000Z")
    assert any("За эту неделю записей нет" in t for t in texts(path))


def test_run_adds_word_report_to_history(tmp_path, monkeypatch, capsys):
    from parsers.runner import SourceSpec
    from helpers import make_record

    def collect(query, fetcher, limit):
        fetcher.seen = 1
        yield make_record(record_id="R1", dates={"registration": this_week_ago(1)})

    monkeypatch.setattr(cli, "SOURCES", {"t": SourceSpec(id="t", title="Т", country="jp", kind="trials",
                                                          access="api", collect=collect)})
    out = tmp_path / "data"
    for _ in range(2):
        assert cli.main(["run", "--source", "t", "--out", str(out), "--no-prune"]) == 0
    files = sorted(p.name for p in (tmp_path / "reports" / week_key()).glob("*.docx"))
    assert len(files) == 2 and all(name.endswith("-исследования-недели.docx") for name in files)
    assert any("Word (история отчётов)" in line for line in capsys.readouterr().out.splitlines())


def test_weekly_command_adds_word_report(tmp_path, capsys):
    add_to_week(tmp_path / "data", [trial("T1", "20260101T000000Z")], "oncology", "r")
    assert cli.main(["weekly", "--out", str(tmp_path / "data")]) == 0
    out = capsys.readouterr().out
    assert "1 записей" in out and ".docx" in out
    assert len(list((tmp_path / "reports" / week_key()).glob("*.docx"))) == 1


def test_run_ids_are_recognised():
    from parsers.runner import is_run_id
    assert is_run_id(new_run_id()) and not is_run_id("import-2026-11-26") and not is_run_id(None)
