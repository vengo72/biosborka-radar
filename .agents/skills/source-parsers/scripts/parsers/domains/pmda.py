"""PMDA — английский список одобренных препаратов (List of Approved Drugs).

Проверено 26.11.2026: накопительный PDF «April 2004 to February 2026»
(https://www.pmda.go.jp/files/000281190.pdf, 3.2 МБ, 207 страниц) скачивается
одним запросом. Страницы по месяцам: «New Drugs Approved in <Month>», таблица с
колонками Review Category, Approval Date, No., Brand Name (Applicant Company),
New Approval/Partial Change, Active Ingredient, Notes — разбирается pdfplumber.
Японский поисковик iyakuSearch рендерится только JS — не используется.

Отбор: сфера онкологии — по категории «Oncology drugs» и онкологическим словам;
другая сфера или запрос пользователя — подстрока в названии, веществе и примечании;
иначе — всё. Найденное сортируется по дате одобрения (свежие сверху), срез
обрезается лимитом ядра.

Известные потери: строки-продолжения без даты не разбираются; несколько брендов
в одной строке попадают в одну запись с составным полем события.
"""

from __future__ import annotations

import io
import re

import pdfplumber

from ..contract import Record

PDF_URL = "https://www.pmda.go.jp/files/000281190.pdf"
LIST_URL = "https://www.pmda.go.jp/english/review-services/reviews/approved-information/drugs/0002.html"

MONTHS = {m: i for i, m in enumerate(
    ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1)}

ONCOLOGY_WORDS = ("oncology", "cancer", "carcinoma", "tumor", "tumour", "lymphoma",
                  "leukemia", "leukaemia", "melanoma", "sarcoma")


def parse_date(value: str) -> str | None:
    m = re.search(r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\.?\s+(\d{1,2}),\s*(\d{4})", value or "")
    if not m:
        return None
    mon, day, year = m.groups()
    return f"{year}-{MONTHS[mon]:02d}-{int(day):02d}"


def _clean(value: str | None) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def parse_table(table) -> list[dict]:
    """Строки таблицы страницы с датой одобрения и названием."""
    rows = []
    for row in table:
        if len(row) < 6:
            continue
        approval_day = parse_date(row[1] or "")
        brand = _clean(row[3])
        if not approval_day or not brand or _clean(row[1]).lower().startswith("approval date"):
            continue
        rows.append({
            "category": _clean(row[0]), "date": approval_day, "no": _clean(row[2]),
            "brand": brand, "event": _clean(row[4]), "ingredient": _clean(row[5]),
            "notes": _clean(row[6]) if len(row) > 6 else "",
        })
    return rows


def select(rows: list[dict], query: str, scope: dict) -> list[dict]:
    if scope.get("sphere") == "oncology" and not scope.get("text"):
        words = ONCOLOGY_WORDS
        return [r for r in rows if r["category"].lower() == "oncology drugs"
                or any(w in f"{r['brand']} {r['ingredient']} {r['notes']}".lower() for w in words)]
    word = (scope.get("text") or query or "").strip().lower()
    if not word:
        return rows
    return [r for r in rows if word in f"{r['brand']} {r['ingredient']} {r['notes']}".lower()]


def to_record(row: dict, index: int) -> Record:
    m = re.match(r"^(.*?)\s*\(([^)]+)\)$", row["brand"])
    brand, company = (m.group(1), m.group(2)) if m else (row["brand"], None)
    return Record(
        record_id=f"pmda_{row['date']}_{row['no'] or index}",
        url=LIST_URL,
        title=brand,
        org=company,
        dates={"approval": row["date"]},
        extra={
            "review_category": row["category"],
            "event": row["event"] or None,
            "active_ingredient": row["ingredient"] or None,
            "notes": row["notes"] or None,
        },
    )


def collect_approvals(query: str, fetcher, limit: int):
    pdf_bytes = fetcher.get_file(PDF_URL, suffix=".pdf").content
    if not pdf_bytes.startswith(b"%PDF"):
        raise RuntimeError(f"PMDA: ответ не является PDF ({len(pdf_bytes)} байт)")
    rows: list[dict] = []
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for page in pdf.pages:
            for table in page.extract_tables() or []:
                rows.extend(parse_table(table))
    if not rows:
        raise RuntimeError("PMDA: в PDF не найдено ни одной строки таблицы — разметка могла измениться")
    found = select(rows, query, fetcher.scope)
    found.sort(key=lambda r: r["date"], reverse=True)
    fetcher.seen = len(found)
    month_counter: dict[str, int] = {}
    for row in found:
        month = row["date"][:7]
        month_counter[month] = month_counter.get(month, 0) + 1
        record = to_record(row, month_counter[month])
        record.source = fetcher.source_id
        record.record_type = "approval"
        record.raw_ref = fetcher.last_raw_ref
        yield record
