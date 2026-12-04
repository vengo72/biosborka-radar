"""Google Patents — патенты РФ по названию молекулы: запасной путь без ключа Роспатента.

Доступ (проверено 01.12.2026): JSON-выдача поиска отдаётся напрямую, без ключа и капчи:
  GET https://patents.google.com/xhr/query?url=<внутренние параметры>&exp=
  внутренние параметры: q=<запрос>&country=RU&num=<записей на страницу>[&sort=new][&page=N]
  → {"results": {"total_num_results", "total_num_pages", "cluster": [{"result": [{"patent": {…}}]}]}}
Это внутренний, не документированный адрес сервиса Google: условия использования Google
запрещают автоматический доступ без разрешения. Домен годится для исследовательского
прототипа; для работы у заказчика — официальный API Роспатента (ru_rospatent, нужен ключ).

Запрос передаётся как есть, поэтому работает синтаксис Google Patents: TI=(слово) — по названию,
AB=(слово) — по реферату, «фраза в кавычках». По умолчанию ищет по всему тексту.

Что выяснено: по РФ данные запаздывают примерно на три месяца (01.12.2026 новейшая публикация —
08.09.2026), фильтр after=publication не действует (before — действует), total_num_results
обрезан на 200. Для недельной ленты источник непригоден — только для досье; при недельном окне
включается sort=new (свежие по дате публикации). Изобретатели в запись не берутся.

Правовой статус: в выдаче есть оценка самого Google по странам (family_metadata.country_status:
ACTIVE, NOT_ACTIVE, UNKNOWN). Для выданных патентов (вид C1, C2, C8, C9) адаптер берёт
официальный статус из открытого реестра ФИПС (domains/fips.py): статус и дату его изменения,
патентообладателя, номер и дату подачи заявки, МПК.
"""

from __future__ import annotations

import html
import json
import re
from urllib.parse import quote

from . import fips
from ..contract import Record

SITE = "https://patents.google.com"
QUERY_URL = SITE + "/xhr/query"
PATENT_URL = SITE + "/patent/{number}/ru"
PDF_URL = "https://patentimages.storage.googleapis.com/"
DEFAULT_QUERY = "абиратерон"
MAX_PAGE_SIZE = 50
MAX_PAGES = 3
GRANTED = re.compile(r"^RU\d+[CS]\d?$")  # выданный патент; A — публикация заявки, статуса в реестре нет
TAGS = re.compile(r"<[^>]+>")
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def inner_query(query: str, window_start: str | None, page: int = 0, page_size: int = 10) -> str:
    """Внутренние параметры выдачи в сыром виде — сайт держит их одной закодированной строкой в url=…"""
    params = [("q", query), ("country", "RU"), ("num", str(page_size))]
    if window_start:
        params.append(("sort", "new"))  # фильтра «после даты» у сервиса нет — берём свежие первыми
    if page:
        params.append(("page", str(page)))
    return "&".join(f"{key}={value}" for key, value in params)


def _clean(value: object) -> str | None:
    return re.sub(r"\s+", " ", html.unescape(TAGS.sub(" ", str(value or "")))).strip() or None


def parse_payload(text: str) -> tuple[int, list[dict]]:
    """Ответ выдачи: всего по запросу и патенты страницы."""
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise RuntimeError(f"Google Patents ответил не JSON (вероятно, страница блокировки «Sorry…»): {text[:80]!r}") from exc
    results = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(results, dict) or not isinstance(results.get("cluster"), list):
        raise RuntimeError("ответ Google Patents без results.cluster — изменился формат или сайт отказал")
    items = [row["patent"] for cluster in results["cluster"] for row in (cluster or {}).get("result") or []
             if isinstance(row, dict) and isinstance(row.get("patent"), dict)]
    total = results.get("total_num_results")
    return (total if isinstance(total, int) else len(items)), items


def google_status(patent: dict) -> str | None:
    """Оценка статуса самим Google для РФ (не официальный реестр)."""
    aggregated = (patent.get("family_metadata") or {}).get("aggregated") or {}
    for entry in aggregated.get("country_status") or []:
        if isinstance(entry, dict) and entry.get("country_code") == "RU":
            return (entry.get("best_patent_stage") or {}).get("state") or None
    return None


def item_summary(patent: dict) -> dict:
    """Патент из выдачи в словарь полей записи; изобретатели не читаются."""
    number = str(patent.get("publication_number") or "").strip()
    if not re.fullmatch(r"RU\d+[A-Z]\d?", number):
        raise RuntimeError(f"в выдаче Google Patents номер вида {number!r} — изменился формат ответа")
    dates = {}
    for name, key in (("priority", "priority_date"), ("application", "filing_date"),
                      ("grant", "grant_date"), ("publication", "publication_date")):
        if isinstance(patent.get(key), str) and ISO_DATE.fullmatch(patent[key]):
            dates[name] = patent[key]
    snippet = _clean(patent.get("snippet")) or ""
    digits = re.match(r"\d+", number[2:]).group(0)  # номер без кода вида документа: RU2660349C2 → 2660349
    return {
        "number": number, "kind": re.sub(r"^RU\d+", "", number), "digits": digits,
        "title": _clean(patent.get("title")) or number, "assignee": _clean(patent.get("assignee")),
        "snippet": (snippet[:300] + ("…" if len(snippet) > 300 else "")) or None,
        "pdf_url": PDF_URL + patent["pdf"] if patent.get("pdf") else None,
        "google_status": google_status(patent), "dates": dates,
    }


def build_record(summary: dict, official: dict | None, raw_ref: str | None) -> Record:
    official = official or {}
    dates = dict(summary["dates"])
    for name, key in (("registration", "registration_date"), ("application_publication", "application_publication_date"),
                      ("status_change", "status_changed")):
        if official.get(key):
            dates[name] = official[key]
    if official.get("filing_date"):
        dates.setdefault("application", official["filing_date"])
    return Record(
        record_id=summary["number"],
        url=PATENT_URL.format(number=summary["number"]),
        title=official.get("title") or summary["title"],
        org="; ".join(official.get("patentees") or []) or summary["assignee"],
        dates=dates,
        raw_ref=raw_ref,
        extra={
            "kind": official.get("kind") or summary["kind"] or None,
            "application_no": official.get("application_no"),
            "territory": "RU",
            "assignee": summary["assignee"],
            "patentees": official.get("patentees") or None,
            "ipc": official.get("ipc") or None,
            "status": official.get("status") or summary["google_status"],
            "status_source": "ФИПС (открытый реестр)" if official.get("status") else ("Google Patents (оценка)" if summary["google_status"] else None),
            "snippet": summary["snippet"],
            "pdf_url": summary["pdf_url"],
        },
    )


def collect(query: str, fetcher, limit: int):
    """Запрос — слово или фраза (допустим синтаксис Google Patents). Страницы листаются, пока не
    набранся `limit`; выданным патентам дополняется официальный статус из ФИПС."""
    q = (query or "").strip() or DEFAULT_QUERY
    window_start = fetcher.scope.get("window_start")
    page_size = min(max(limit, 10), MAX_PAGE_SIZE)
    found: list[tuple[dict, str | None]] = []  # патент и сырой ответ страницы, с которой он взят
    total, page = None, 0
    while True:
        # параметры выдачи сайт держит закодированными внутри url= — собираем адрес целиком, без params
        response = fetcher.get(f"{QUERY_URL}?url={quote(inner_query(q, window_start, page, page_size), safe='')}&exp=",
                               headers={"Accept": "application/json"}, suffix=".json")
        if response.status != 200:
            raise RuntimeError(f"поиск Google Patents: HTTP {response.status}")
        total, batch = parse_payload(response.text)
        found.extend((patent, response.raw_path) for patent in batch)
        if len(batch) < page_size or len(found) >= limit or page >= MAX_PAGES - 1:
            break
        page += 1
    fetcher.seen = total
    if not found:
        fetcher.note(f"по запросу {q!r} в Google Patents (страна RU) ничего не найдено")
        return

    details = fetcher.scope.get("details", True)
    records = []
    register_opened = False
    official_count = missing = failures = granted = 0
    for patent, raw_ref in found[:limit]:
        summary = item_summary(patent)
        official = None
        if details and GRANTED.match(summary["number"]):
            granted += 1
            if not register_opened:
                try:
                    fips.open_register(fetcher)
                except RuntimeError as exc:
                    raise RuntimeError(f"открытый реестр ФИПС не открылся, официальный статус недоступен: {exc}") from exc
                register_opened = True
            try:
                official, raw_ref = fips.lookup(fetcher, summary["digits"])
            except RuntimeError as exc:
                failures += 1
                fetcher.note(f"ФИПС {summary['number']}: {exc}")
        if official:
            official_count += 1
        elif details and GRANTED.match(summary["number"]) and not failures:
            missing += 1  # выданный патент есть в Google, но в открытом реестре ФИПС его нет
        records.append(build_record(summary, official, raw_ref))
    if granted:
        if failures >= granted:
            raise RuntimeError(f"открытый реестр ФИПС не отдал ни один из {granted} статусов — см. заметки прогона")
        fetcher.note(f"всего по запросу {total}; взято {len(found[:limit])} патентов; официальный статус из ФИПС: {official_count}"
                     + (f"; нет в реестре ФИПС: {missing}" if missing else "")
                     + (f"; ошибок ФИПС: {failures}" if failures else ""))
    else:
        fetcher.note(f"всего по запросу {total}; взято {len(found[:limit])} патентов; без реестра ФИПС — статус из данных Google или пустой")
    for record in records:
        record.source = fetcher.source_id
        record.record_type = "patent"
        yield record
