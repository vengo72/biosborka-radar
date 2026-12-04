"""ГРЛС — Государственный реестр лекарственных средств (grls.rosminzdrav.ru).

Доступ (проверено 01.12.2026): прямой HTTP, без антибота и капчи — браузер не нужен.
ASP.NET WebForms, поиск держится в сессии:
  1) GET  GRLS.aspx — форма и её скрытые поля (__VIEWSTATE, __EVENTVALIDATION);
  2) POST GRLS.aspx с полями формы → 302 на GET с параметрами поиска (среди них token) →
     таблица результатов table#ctl00_plate_gr, отсортированная по дате регистрации по убыванию.
     Число строк на странице задаёт поле «Строк на странице»; общего счётчика сайт не даёт;
  3) карточка GET Grls_View_v2.aspx?routingGuid=<guid из строки таблицы> — держатель РУ,
     стадии производства (производитель), АТХ, фармако-терапевтическая группа, скрытые поля
     RegNr и hfIdReg;
  4) POST GRLS_View_V2.aspx/AddInstrImg {"regNumber","idReg"} → JSON {"d": "<json>"} со ссылками
     на PDF инструкций (Sources[].Instructions[].Images[].Url);
  5) GET PDF инструкции → раздел «Показания к применению» (pdfplumber). Скан без текстового
     слоя не разбирается — показания остаются пустыми, в заметке прогона это видно.

Запрос ищется по МНН; если по МНН ничего нет — по торговому наименованию; запрос вида «ЛП-…» —
по номеру РУ. «Ничего не найдено» — страница поиска без таблицы, но с параметрами запроса
в адресе после редиректа. Ответ без редиректа, таблица с другой шапкой или карточка без
регистрационного номера — ошибка: сайт изменился.

Личных данных в реестре нет: белая колонка полей — организации (держатель РУ, производители)
и сведения о препарате.
"""

from __future__ import annotations

import io
import json
import re

from lxml import html

from ..contract import Record

SITE = "https://grls.rosminzdrav.ru"
SEARCH_URL = SITE + "/GRLS.aspx"
CARD_URL = SITE + "/Grls_View_v2.aspx?routingGuid="
INSTRUCTIONS_URL = SITE + "/GRLS_View_V2.aspx/AddInstrImg"
DEFAULT_QUERY = "абиратерон"
MAX_PAGE_SIZE = 100
INDICATION_LIMIT = 800

# Коды колонки «Состояние». Легенды на сайте не нашли (01.12.2026): у всех найденных РУ стоит
# «Д» — предположение, что это «действующее». Прочие коды остаются как есть.
STATUS_LABELS = {"Д": "действующее"}

RU_DATE = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})")
REG_NUMBER_QUERY = re.compile(r"^ЛП[-№\s]", re.I)
RESULT_HEADERS = ("Торговое наименование", "Регистрационный номер", "Дата государственной регистрации")
NUMBERING = r"(?:\d+(?:\.\d+)*[.)]?\s*)?"  # «4.2. », «2) », «1.» — нумерация раздела инструкции
HEADING = re.compile(r"^\s*" + NUMBERING + r"Показания(?:\s+к\s+применению)?(?:\s+лекарственного\s+препарата)?\s*$", re.I)
HEADING_INLINE = re.compile(r"Показания(?:\s+к\s+применению)?(?:\s+лекарственного\s+препарата)?[ \t]+(?=\S)", re.I)
SECTION_END = re.compile(r"^\s*" + NUMBERING + r"Противопоказания", re.I | re.M)


def _text(node) -> str:
    return re.sub(r"\s+", " ", node.text_content() or "").strip() if node is not None else ""


def _value(node) -> str | None:
    """Значение элемента карточки: у input/textarea — value либо текст, у остальных — текст."""
    if node is None:
        return None
    raw = node.get("value") if node.tag == "input" else node.text if node.tag == "textarea" else node.text_content()
    return re.sub(r"\s+", " ", raw or "").strip() or None


def _iso(value: str | None) -> str | None:
    m = RU_DATE.search(value or "")
    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else None


def _hidden_fields(form_html: str) -> dict:
    fields = {}
    for tag in html.fromstring(form_html).xpath('//input[@type="hidden"]'):
        if tag.get("name"):
            fields[tag.get("name")] = tag.get("value") or ""
    return fields


# --- таблица результатов ---

def parse_results(page_html: str) -> list[dict] | None:
    """Строки таблицы результатов; None — таблицы на странице нет (ничего не найдено)."""
    doc = html.fromstring(page_html)
    tables = doc.xpath('//*[@id="ctl00_plate_gr"]')
    if not tables:
        return None
    header = [_text(cell) for cell in tables[0].xpath(".//tr[1]//th | .//tr[1]//td")]
    missing = [name for name in RESULT_HEADERS if not any(name in cell for cell in header)]
    if missing:
        raise RuntimeError(f"шапка таблицы ГРЛС изменилась — нет колонок: {', '.join(missing)}")
    rows = []
    for tr in tables[0].xpath(".//tr[contains(@class,'hi_sys')]"):
        cells = [_text(td) for td in tr.xpath("./td")]
        if len(cells) < 12:
            raise RuntimeError("строка таблицы ГРЛС короче 12 колонок — разметка могла измениться")
        guid = re.search(r"det\('([0-9a-fA-F-]{36})'", tr.get("onclick") or "")
        if not guid:
            raise RuntimeError("у строки таблицы ГРЛС нет идентификатора карточки (routingGuid) — разметка могла измениться")
        rows.append({
            "reg_number": cells[6], "trade_name": cells[1], "inn": cells[2], "form": cells[3],
            "holder": cells[4], "holder_country": cells[5],
            "reg_date": _iso(cells[7]), "reg_end": _iso(cells[8]), "amendment": _iso(cells[9]),
            "status": cells[10], "decision": _iso(cells[11]),
            "routing_guid": guid.group(1),
        })
    return rows


# --- карточка ---

def parse_card(card_html: str) -> dict:
    """Карточка ЛП по идентификаторам элементов и разделам (tr.ter1: номер, заголовок, содержание)."""
    doc = html.fromstring(card_html)

    def by_id(element_id: str):
        found = doc.xpath(f'//*[@id="{element_id}"]')
        return found[0] if found else None

    def section(number: int):
        for tr in doc.xpath('//tr[contains(@class,"ter1")]'):
            cells = tr.xpath("./td")
            if cells and _text(cells[0]) == str(number):
                return cells[-1]
        return None

    def cell_value(cell) -> str | None:
        fields = cell.xpath(".//input[not(@type='hidden')]|.//textarea")
        return _value(fields[0]) if fields else (_text(cell) or None)

    def labelled(node) -> dict[str, str]:
        """Пары «подпись → значение» строк раздела: у вложенных таблиц значения — в input."""
        pairs = {}
        for tr in (node.xpath(".//tr") if node is not None else []):
            cells = tr.xpath("./td")
            if len(cells) >= 2 and _text(cells[0]):
                pairs.setdefault(_text(cells[0]), cell_value(cells[-1]))
        return {k: v for k, v in pairs.items() if v}

    def grid(number: int) -> list[list[str]]:
        return [[_text(td) for td in tr.xpath("./td")]
                for tr in (section(number).xpath('.//tr[contains(@class,"hi_sys")]') if section(number) is not None else [])]

    card = {
        "reg_number": _value(by_id("ctl00_plate_RegNr")),
        "trade_name": _value(by_id("ctl00_plate_TradeNmR")),
        "inn": _value(by_id("ctl00_plate_Innr")),
        "holder": _value(by_id("ctl00_plate_MnfClNmR")),
        "id_reg": _value(by_id("ctl00_plate_hfIdReg")),
    }
    if not card["reg_number"]:
        raise RuntimeError("карточка ГРЛС без регистрационного номера — разметка могла измениться")
    one = labelled(section(1))
    card["reg_date"] = _iso(one.get("Дата регистрации"))
    card["decision_date"] = _iso(one.get("Дата решения"))
    card["valid_until"] = _iso(one.get("Разрешён ввод в гражданский оборот до"))
    card["holder_country"] = labelled(section(2)).get("Страна")
    card["vital_essential"] = next((v for k, v in labelled(section(12)).items() if "ЖНВЛП" in k), None)

    stages = [{"stage": c[1], "name": c[2], "country": c[4]} for c in grid(6) if len(c) >= 5]
    card["production_stages"] = stages
    card["manufacturers"] = list(dict.fromkeys(s["name"] for s in stages if s["stage"].startswith("Производитель") and s["name"]))
    card["dosage_forms"] = [{"form": c[0], "dose": c[1]} for c in grid(5) if len(c) >= 4]
    card["pharmacotherapeutic_group"] = next((c[0] for c in grid(9) if c and c[0]), None)
    card["atc"] = [{"code": c[0], "name": c[1]} for c in grid(10) if len(c) >= 2 and c[0]]
    card["substances"] = [{"inn": c[0], "trade_name": c[1], "manufacturer": c[2]} for c in grid(11) if len(c) >= 3 and c[0]]
    return card


# --- инструкции ---

def parse_instructions(listing_text: str) -> list[dict]:
    """Ссылки на PDF инструкций, начиная с последнего изменения (Изм. №)."""
    payload = json.loads(listing_text)
    data = json.loads(payload["d"]) if isinstance(payload, dict) and isinstance(payload.get("d"), str) else payload
    if not isinstance(data, dict) or not isinstance(data.get("Sources"), list):
        raise RuntimeError("ответ AddInstrImg без Sources — изменился формат инструкций")
    files = []
    for source in data["Sources"]:
        for instruction in (source or {}).get("Instructions") or []:
            for image in instruction.get("Images") or []:
                path = str(image.get("Url") or "").replace("\\", "/")
                if path.lower().endswith(".pdf"):
                    label = str(image.get("Label") or instruction.get("Label") or "")
                    number = re.search(r"Изм\.\s*№\s*(\d+)", label)
                    files.append({"label": label, "amendment": int(number.group(1)) if number else -1,
                                  "url": SITE + path if path.startswith("/") else path})
    files.sort(key=lambda f: f["amendment"], reverse=True)
    return files


def indications_from_text(text: str) -> str | None:
    """Раздел «Показания к применению» инструкции — до «Противопоказаний»; None — раздела нет."""
    lines = [line.strip() for line in text.splitlines()]
    start = next((i for i, line in enumerate(lines) if HEADING.match(line)), None)
    if start is None:
        match = HEADING_INLINE.search(text)  # заголовок слит с текстом: «Показания к применению Препарат …»
        if not match:
            return None
        rest = text[match.end():]
        end = SECTION_END.search(rest)
        return _clean(rest[:end.start()] if end else rest)
    body = []
    for line in lines[start + 1:]:
        if SECTION_END.match(line):
            break
        body.append(line)
    return _clean("\n".join(body))


def _clean(text: str) -> str | None:
    text = re.sub(r"(?m)^\s*\d{1,3}\s*$\n?", "\n", text)  # номера страниц отдельной строкой
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return None
    return text[:INDICATION_LIMIT].rstrip() + ("…" if len(text) > INDICATION_LIMIT else "")


def indications_from_pdf(content: bytes) -> str | None:
    import pdfplumber

    with pdfplumber.open(io.BytesIO(content)) as pdf:
        text = "\n".join((page.extract_text() or "") for page in pdf.pages)
    return indications_from_text(text)


# --- запись ---

def build_record(row: dict, card: dict | None, indication: str | None, instruction_url: str | None,
                 raw_ref: str | None) -> Record:
    card = card or {}
    dates = {}
    for name, value in (
        ("registration", card.get("reg_date") or row.get("reg_date")),
        ("decision", card.get("decision_date") or row.get("decision")),
        ("amendment", row.get("amendment")),
        ("registration_end", card.get("valid_until") or row.get("reg_end")),  # плановый срок — не событие
    ):
        if value:
            dates[name] = value
    stages = card.get("production_stages") or []
    substances = card.get("substances") or []
    status = row.get("status") or ""
    return Record(
        record_id=row["reg_number"],
        url=CARD_URL + row["routing_guid"],
        title=card.get("trade_name") or row.get("trade_name") or row["reg_number"],
        org=card.get("holder") or row.get("holder") or None,
        indication=indication,
        dates=dates,
        raw_ref=raw_ref,
        extra={
            "inn": card.get("inn") or row.get("inn"),
            "form": row.get("form"),
            "holder_country": card.get("holder_country") or row.get("holder_country"),
            "manufacturer": "; ".join(card.get("manufacturers") or []) or None,
            "production_stages": [f"{s['stage']}: {s['name']} ({s['country']})" for s in stages] or None,
            "substance_manufacturer": "; ".join(dict.fromkeys(s["manufacturer"] for s in substances if s["manufacturer"])) or None,
            "dosage_forms": [" ".join(x for x in (d["form"], d["dose"]) if x) for d in card.get("dosage_forms") or []] or None,
            "atc": [" ".join(x for x in (a["code"], a["name"]) if x) for a in card.get("atc") or []] or None,
            "pharmacotherapeutic_group": card.get("pharmacotherapeutic_group"),
            "vital_essential": card.get("vital_essential"),
            "status": STATUS_LABELS.get(status, status) or None,
            "instruction_url": instruction_url,
        },
    )


# --- сбор ---

def _search_targets(query: str) -> list[tuple[str, str]]:
    """В каком поле формы искать запрос: (поле формы, что искали)."""
    if REG_NUMBER_QUERY.match(query):
        return [("ctl00$plate$txtRegNm", "номеру РУ")]
    return [("ctl00$plate$txtMNN", "МНН"), ("ctl00$plate$txtTorg", "торговому наименованию")]


def _load_card(fetcher, guid: str):
    """Карточка и её сырой ответ; None — карточка недоступна (причина — в заметке прогона)."""
    response = fetcher.get(CARD_URL + guid, suffix=".html")
    if response.status != 200:
        fetcher.note(f"карточка {guid}: HTTP {response.status} — запись без производителя и показаний")
        return None
    try:
        return parse_card(response.text), response.raw_path
    except RuntimeError as exc:
        fetcher.note(f"карточка {guid}: {exc}")
        return None


def _load_indications(fetcher, card: dict) -> tuple[str | None, str | None]:
    """Показания из PDF инструкции: (текст показаний, ссылка на PDF)."""
    number = card["reg_number"]
    if not card.get("id_reg"):
        return None, None
    listing = fetcher.post(INSTRUCTIONS_URL, json_body={"regNumber": number, "idReg": card["id_reg"]}, suffix=".json")
    if listing.status != 200:
        fetcher.note(f"инструкции {number}: HTTP {listing.status}")
        return None, None
    try:
        files = parse_instructions(listing.text)
    except (ValueError, RuntimeError) as exc:
        fetcher.note(f"инструкции {number}: {exc}")
        return None, None
    if not files:
        return None, None  # инструкции в источнике нет — показаний в источнике нет
    document = fetcher.get(files[0]["url"], suffix=".pdf")
    if document.status != 200:
        fetcher.note(f"инструкция {number}: HTTP {document.status}")
        return None, files[0]["url"]
    try:
        indication = indications_from_pdf(document.content)
    except Exception as exc:  # noqa: BLE001 — повреждённый PDF даёт разные исключения, запись не теряем
        fetcher.note(f"инструкция {number}: PDF не разобран ({type(exc).__name__})")
        return None, files[0]["url"]
    if indication is None:
        fetcher.note(f"инструкция {number}: раздел «Показания» не найден (возможно, скан без текстового слоя)")
    return indication, files[0]["url"]


def collect(query: str, fetcher, limit: int):
    """Запрос = МНН (также торговое наименование или номер РУ). Отдаёт страницу результатов
    целиком; карточки — первым `limit` строкам (они же самые свежие по дате регистрации)."""
    q = (query or "").strip() or DEFAULT_QUERY
    form = fetcher.get(SEARCH_URL, suffix=".html")
    if form.status != 200:
        raise RuntimeError(f"форма поиска ГРЛС: HTTP {form.status}")
    fields = _hidden_fields(form.text)
    if "__VIEWSTATE" not in fields:
        raise RuntimeError("на странице ГРЛС нет скрытых полей формы (__VIEWSTATE) — сайт изменился")
    page_size = min(max(limit, 10), MAX_PAGE_SIZE)

    rows, page, used = None, None, None
    for field, label in _search_targets(q):
        data = dict(fields, **{"ctl00$plate$isFS": "0", "ctl00$plate$txtRegNm": "", "ctl00$plate$txtMNN": "",
                              "ctl00$plate$LF": "", "ctl00$plate$txtTorg": "", "ctl00$plate$ownName": "",
                              "ctl00$plate$txtMnf": "", "ctl00$plate$txtMnfCountry": "",
                              "ctl00$plate$txtRecordOnPageCount": str(page_size),
                              "ctl00$plate$bSeek": "Найти", field: q})
        page = fetcher.post(SEARCH_URL, data=data, suffix=".html")
        if "pageNum=" not in page.url:
            raise RuntimeError("ГРЛС не перешёл на страницу результатов — изменилась форма поиска или сайт отказал")
        rows = parse_results(page.text)
        if rows:
            used = label
            break
    fetcher.seen = len(rows or [])
    if not rows:
        fetcher.note(f"по запросу {q!r} в ГРЛС ничего не найдено (искали по МНН и торговому наименованию)")
        return

    records, cards, broken, found = [], 0, 0, 0
    for index, row in enumerate(rows):
        card = indication = instruction_url = None
        raw_ref = page.raw_path
        if fetcher.scope.get("details", True) and index < limit:
            loaded = _load_card(fetcher, row["routing_guid"])
            if loaded is None:
                broken += 1
            else:
                card, raw_ref = loaded
                cards += 1
                indication, instruction_url = _load_indications(fetcher, card)
                found += indication is not None
        records.append(build_record(row, card, indication, instruction_url, raw_ref))
    if cards + broken:
        if not cards:
            raise RuntimeError(f"ни одна из {broken} карточек ГРЛС не разобралась — разметка карточки изменилась")
        fetcher.note(f"запрос по {used}; на странице {len(rows)} записей (строк на странице: {page_size}); "
                     f"карточки разобраны: {cards}" + (f", не разобрались: {broken}" if broken else "")
                     + f"; показания из инструкции найдены: {found}")
    else:
        fetcher.note(f"запрос по {used}; на странице {len(rows)} записей (строк на странице: {page_size}); без карточек")
    for record in records:
        record.source = fetcher.source_id
        record.record_type = "approval"
        yield record
