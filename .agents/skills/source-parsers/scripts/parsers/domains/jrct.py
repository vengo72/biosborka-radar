"""jRCT — государственный реестр клинических исследований Японии (jrct.mhlw.go.jp).

Проверено 26.11.2026: и поиск, и карточка отдаются обычным GET, без токенов и входа.
- поиск: /search?searched=1&free=<слово>&…&language=en&page=N&sort=record_cert_date —
  серверный HTML, 50 исследований на страницу, в порядке даты регистрации;
- карточка: /en-latest-detail/<id> — таблицы «поле → значение» (спонсор, дизайн,
  размер выборки, вмешательство, вторичные идентификаторы).

Два режима работы:
- запрос пользователя (query непустой) — прямой поиск по слову;
- базовый прогон (query пустой) — одна лента свежих исследований в порядке даты
  регистрации, страницы кэшируются на день; базовые сферы отбираются по ней локально.

Ограничение объёма. Сайт просит не собирать данные массово автоматическими
программами. 26.11.2026 после серии автоматических поисков доступ к /search был
закрыт ответом «403 Request blocked» (CloudFront), карточки при этом открывались.
Поэтому адаптер не делает несколько поисков подряд, держит паузу и при 403
останавливается с пояснением, а не повторяет запрос. Ограничение не обходится.

НЕ ПРОВЕРЕНО живьём: выдача без поискового слова (лента свежих) — на момент
написания поиск был закрыт; режим закреплён только тестами на фикстурах.

В записи попадают организации и научные поля; личные контакты исследования
(имена, телефоны, почты, этические комитеты) не извлекаются.
"""

from __future__ import annotations

import re
from lxml import html

from ..contract import Record

BASE = "https://jrct.mhlw.go.jp"
SEARCH_URL = BASE + "/search"
DETAIL_URL = BASE + "/en-latest-detail/"
DEFAULT_QUERY = ""            # пустой запрос — лента свежих исследований
PAGE_SIZE = 50
LATEST_DEPTH = 200             # сколько свежих исследований брать для отбора по сферам

MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
          "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12}

# Заголовки таблиц карточки с личными данными — не разбираем
PRIVATE_TABLES = ("Contact for", "Name of Certified Review Board")

# Номер исследования: jRCT + категория (цифра или буква) + год и порядковый номер,
# например jRCT2071260115 и jRCTs062260077
TRIAL_ID = re.compile(r"jRCT[0-9a-z]\d{9}")

BLOCKED_MESSAGE = (
    "поиск jRCT закрыл доступ (HTTP 403, Request blocked): сайт ограничивает автоматические "
    "запросы и просит не собирать данные массово. Не повторяйте поиск чаще, чем через несколько "
    "часов, и не обходите ограничение"
)


def _text(node) -> str:
    return re.sub(r"\s+", " ", node.text_content() or "").strip()


def en_date(value: str) -> str | None:
    """'Nov. 25, 2026' и 'July. 24, 2026' → '2026-11-25'."""
    m = re.search(r"([A-Za-z]+)\.?\s+(\d{1,2}),\s*(\d{4})", value or "")
    if not m:
        return None
    month = MONTHS.get(m.group(1).lower())
    if not month:
        return None
    return f"{int(m.group(3)):04d}-{month:02d}-{int(m.group(2)):02d}"


def search_params(query: str, page: int) -> dict:
    params = {
        "searched": 1, "title_op": 0, "dis_op": 0, "crit_op": 0, "inter_op": 0,
        "com_op": 0, "prod_op": 0, "free_op": 0,
        "language": "en", "page": page, "sort": "record_cert_date",
    }
    if query:
        params["free"] = query
    return params


def parse_list(page_html: str) -> tuple[int | None, list[dict]]:
    """Число найденных исследований и строки выдачи."""
    doc = html.fromstring(page_html)
    m = re.search(r"(\d[\d,]*)\s+studies", _text(doc))
    total = int(m.group(1).replace(",", "")) if m else None
    rows = []
    for tr in doc.xpath("//table[contains(@class,'table-search')]/tbody/tr"):
        cells = [_text(td) for td in tr.xpath("./td")]
        if len(cells) < 5 or not TRIAL_ID.fullmatch(cells[0]):
            continue
        rows.append({
            "id": cells[0], "title": cells[1], "condition": cells[2],
            "status": cells[3], "modified": en_date(cells[4]),
        })
    return total, rows


def _load_page(fetcher, query: str, page: int, cache_name: str | None = None) -> tuple[str, str | None]:
    """Страница выдачи: со склада (лента свежих, дневной кэш) или запросом. Возвращает (html, raw_ref)."""
    if cache_name:
        cached = fetcher.store.loaded_today(cache_name)
        if cached:
            fetcher.note("страница ленты взята со склада за сегодня")
            return fetcher.store.path(cached).read_text(encoding="utf-8", errors="replace"), cached

    res = fetcher.get(SEARCH_URL, params=search_params(query, page), suffix=".html")
    if res.status == 403:
        raise RuntimeError(BLOCKED_MESSAGE)
    if res.status != 200:
        raise RuntimeError(f"поиск jRCT: HTTP {res.status}")
    if cache_name:
        fetcher.store.remember(cache_name, res.raw_path)
    return res.text, res.raw_path


def _collect_rows(fetcher, query: str, depth: int) -> tuple[int | None, list[dict], str | None]:
    """Страницы выдачи до depth строк. Останавливается, как только строк достаточно."""
    collected: list[dict] = []
    total = None
    list_ref = None
    page = 1
    while True:
        text, list_ref = _load_page(fetcher, query, page, cache_name=None if query else f"jrct-feed:page-{page}")
        total, rows = parse_list(text)
        if total is None and not rows:
            raise RuntimeError("в ответе jRCT нет таблицы результатов — разметка могла измениться")
        if page == 1:
            what = f"по запросу {query!r}" if query else "в реестре"
            fetcher.note(f"jRCT: {what} найдено {total if total is not None else 'неизвестно'}")
        if not rows:
            break
        collected.extend(rows[: depth - len(collected)])
        if len(collected) >= depth:
            break
        if total is not None and len(collected) >= total:
            break
        if len(rows) < PAGE_SIZE:
            break
        page += 1
    return total, collected, list_ref


def _matches(row: dict, keywords: list[str]) -> bool:
    if not keywords:
        return True
    haystack = f"{row['title']} {row['condition']}".lower()
    return any(word in haystack for word in keywords)


def parse_detail(page_html: str) -> dict:
    """Поля карточки: 'Заголовок' → значение; для строк из трёх ячеек ключ 'Заголовок: подзаголовок'.

    Дополнительно: affiliations — организации из контактных блоков (только названия),
    funding — все источники финансирования (их может быть несколько).
    """
    doc = html.fromstring(page_html)
    fields: dict = {"affiliations": [], "funding": []}
    for table in doc.xpath("//table[contains(@class,'table-bordered')]"):
        first = table.xpath(".//tr[1]")
        private = bool(first) and any(_text(first[0]).startswith(p) for p in PRIVATE_TABLES)
        for tr in table.xpath(".//tr"):
            cells = [_text(c) for c in tr.xpath("./th|./td")]
            if len(cells) == 2 and cells[0]:
                key, value = cells[0], cells[1]
                if private:
                    if key == "Affiliation" and value and value not in fields["affiliations"]:
                        fields["affiliations"].append(value)
                    continue
                if key == "Source of Monetary Support" and value and value.lower() != "none":
                    if value not in fields["funding"]:
                        fields["funding"].append(value)
                fields.setdefault(key, value)
            elif len(cells) >= 3 and cells[0] and cells[1] and not private:
                fields.setdefault(f"{cells[0]}: {cells[1]}", cells[2])
    return fields


def _by_prefix(fields: dict, prefix: str) -> str | None:
    for key, value in fields.items():
        if key.startswith(prefix) and value:
            return value
    return None


def _build(record_id: str, row: dict | None, detail: dict | None) -> Record:
    detail = detail or {}
    row = row or {}
    dates = {}
    for name, value in (
        ("registered", detail.get("Date of registration")),
        ("modified", detail.get("Last modified on") or row.get("modified")),
        ("enrollment_start", detail.get("Anticipated date of first enrollment"))  # плановый срок
    ):
        if value:
            iso = en_date(value) if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) else value
            if iso:
                dates[name] = iso
    design = {k.split(":", 1)[1].strip(): v for k, v in detail.items() if k.startswith("Study Design:")}
    secondary = [s.strip() for s in re.split(r"[;\n]+", detail.get("Secondary ID(s)", "")) if s.strip()]
    sponsor = (detail.get("Primary Sponsor") or "").strip()
    funding = detail.get("funding") or []
    if sponsor.lower() in ("", "none", "not applicable"):
        sponsor = ", ".join(funding)  # исследования врачей: заказчик указан в источниках финансирования
    return Record(
        record_id=record_id,
        url=DETAIL_URL + record_id,
        title=detail.get("Scientific Title") or detail.get("Public Title") or row.get("title") or record_id,
        org=sponsor or None,
        indication=(detail.get("Health Condition(s) or Problem(s) Studied") or row.get("condition")) or None,
        dates=dates,
        extra={
            "recruitment_status": detail.get("Recruitment Status") or row.get("status"),
            "study_type": detail.get("Study Type"),
            "target_sample_size": detail.get("Target sample size"),
            "public_title": detail.get("Public Title"),
            "secondary_ids": secondary,
            "intervention": detail.get("Intervention(s)"),
            "primary_outcome": detail.get("Primary Outcome(s)"),
            "study_design": design,
            "primary_sponsor": (detail.get("Primary Sponsor") or "").strip() or None,
            "funding": funding,
            "affiliations": detail.get("affiliations") or [],
            "countries_outside_japan": _by_prefix(detail, "Countries of Recruitment"),
        },
    )


def _keywords(fetcher) -> list[str]:
    """Слова отбора по ленте свежих: термины сферы и запрос пользователя."""
    words = list((fetcher.scope.get("terms") or {}).values()) if fetcher.scope.get("sphere") else []
    if fetcher.scope.get("text"):
        words.append(fetcher.scope["text"])
    return [w.lower() for w in words if w]


def collect_trials(query: str, fetcher, limit: int):
    """query непустой — прямой поиск; пустой — лента свежих с локальным отбором по словам прогона."""
    q = (query or "").strip()
    if q:
        total, rows, list_ref = _collect_rows(fetcher, q, max(limit, PAGE_SIZE))
        fetcher.seen = total if total is not None else len(rows)
    else:
        _, latest, list_ref = _collect_rows(fetcher, "", LATEST_DEPTH)
        fetcher.seen = len(latest)
        rows = [row for row in latest if _matches(row, _keywords(fetcher))]
    details = fetcher.scope.get("details", True)
    for row in rows:
        detail, detail_ref = None, None
        if details:
            card = fetcher.get(DETAIL_URL + row["id"], suffix=".html")
            if card.status == 200:
                detail = parse_detail(card.text)
                detail_ref = card.raw_path
            else:
                fetcher.note(f"jRCT: карточка {row['id']} — HTTP {card.status}, запись из списка")
        record = _build(row["id"], row, detail)
        record.source = fetcher.source_id
        record.record_type = "trial"
        record.raw_ref = detail_ref or list_ref
        yield record
