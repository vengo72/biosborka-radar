"""WHO ICTRP — поисковый портал клинических исследований (legacy, trialsearch.who.int).

Канал для записей первичных реестров, которых нет в прямом доступе: ChiCTR (Китай),
UMIN-CTR (Япония). Портал ASP.NET: статический GET не отдаёт выдачу, но кнопка
«Export to CSV» (постбек с полями формы __VIEWSTATE, __EVENTVALIDATION) возвращает
CSV со всеми записями запроса по префиксу идентификатора, например «ChiCTR*».

Границы (проверено 26.11.2026):
- зеркало неполное: в нём 1941 запись ChiCTR и 756 записей JPRN, тогда как в самих
  реестрах их в десятки раз больше; для jRCT есть прямой адаптер domains/jrct.py;
- wildcard-выгрузка тянет связанные записи других реестров (ITMCTR, NCT, CTIS) —
  адаптер оставляет только свой префикс идентификатора;
- комбинация «слово + префикс» в поиске портала ненадёжна, поэтому поиск по сфере
  или по запросу пользователя выполняется локально по выгруженному срезу;
- выгрузка одного префикса лежит на складе сырья и переиспользуется весь день,
  чтобы прогон по нескольким сферам не повторял один и тот же запрос.
"""

from __future__ import annotations

import csv
import io
import re
from lxml import html

from ..contract import Record
from ..runner import slugify

SEARCH_URL = "https://trialsearch.who.int/Default.aspx"

TEXT_FIELDS = ("Public title", "Scientific title", "Condition", "Intervention")


def _export_csv(query: str, fetcher):
    """Постбек «Export to CSV»: GET формы + POST с кнопкой Button7. Отдаёт результат запроса."""
    page = fetcher.get(SEARCH_URL, params={"query": query}, suffix=".html")
    if page.status != 200:
        raise RuntimeError(f"GET поиска ICTRP: HTTP {page.status}")
    doc = html.fromstring(page.text)
    fields = {
        inp.get("name"): (inp.get("value") or "")
        for inp in doc.xpath('//input[@type="hidden"]')
        if inp.get("name")
    }
    fields["Button7"] = "Export to CSV"
    export = fetcher.post(SEARCH_URL, params={"query": query}, data=fields, suffix=".csv")
    if export.status != 200 or "<html" in export.text[:300].lower() or "TrialID" not in export.text[:200]:
        raise RuntimeError(f"POST экспорта ICTRP: HTTP {export.status}, ответ не похож на CSV")
    return export


def _load_rows(query: str, fetcher) -> list[dict]:
    """Выгрузка префикса с дневным кэшем на складе: прогон по нескольким сферам не повторяет запрос."""
    key = f"ictrp:{query}"
    cached = fetcher.store.loaded_today(key)
    if cached:
        fetcher.last_raw_ref = cached  # записи ссылаются на файл склада, копии не создаём
        fetcher.note("выгрузка ICTRP взята со склада за сегодня")
        return list(csv.DictReader(io.StringIO(fetcher.store.path(cached).read_bytes().decode("utf-8-sig", errors="replace"))))
    else:
        export = _export_csv(query, fetcher)
        raw = export.content
        fetcher.store.remember(key, export.raw_path)
    return list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig", errors="replace"))))


def norm_date(value: str) -> str | None:
    """DD/MM/YYYY или YYYYMMDD → YYYY-MM-DD; иначе None."""
    value = (value or "").strip()
    m = re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})", value)
    if m:
        dd, mm, yyyy = m.groups()
        return f"{yyyy}-{mm}-{dd}"
    m = re.fullmatch(r"(\d{8})", value)
    if m:
        s = m.group(1)
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return None


def _first(*values: str) -> str:
    for v in values:
        v = (v or "").strip()
        if v:
            return v
    return ""


def keywords_for(scope: dict) -> list[str]:
    """Слова отбора прогона: термины сферы на всех языках и запрос пользователя."""
    words = [w for w in (scope.get("terms") or {}).values() if w] if scope.get("sphere") else []
    if scope.get("text"):
        words.append(scope["text"])
    return [w.lower() for w in words]


def matches(row: dict, keywords: list[str]) -> bool:
    if not keywords:
        return True
    haystack = " ".join((row.get(k) or "") for k in TEXT_FIELDS).lower()
    return any(word in haystack for word in keywords)


def _record(row: dict, trial_id: str, raw_ref: str | None) -> Record:
    dates = {}
    for name, key in (
        ("registration", "Date registration3"), ("enrollment", "Date enrollement"),
        ("refreshed", "Last Refreshed on"), ("results_posted", "results date posted"),
        ("results_completed", "results date completed"),
        ("first_publication", "results date first publication"),
    ):
        iso = norm_date(row.get(key, "")) or (norm_date(row.get("Date registration", "")) if name == "registration" else None)
        if iso:
            dates[name] = iso
    return Record(
        record_id=trial_id,
        url=_first(row.get("web address"), f"https://trialsearch.who.int/Trial2.aspx?TrialID={trial_id}"),
        title=_first(row.get("Public title"), row.get("Scientific title"), trial_id),
        org=(row.get("Primary sponsor") or "").strip() or None,
        indication=(row.get("Condition") or "").strip() or None,
        dates=dates,
        raw_ref=raw_ref,
        extra={
            "source_register": (row.get("Source Register") or "").strip(),
            "recruitment_status": (row.get("Recruitment Status") or "").strip(),
            "phase": (row.get("Phase") or "").strip(),
            "intervention": (row.get("Intervention") or "").strip() or None,
        },
    )


def collect_with_prefix(prefix: str):
    """Адаптер для одного первичного реестра: query — поисковый префикс портала
    (например «ChiCTR*»), prefix — начало идентификатора своего реестра."""

    def _collect(query: str, fetcher, limit: int):
        rows = [r for r in _load_rows(query, fetcher)
                if (r.get("TrialID") or "").strip().upper().startswith(prefix.upper())]
        fetcher.seen = len(rows)
        keywords = keywords_for(fetcher.scope)
        kept = 0
        for row in rows:
            if not matches(row, keywords):
                continue
            record = _record(row, row["TrialID"].strip(), fetcher.last_raw_ref)
            record.source = fetcher.source_id
            record.record_type = "trial"
            kept += 1
            yield record
            if kept >= limit:
                return
        fetcher.note(f"в зеркале {len(rows)} записей с префиксом {prefix}; без отбора по словам: {kept}")

    return _collect
