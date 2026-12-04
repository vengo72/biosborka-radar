"""ChiCTR — китайский реестр клинических исследований (www.chictr.org.cn), первичный
реестр сети ВОЗ. До этого домен читался через зеркало WHO ICTRP, которое неполное
и смещено в 2020–2023 годы; прямой сайт отдаёт текущий реестр.

Доступ (проверено 26.11.2026). Прямые запросы сайт закрывает WAF, настоящий браузер
проходит. Схема «браузер доставляет сырьё, скрипт разбирает»: сценарий
browser/chictr.deliver.js сохраняет страницы, этот адаптер их читает.

Что выяснено про сайт:
- поиск — GET searchproj.html?title=<слово>&…&btngo=btn, серверный HTML, 10 строк на
  страницу, сверху самые свежие по дате регистрации; в реестре 135 251 исследование,
  по слову 前列腺癌 — 698;
- карточка — GET showproj.html?proj=<id>, таблицы «подпись → значение» на китайском и
  английском: названия, спонсор, финансирование, заболевание, фаза, дизайн, сроки,
  статус набора.

В карточке публикуются личные контакты заявителя, руководителя исследования и
этического комитета. В запись попадают только поля белого списка LABELS.
"""

from __future__ import annotations

import re
from pathlib import Path

from lxml import html

from ..contract import Record

SITE = "https://www.chictr.org.cn/"
REG_NO = re.compile(r"ChiCTR\d+")
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
COUNTER = re.compile(r"共检索到\s*(\d+)\s*个")

# Подпись на странице (подстрока) → ключ. Берётся значение из соседней ячейки.
LABELS = {
    "注册号：": "reg_no",
    "最近更新日期": "refreshed",
    "注册时间：": "registered",
    "注册号状态": "reg_status",
    "注册题目：": "title_zh",
    "Public title": "title_en",
    "研究课题的正式科学名称": "scientific_zh",
    "Scientific title": "scientific_en",
    "研究实施负责（组长）单位：": "sponsor_zh",
    "Primary sponsor": "sponsor_en",
    "经费或物资来源": "funding_zh",
    "Source(s) of funding": "funding_en",
    "研究疾病：": "disease_zh",
    "Target disease": "disease_en",
    "研究类型：": "study_type_zh",
    "Study type": "study_type_en",
    "研究所处阶段": "phase_zh",
    "Study phase": "phase_en",
    "研究设计：": "design_zh",
    "Study design": "design_en",
    "研究目的：": "objective_zh",
    "Objectives of Study": "objective_en",
    "研究实施时间": "execute_time",
    "征募观察对象时间": "recruiting_time",
    "征募研究对象情况": "recruitment_status",
    "性别：": "sex",
    "盲法：": "blinding_zh",
    "Blinding：": "blinding_en",
    "最小 Min age": "min_age",
}


def _text(node) -> str:
    return re.sub(r"[\s\xa0]+", " ", node.text_content() or "").strip()


def _day(value: str | None) -> str | None:
    m = ISO_DATE.search(value or "")
    return m.group(0) if m else None


def _span(value: str | None) -> tuple[str | None, str | None]:
    """«从 From 2026-12-08 00:00:00至 To 2032-12-08 00:00:00» → начало и конец."""
    days = ISO_DATE.findall(value or "")
    return (days[0], days[-1]) if len(days) >= 2 else (None, None)


def parse_list(page_html: str) -> tuple[int | None, list[dict]]:
    """Всего исследований по запросу и строки страницы списка."""
    doc = html.fromstring(page_html)
    m = COUNTER.search(_text(doc).replace(" ", ""))
    total = int(m.group(1)) if m else None
    items: list[dict] = []
    for tr in doc.xpath("//table//tr"):
        links = tr.xpath('.//a[contains(@href,"showproj.html?proj=")]')
        if not links:
            continue
        cells = [_text(td) for td in tr.xpath("./td")]
        reg_no = cells[1] if len(cells) > 1 else _text(links[0])
        if not REG_NO.fullmatch(reg_no):
            continue
        proj = (re.search(r"proj=(\d+)", links[0].get("href") or "") or [None, None])[1]
        registered = cells[4] if len(cells) > 4 else ""
        registered = registered.replace("/", "-") if re.fullmatch(r"\d{4}/\d{2}/\d{2}", registered) else ""
        items.append({"reg_no": reg_no, "proj": proj, "title_zh": _text(links[0]),
                      "study_type": cells[3] if len(cells) > 3 else "", "registered": registered})
    return total, items


def parse_detail(page_html: str) -> dict:
    """Поля карточки по белому списку LABELS."""
    doc = html.fromstring(page_html)
    fields: dict = {}
    for tr in doc.xpath("//table//tr"):
        cells = [c for c in (_text(x) for x in tr.xpath("./th|./td")) if c]
        for label, value in zip(cells[0::2], cells[1::2]):
            for marker, key in LABELS.items():
                if marker in label and key not in fields:
                    fields[key] = value
                    break
    fields["study_start"], fields["study_end"] = _span(fields.get("execute_time"))
    fields["recruiting_start"], fields["recruiting_end"] = _span(fields.get("recruiting_time"))
    return fields


def build_record(item: dict, detail: dict | None, raw_ref: str | None) -> Record:
    detail = detail or {}
    reg_no = detail.get("reg_no") or item["reg_no"]
    dates = {}
    for name, value in (
        ("registered", detail.get("registered") or item.get("registered")),
        ("refreshed", detail.get("refreshed")),
        ("study_start", detail.get("study_start")),
        ("study_end", detail.get("study_end")),
        ("recruiting_start", detail.get("recruiting_start")),
        ("recruiting_end", detail.get("recruiting_end")),
    ):
        day = _day(value)
        if day:
            dates[name] = day
    return Record(
        record_id=reg_no,
        url=f"{SITE}showproj.html?proj={item.get('proj')}",
        title=detail.get("title_en") or detail.get("scientific_en") or detail.get("title_zh") or item.get("title_zh") or reg_no,
        org=detail.get("sponsor_en") or detail.get("sponsor_zh") or None,
        indication=detail.get("disease_en") or detail.get("disease_zh") or None,
        dates=dates,
        raw_ref=raw_ref,
        extra={
            "title_zh": detail.get("title_zh") or item.get("title_zh"),
            "scientific_title": detail.get("scientific_en") or detail.get("scientific_zh"),
            "sponsor_zh": detail.get("sponsor_zh"),
            "disease_zh": detail.get("disease_zh"),
            "funding": detail.get("funding_en") or detail.get("funding_zh"),
            "study_type": detail.get("study_type_en") or detail.get("study_type_zh") or item.get("study_type"),
            "phase": detail.get("phase_en") or detail.get("phase_zh"),
            "design": detail.get("design_en") or detail.get("design_zh"),
            "objective": detail.get("objective_en") or detail.get("objective_zh"),
            "recruitment_status": detail.get("recruitment_status"),
            "sex": detail.get("sex"),
            "min_age": detail.get("min_age"),
            "reg_status": detail.get("reg_status"),
        },
    )


def collect_delivered(query: str, fetcher, limit: int):
    """Разбирает сырьё из каталога scope['from_dir']: list.html и detail_<proj>.html."""
    source_dir = Path(fetcher.scope.get("from_dir") or "")
    list_path = source_dir / "list.html"
    if not list_path.exists():
        raise RuntimeError(f"в {source_dir} нет list.html — доставьте сырьё сценарием browser/chictr.deliver.js")
    list_bytes = list_path.read_bytes()
    total, items = parse_list(list_bytes.decode("utf-8", errors="replace"))
    if not items:
        raise RuntimeError("в доставленном списке ChiCTR нет строк — по запросу ничего не найдено или изменилась разметка")
    list_ref = fetcher.save_raw(list_bytes, ".html")
    fetcher.seen = total if total is not None else len(items)

    with_cards, without = [], []
    for item in items:
        card_path = source_dir / f"detail_{item.get('proj')}.html"
        if item.get("proj") and card_path.exists():
            card = card_path.read_bytes()
            with_cards.append(build_record(item, parse_detail(card.decode("utf-8", errors="replace")),
                                           fetcher.save_raw(card, ".html")))
        else:
            without.append(build_record(item, None, list_ref))
    chosen = with_cards or without  # с карточкой запись полная: спонсор, фаза, сроки, английское название
    fetcher.note(f"на странице {len(items)} строк, всего по запросу {total if total is not None else 'неизвестно'}; "
                 f"карточки доставлены для {len(with_cards)}")
    for record in chosen:
        record.source = fetcher.source_id
        record.record_type = "trial"
        yield record
