"""ФИПС — открытые реестры, реестр изобретений (new.fips.ru/registers-web, RUPAT).

Доступ (проверено 01.12.2026): прямой HTTP без капчи и антибота — браузер не нужен.
Приложение сессионное:
  1) GET  /registers-web/ — открывает сессию;
  2) GET  /registers-web/action?acName=clickRegister&regName=RUPAT — выбирает реестр изобретений;
  3) POST /registers-web/action?acName=searchFormSubmit — поиск: searchPar=par_5 (номер регистрации),
     searchParValue=<номер>, DB=RUPAT, DocNumber=0, TypeFile=html → «Найдено N документ(а/ов)»;
  4) GET  /registers-doc-view/fips_servlet?DB=RUPAT&DocNumber=<номер>&TypeFile=html — карточка патента;
     ссылка стабильна: открывается и без сессионных параметров (rn, QID).

Реестр ищет только по номеру регистрации, дате публикации и индексу МПК — по названию и
патентообладателю поиска нет. Поэтому источник работает как проверка статуса по известному
номеру (запрос — один или несколько номеров через запятую/пробел), а не как поиск по молекуле.

В карточке: (11) номер, (13) код вида, (54) название, (73) патентообладатель(и), (22) заявка и дата
подачи, дата регистрации, (45) дата публикации, (51) МПК, статус («действует», «прекратил действие»…)
с датой последнего изменения. Авторы (72) и адрес для переписки в запись не берутся.
"""

from __future__ import annotations

import re

from lxml import html

from ..contract import Record

SITE = "https://new.fips.ru"
REGISTER_URL = SITE + "/registers-web/"
OPEN_URL = SITE + "/registers-web/action?acName=clickRegister&regName=RUPAT"
SEARCH_URL = SITE + "/registers-web/action?acName=searchFormSubmit"
DOCUMENT_URL = SITE + "/registers-doc-view/fips_servlet?DB=RUPAT&DocNumber={number}&TypeFile=html"
DEFAULT_QUERY = "2643515"  # пример номера: источник работает по номеру, а не по слову
RU_DATE = r"(\d{2})\.(\d{2})\.(\d{4})"


def _iso(value: str | None) -> str | None:
    m = re.fullmatch(RU_DATE, (value or "").strip())
    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else None


def _clean(value: object) -> str | None:
    return re.sub(r"\s+", " ", str(value or "")).strip() or None


def patent_numbers(query: str) -> list[str]:
    """Номера патентов в запросе: группы из 5–10 цифр (вид документа RU…C2 и пробелы «2 643 515» не мешают)."""
    plain = re.sub(r"\b[Rr][Uu](?=\d)", "", query)
    return list(dict.fromkeys(re.sub(r"\D", "", m) for m in re.findall(r"\d[\d ]{4,12}\d", plain)))


def parse_search(page_html: str) -> int:
    """Сколько документов реестра нашлось по номеру."""
    text = " ".join(html.fromstring(page_html).text_content().split())
    m = re.search(r"Найдено\s+(\d+)\s+документ", text)
    if not m:
        raise RuntimeError("в ответе реестра ФИПС нет счётчика «Найдено N документ» — изменилась разметка или сессия не открыта")
    return int(m.group(1))


def parse_document(doc_html: str) -> dict:
    """Карточка патента по кодам ИНИД и строке статуса; личные поля (72) и адрес не читаются."""
    doc = html.fromstring(doc_html)
    text = " ".join(doc.text_content().split())

    def between(marker: str, *stops: str) -> str | None:
        """Текст после маркера до ближайшего стоп-кода; по умолчанию — до любого кода ИНИД."""
        stops = stops or (r"\(\d{2,3}\)",)
        m = re.search(re.escape(marker) + r"\s*(.*?)(?=" + "|".join(stops) + r")", text, re.S)
        return _clean(m.group(1)) if m else None

    def dated(pattern: str) -> str | None:
        """Дата DD.MM.YYYY, идущая после шаблона (маркер и всё, что между ними)."""
        m = re.search(pattern + r"\s*" + RU_DATE, text)
        return _iso(m.group(0)[-10:]) if m else None

    head = re.search(r"\(11\)\s*([\d\s]{5,20}?)\s*\(\d{2,3}\)", text)
    number = re.sub(r"\D", "", head.group(1)) if head else None
    if not number:
        raise RuntimeError("в карточке ФИПС нет номера (11) — открылся не документ или изменилась разметка")
    status = status_changed = None
    cells = [" ".join(c.text_content().split()) for c in doc.xpath("//td|//th")]
    for index, cell in enumerate(cells[:-1]):
        if cell.startswith("Статус:"):
            status, status_changed = _clean(re.split(r"\s*\(", cells[index + 1])[0]), dated("последнее изменение статуса:\\s*")
            break
    if status is None:
        raise RuntimeError("в карточке ФИПС нет строки «Статус:» — изменилась разметка")
    patentees = between("(73) Патентообладатель(и):") or ""
    return {
        "number": number,
        "kind": between("(13)"),
        "title": between("(54)", r"\(57\)", r"\(\d{2,3}\)"),  # название кончается на реферате, а не на «формулы (2)»
        "patentees": [p.strip() for p in patentees.split(";") if p.strip()],
        "application_no": between("(22) Заявка:", r"[,\s]"),
        "filing_date": dated(re.escape("(22) Заявка:") + r"\s*\d+,\s*"),
        "registration_date": dated(re.escape("Дата регистрации:")),
        "publication_date": dated(re.escape("(45) Опубликовано:")),
        "application_publication_date": dated(re.escape("(43) Дата публикации заявки:")),
        "ipc": [re.sub(r"\s+", " ", c) for c in re.findall(r"[A-H]\d{2}\s?[A-Z]\s?\d+/\d+", between("(51) МПК") or "")],
        "status": status,
        "status_changed": status_changed,
    }


def open_register(fetcher) -> None:
    """Открывает сессию и реестр изобретений; без открытого реестра поиск не работает."""
    if fetcher.get(REGISTER_URL, suffix=".html").status != 200:
        raise RuntimeError("ФИПС: каталог открытых реестров недоступен")
    opened = fetcher.get(OPEN_URL, suffix=".html")
    if opened.status != 200 or "searchFormSubmit" not in opened.text or 'name="searchPar"' not in opened.text:
        raise RuntimeError("ФИПС: форма поиска реестра изобретений не открылась — изменился вход в реестр")


def lookup(fetcher, number: str) -> tuple[dict | None, str | None]:
    """Карточка патента по номеру регистрации: (поля, сырой ответ) или (None, None), если номера нет."""
    found = fetcher.post(SEARCH_URL, data={"searchPar": "par_5", "searchParValue": number, "DB": "RUPAT",
                                           "DocNumber": "0", "TypeFile": "html"}, suffix=".html")
    if found.status != 200:
        raise RuntimeError(f"ФИПС: поиск по номеру {number}: HTTP {found.status}")
    if parse_search(found.text) == 0:
        return None, None
    document = fetcher.get(DOCUMENT_URL.format(number=number), suffix=".html")
    if document.status != 200:
        raise RuntimeError(f"ФИПС: карточка {number}: HTTP {document.status}")
    patent = parse_document(document.text)
    if patent["number"] != number:
        raise RuntimeError(f"ФИПС: по номеру {number} открылась карточка другого патента ({patent['number']})")
    return patent, document.raw_path


def build_record(patent: dict, raw_ref: str | None) -> Record:
    dates = {}
    for name, key in (("application", "filing_date"), ("registration", "registration_date"),
                      ("publication", "publication_date"), ("application_publication", "application_publication_date"),
                      ("status_change", "status_changed")):
        if patent.get(key):
            dates[name] = patent[key]
    return Record(
        record_id=patent["number"],
        url=DOCUMENT_URL.format(number=patent["number"]),
        title=patent.get("title") or f"Патент RU {patent['number']}",
        org="; ".join(patent.get("patentees") or []) or None,
        dates=dates,
        raw_ref=raw_ref,
        extra={"kind": patent.get("kind"), "application_no": patent.get("application_no"), "territory": "RU",
               "patentees": patent.get("patentees") or None, "ipc": patent.get("ipc") or None,
               "status": patent.get("status")},
    )


def collect(query: str, fetcher, limit: int):
    """Запрос — номер патента (или несколько через запятую/пробел, например «2643515, 2660349»)."""
    numbers = patent_numbers((query or "").strip() or DEFAULT_QUERY)
    if not numbers:
        raise RuntimeError("ФИПС: в запросе нет номера патента — открытый реестр ищет по номеру, дате публикации или МПК, "
                           "а не по названию; патенты по молекуле ищет ru_google_patents")
    open_register(fetcher)
    records, found = [], 0
    for number in numbers[:limit]:
        patent, raw_ref = lookup(fetcher, number)
        if patent is None:
            fetcher.note(f"ФИПС: номер {number} в реестре изобретений не найден")
            continue
        found += 1
        record = build_record(patent, raw_ref)
        record.source = fetcher.source_id
        record.record_type = "patent"
        records.append(record)
    fetcher.seen = found
    yield from records
