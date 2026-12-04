"""Word-отчёт недели со списками исследований — история отчётов радара.

Каждый прогон оставляет в папке отчётов свой файл
`<год>-W<номер>/<время прогона>-исследования-недели.docx`; прежние файлы не
перезаписываются — так сохраняется история: видно, каким был список исследований
на любой момент. В конце недели последний файл — итоговый отчёт.

Отчёт: сводка по источникам и сферам, новое с прошлого отчёта, затем по каждому
источнику список исследований таблицей (дата, название, организация, показание,
стадия и статус, сферы, ссылка на запись в реестре).
"""

from __future__ import annotations

import html
import re
from datetime import date, datetime

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.constants import RELATIONSHIP_TYPE as REL
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

from .runner import event_days, record_spheres

FILE_SUFFIX = "-исследования-недели.docx"
MONTHS_RU = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
             "сентября", "октября", "ноября", "декабря")
HEADERS = ("Дата", "Исследование", "Организация", "Показание, препарат", "Стадия, статус", "Сферы", "Запись")
WIDTHS_CM = (2.0, 8.6, 4.6, 4.6, 3.4, 2.4, 2.4)  # под альбомную A4
NO_PHASE = ("", None, "N/A", "NA", "Not applicable", "Not selected", "—")  # «фазы нет» не пишем
TEXT_LIMITS = {"title": 300, "indication": 240, "org": 120}  # иначе одна запись занимает страницу


def date_ru(iso: str | None) -> str:
    if not iso:
        return "—"
    try:
        d = date.fromisoformat(iso[:10])
    except ValueError:
        return iso
    return f"{d.day:02d}.{d.month:02d}.{d.year}"


def run_id_ru(run_id: str) -> str:
    """20261127T164044Z → 27.11.2026 16:40 по UTC."""
    try:
        moment = datetime.strptime(run_id, "%Y%m%dT%H%M%SZ")
    except ValueError:
        return run_id
    return f"{moment.day:02d}.{moment.month:02d}.{moment.year} {moment.hour:02d}:{moment.minute:02d} по UTC"


def describe(rec: dict) -> str:
    """Стадия и статус записи — из специфичных полей источника."""
    extra = rec.get("extra") or {}
    kind = rec.get("record_type")
    if kind == "trial":
        bits = []
        event = {"first_publication": "первая публикация", "study_update": "обновление записи"}.get(
            extra.get("event")
        )
        if event:
            bits.append(event)
        phase = extra.get("phase")
        if phase not in NO_PHASE:
            bits.append(f"фаза {phase}")
        for key, label in (("recruitment_status", "набор"), ("study_type", "тип"), ("trial_scope", "охват")):
            if extra.get(key):
                bits.append(f"{label}: {extra[key]}")
        return " · ".join(bits) or "—"
    if kind == "purchase":
        rubles = ""
        try:
            rubles = f"{float(extra.get('price_rub') or 0):,.0f} ₽".replace(",", " ")
        except (TypeError, ValueError):
            rubles = str(extra.get("price_rub") or "")
        return " · ".join(x for x in (extra.get("law"), rubles) if x) or "—"
    if kind == "approval":
        return " · ".join(x for x in (extra.get("market_status"), extra.get("event"), extra.get("status")) if x) or "—"
    return extra.get("status") or "—"


def clip(text: object, limit_key: str) -> str:
    """Чистый текст разумной длины: раскрывает HTML-сущности источника и обрезает с многоточием."""
    value = re.sub(r"\s+", " ", html.unescape(str(text or ""))).strip()
    limit = TEXT_LIMITS[limit_key]
    return value if len(value) <= limit else value[:limit].rstrip() + "…"


def _set_font(run, size: float | None = None, bold: bool | None = None) -> None:
    """Кириллица — Calibri; китайские и японские названия — MS Gothic, чтобы не рассыпались."""
    run.font.name = "Calibri"
    run._element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), "MS Gothic")
    if size is not None:
        run.font.size = Pt(size)
    if bold is not None:
        run.font.bold = bold


def _hyperlink(paragraph, url: str, text: str) -> None:
    part = paragraph.part
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), part.relate_to(url, REL.HYPERLINK, is_external=True))
    run = OxmlElement("w:r")
    props = OxmlElement("w:rPr")
    color = OxmlElement("w:color")
    color.set(qn("w:val"), "0563C1")
    underline = OxmlElement("w:u")
    underline.set(qn("w:val"), "single")
    props.append(color)
    props.append(underline)
    run.append(props)
    node = OxmlElement("w:t")
    node.text = text
    run.append(node)
    link.append(run)
    paragraph._p.append(link)


def _table(doc: Document, headers: tuple, rows: list[list[str]], widths: tuple, links: dict | None = None) -> None:
    table = doc.add_table(rows=1, cols=len(headers))
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    for index, header in enumerate(headers):
        cell = table.rows[0].cells[index]
        cell.text = ""
        run = cell.paragraphs[0].add_run(header)
        _set_font(run, 9, True)
        cell.width = Cm(widths[index])
    for number, row in enumerate(rows):
        cells = table.add_row().cells
        for index, value in enumerate(row):
            cell = cells[index]
            cell.text = ""
            paragraph = cell.paragraphs[0]
            if links and (number, index) in links:
                _hyperlink(paragraph, links[(number, index)], value)
            else:
                _set_font(paragraph.add_run(value), 9)
            cell.width = Cm(widths[index])


def write_week_docx(path, bundle, run_id: str, titles: dict[str, str], sphere_names: dict[str, str]) -> None:
    """Собирает Word-отчёт из подготовленного набора записей недели (WeekBundle)."""
    doc = Document()
    section = doc.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = section.page_height, section.page_width
    for side in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
        setattr(section, side, Cm(1.5))
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(10)
    style.element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), "MS Gothic")

    title = doc.add_heading(f"Радар: исследования недели {bundle.week}", level=1)
    title.alignment = WD_ALIGN_PARAGRAPH.LEFT
    period = f"с {date_ru(bundle.monday.isoformat())} по {date_ru(bundle.sunday.isoformat())}"
    doc.add_paragraph(f"Неделя {period}. Отчёт сформирован {run_id_ru(run_id)}.")
    summary = doc.add_paragraph()
    _set_font(summary.add_run(f"Всего записей: {len(bundle.records)}."), bold=True)
    if bundle.records:
        fresh = sorted(bundle.new_ids)
        tail = (f" Новых и обновлённых с прошлого отчёта: {len(fresh)}."
                if bundle.previous else " Это первый отчёт недели.")
        summary.add_run(tail)
    else:
        summary.add_run(" За эту неделю записей нет.")

    molecules = bundle.molecule_summary.get("molecules", [])
    review = bundle.molecule_summary.get("review", [])
    if molecules or review:
        doc.add_heading(f"Сводка по молекулам ({len(molecules)})", level=2)
        if molecules:
            rows = []
            for group in molecules:
                sources = sorted({item["source"] for item in group["records"]})
                evidence = ", ".join(f"{item['source']} / {item['record_id']}" for item in group["records"])
                rows.append([group["name"], ", ".join(titles.get(s, s) for s in sources), evidence])
            _table(doc, ("Молекула", "Источники", "Записи"), rows, (5.0, 7.0, 12.0))
        if review:
            doc.add_heading(f"Записи на проверку ({len(review)})", level=3)
            rows = [[item["source"], item["record_id"], ", ".join(item["names"]), item["reason"]]
                    for item in review]
            links = {(i, 1): item["url"] for i, item in enumerate(review) if item["url"]}
            _table(doc, ("Источник", "Запись", "Название", "Причина"), rows, (5.0, 4.0, 7.0, 8.0), links)
    if bundle.records:
        doc.add_heading("По источникам", level=2)
        _table(doc, ("Источник", "Записей"),
               [[titles.get(s, s), str(len(items))] for s, items in sorted(bundle.by_source.items())],
               (12.0, 3.0))
        if bundle.by_sphere:
            doc.add_heading("По сферам", level=2)
            doc.add_paragraph("Запись может входить в несколько сфер.")
            _table(doc, ("Сфера", "Записей"),
                   [[sphere_names.get(s, s), str(n)] for s, n in sorted(bundle.by_sphere.items())],
                   (12.0, 3.0))
        fresh = [r for r in bundle.records if (r["source"], r["record_id"]) in bundle.new_ids]
        if fresh and bundle.previous:
            doc.add_page_break()
            doc.add_heading(f"Новое с прошлого отчёта ({len(fresh)})", level=2)
            doc.add_paragraph(f"Предыдущий отчёт: {run_id_ru(bundle.previous)}.")
            _records_table(doc, sorted(fresh, key=_sort_key, reverse=True), sphere_names)
        for source, items in sorted(bundle.by_source.items()):
            doc.add_page_break()
            doc.add_heading(f"{titles.get(source, source)} ({len(items)})", level=2)
            _records_table(doc, sorted(items, key=_sort_key, reverse=True), sphere_names)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path))


def _sort_key(rec: dict) -> tuple:
    """Дата события записи (регистрация, публикация, одобрение) — плановые сроки не считаются."""
    days = event_days(rec.get("dates"))
    return (max(days) if days else "", rec["record_id"])


def _records_table(doc: Document, records: list[dict], sphere_names: dict[str, str]) -> None:
    rows, links = [], {}
    for number, rec in enumerate(records):
        spheres = ", ".join(sphere_names.get(s, s) for s in record_spheres(rec)) or "—"
        rows.append([date_ru(_sort_key(rec)[0] or None), clip(rec.get("title") or rec.get("record_id"), "title"),
                     clip(rec.get("org"), "org") or "—", clip(rec.get("indication"), "indication") or "—",
                     describe(rec), spheres, str(rec.get("record_id"))])
        if rec.get("url"):
            links[(number, len(rows[0]) - 1)] = rec["url"]
    _table(doc, HEADERS, rows, WIDTHS_CM, links)
