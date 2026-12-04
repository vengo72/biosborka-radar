"""chinadrugtrials — платформа регистрации и публикации клинических исследований Китая
(药物临床试验登记与信息公示平台, www.chinadrugtrials.org.cn). Обязательный реестр
испытаний лекарств при CDE.

Доступ (проверено 26.11.2026). Сайт закрыт антиботом RiverSecurity: прямой запрос
получает HTTP 202 с JS-проверкой. Настоящий браузер проходит её, поэтому работает
схема «браузер доставляет сырьё, скрипт разбирает»:
1) агент выполняет браузерный сценарий доставки (references/browser-delivery.md):
   открывает сайт, от имени страницы отправляет форму поиска и сохраняет файлы;
2) скрипт читает их: `radar.py run --source cn_chinadrugtrials --from <каталог>`.

Что выяснено про сайт:
- поиск — POST /clinicaltrials.searchlist.dhtml формы #searchfrm (keywords, indication,
  drugs_name, appliers, state, currentpage, sort, rule …), серверный HTML, 20 строк на
  страницу; по умолчанию отсортировано по номеру регистрации вниз — свежие сверху;
- кнопка «下载» — официальная выгрузка той же страницы в Excel (XML);
- карточка — POST /clinicaltrials.searchlistdetail.dhtml с id (хэш из ссылки списка).

В записи попадают только поля из белого списка LABELS. Личные контакты заявителя
и исследователей (имена, телефоны, почты, адреса) сайт публикует в той же карточке —
они не извлекаются и не должны попадать в фикстуры.
"""

from __future__ import annotations

import re
from pathlib import Path

from lxml import html

from ..contract import Record

SITE = "https://www.chinadrugtrials.org.cn/clinicaltrials.searchlistdetail.dhtml"
REG_NO = re.compile(r"CTR\d+")
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
COUNTER = re.compile(r"共\s*\d+\s*页[，,]\s*共\s*(\d+)\s*条记录")

# Подпись на странице → ключ. Берётся значение из соседней ячейки. Только эти поля.
LABELS = {
    "登记号": "reg_no",
    "试验状态": "status",
    "申请人名称": "sponsor",
    "首次公示信息日期": "first_posted",
    "药物名称": "drug",
    "药物类型": "drug_type",
    "适应症": "indication",
    "试验专业题目": "scientific_title",
    "试验通俗题目": "public_title",
    "试验方案编号": "protocol_no",
    "方案最新版本号": "protocol_version",
    "版本日期:": "protocol_version_date",
    "试验分期": "phase",
    "设计类型": "design",
    "随机化": "randomization",
    "盲法": "blinding",
    "试验范围": "trial_scope",
    "目标入组人数": "target_enrollment",
    "年龄": "age",
    "性别": "sex",
}


def _text(node) -> str:
    return re.sub(r"[\s\xa0]+", " ", node.text_content() or "").strip()


def parse_list(page_html: str) -> tuple[int | None, list[dict]]:
    """Число исследований по запросу (всего) и строки страницы списка."""
    doc = html.fromstring(page_html)
    m = COUNTER.search(_text(doc))
    total = int(m.group(1)) if m else None
    items: list[dict] = []
    for tr in doc.xpath("//table//tr"):
        links = tr.xpath('.//a[@id][contains(@onclick,"getDetail")]')
        if not links:
            continue
        reg_no = _text(links[0])
        cells = [_text(td) for td in tr.xpath("./td")]
        if not REG_NO.fullmatch(reg_no) or len(cells) < 6:
            continue
        items.append({
            "reg_no": reg_no, "hash": links[0].get("id"), "row": links[0].get("name"),
            "status": cells[2], "drug": cells[3], "indication": cells[4], "public_title": cells[5],
        })
    return total, items


def _countries(doc) -> list[str]:
    """Страны площадок из таблицы учреждений — только колонка стран, без исследователей."""
    for table in doc.xpath("//table"):
        header = [_text(c) for c in table.xpath(".//tr[1]/th|.//tr[1]/td")]
        if "国家或地区" not in header:
            continue
        column = header.index("国家或地区")
        found: list[str] = []
        for tr in table.xpath(".//tr")[1:]:
            cells = [_text(td) for td in tr.xpath("./td")]
            if len(cells) > column and cells[column] and cells[column] not in found:
                found.append(cells[column])
        return found
    return []


def parse_detail(page_html: str) -> dict:
    """Поля карточки по белому списку LABELS и страны площадок."""
    doc = html.fromstring(page_html)
    fields: dict = {}
    for table in doc.xpath("//table[contains(@class,'searchDetailTable')]"):
        for tr in table.xpath(".//tr"):
            cells = [c for c in (_text(x) for x in tr.xpath("./th|./td")) if c]
            for label, value in zip(cells[0::2], cells[1::2]):
                key = LABELS.get(label)
                if key and value and key not in fields:
                    fields[key] = value
    fields["countries"] = _countries(doc)
    return fields


def _clean_drug(value: str | None) -> str | None:
    """'注射用JNJ-98768111 曾用名:' → '注射用JNJ-98768111' (хвост пустого «прежнего названия»)."""
    return re.sub(r"\s*曾用名:?[\s；;]*$", "", value or "").strip() or None


def build_record(item: dict | None, detail: dict | None, raw_ref: str | None) -> Record:
    item, detail = item or {}, detail or {}
    reg_no = detail.get("reg_no") or item.get("reg_no")
    dates = {}
    for name, key in (("first_posted", "first_posted"), ("protocol_version_date", "protocol_version_date")):
        value = detail.get(key, "")
        if ISO_DATE.fullmatch(value):
            dates[name] = value
    return Record(
        record_id=reg_no,
        url=SITE,  # карточка открывается только отправкой формы; прямой ссылки на неё нет
        title=detail.get("public_title") or detail.get("scientific_title") or item.get("public_title") or reg_no,
        org=detail.get("sponsor") or None,
        indication=detail.get("indication") or item.get("indication") or None,
        dates=dates,
        raw_ref=raw_ref,
        extra={
            "status": detail.get("status") or item.get("status"),
            "drug": _clean_drug(detail.get("drug")) or _clean_drug(item.get("drug")),
            "drug_type": detail.get("drug_type"),
            "phase": detail.get("phase"),
            "design": detail.get("design"),
            "randomization": detail.get("randomization"),
            "blinding": detail.get("blinding"),
            "trial_scope": detail.get("trial_scope"),
            "protocol_no": detail.get("protocol_no"),
            "protocol_version": detail.get("protocol_version"),
            "target_enrollment": detail.get("target_enrollment"),
            "age": detail.get("age"),
            "sex": detail.get("sex"),
            "countries": detail.get("countries") or [],
            "scientific_title": detail.get("scientific_title"),
            "detail_id": item.get("hash"),
            "url_note": "карточка открывается отправкой формы поиска на сайте",
        },
    )


def collect_delivered(query: str, fetcher, limit: int):
    """Разбирает сырьё из каталога scope['from_dir']: list.html и detail_<номер>.html."""
    source_dir = Path(fetcher.scope.get("from_dir") or "")
    list_path = source_dir / "list.html"
    if not list_path.exists():
        raise RuntimeError(f"в {source_dir} нет list.html — доставьте сырьё браузерным сценарием")
    list_bytes = list_path.read_bytes()
    total, items = parse_list(list_bytes.decode("utf-8", errors="replace"))
    if not items:
        raise RuntimeError("в доставленном списке нет строк исследований — разметка могла измениться")
    list_ref = fetcher.save_raw(list_bytes, ".html")
    fetcher.seen = total if total is not None else len(items)

    with_cards, without = [], []
    for item in items:
        card_path = source_dir / f"detail_{item['reg_no']}.html"
        if card_path.exists():
            card = card_path.read_bytes()
            with_cards.append(build_record(item, parse_detail(card.decode("utf-8", errors="replace")),
                                           fetcher.save_raw(card, ".html")))
        else:
            without.append(build_record(item, None, list_ref))
    # с карточками запись полная (спонсор, даты, фаза); без карточек — только строка списка
    chosen = with_cards or without
    fetcher.note(f"в списке {len(items)} строк, всего по запросу {total if total is not None else 'неизвестно'}; "
                 f"карточки доставлены для {len(with_cards)}")
    if not with_cards:
        fetcher.note("карточки не доставлены — записи неполные: нет спонсора и дат")
    for record in chosen:
        record.source = fetcher.source_id
        record.record_type = "trial"
        yield record
