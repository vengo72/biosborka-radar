"""MHLW — список лекарств в прейскуранте (薬価基準収載品目リスト).

Проверено 26.11.2026: индексная страница публикует ежемесячные Excel+PDF
(13.11.2026 — tp20261113-01_01.xlsx, 7088 строк). Файл качается только
Range-чанками (сервер обрывает соединение после ~16 КБ) — Fetcher.get_chunked.
Столбцы: 0=区分, 1=код препарата (YJ), 2=成分名 (действующее вещество), 3=規格,
7=品名 (название), 8=производитель, 12=薬価 (цена, JPY).

Отбор:
- сфера — по первым трём цифрам кода (SPHERE_PREFIXES);
- запрос пользователя — подстрока в названии или действующем веществе
  (файл на японском языке: латиница найдёт только те названия, что записаны латиницей);
- иначе — query как список префиксов через запятую.

Это накопительный прейскурант, а не лента новинок: новое видно в разнице срезов.
Показаний в файле нет.
"""

from __future__ import annotations

import io
import re
from datetime import datetime
from urllib.parse import urljoin

from lxml import html
from openpyxl import load_workbook

from ..contract import Record

INDEX_URL = "https://www.mhlw.go.jp/topics/2026/04/tp20260401-01.html"
BASE_URL = "https://www.mhlw.go.jp/"
DEFAULT_QUERY = "421,422,424,429"

COL = {"category": 0, "code": 1, "ingredient": 2, "spec": 3, "name": 7, "maker": 8, "price": 12}

# Сферы → первые три цифры кода. ПРЕДПОЛОЖЕНИЕ: сопоставлено по составу групп
# в файле от 13.11.2026 (действующие вещества в каждой группе), а не по официальному
# справочнику классификации 薬効分類. Перед опорой на группу сверьте её состав.
SPHERE_PREFIXES = {
    "oncology": ("421", "422", "424", "429"),
    "cardiology": ("211", "212", "213", "214", "216", "217", "218", "219"),
    "neurology": ("112", "113", "114", "116", "119", "123", "124", "129", "133"),
    "psychiatry": ("117",),
    "endocrinology": ("243", "244", "245", "246", "247", "248", "249", "394", "396"),
    "respiratory": ("222", "223", "224", "225", "229", "449"),
    "gastroenterology": ("231", "232", "233", "234", "235", "236", "239"),
    "rheumatology": ("391", "392", "394", "399"),
    "infectious": ("611", "612", "613", "614", "615", "616", "617", "619",
                   "621", "622", "623", "624", "625", "629", "641", "642"),
    "nephrology": ("241", "259"),
}


def latest_xlsx(index_url: str, fetcher) -> tuple[str, str]:
    """Самый свежий .xlsx в индексной странице: (url, дата файла из имени)."""
    page = fetcher.get(index_url, suffix=".html")
    if page.status != 200:
        raise RuntimeError(f"индекс MHLW: HTTP {page.status}")
    doc = html.fromstring(page.text)
    best: tuple[str, str] | None = None
    for link in doc.xpath('//a[contains(@href,".xlsx")]'):
        url = urljoin(BASE_URL, link.get("href") or "")
        m = re.search(r"tp(\d{8})-\d+[^/]*\.xlsx", url)
        if m:
            day = datetime.strptime(m.group(1), "%Y%m%d").date().isoformat()
            if best is None or day > best[1]:
                best = (url, day)
    if best is None:
        raise RuntimeError(f"в индексной странице MHLW нет ссылок на .xlsx: {index_url}")
    return best


def _num(value) -> float | None:
    try:
        return float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def select_prefixes(query: str, scope: dict) -> tuple[str, ...] | None:
    """Префиксы кода для отбора; None — отбора по коду нет (ищем по слову)."""
    if scope.get("sphere") and scope["sphere"] in SPHERE_PREFIXES and not scope.get("text"):
        return SPHERE_PREFIXES[scope["sphere"]]
    if scope.get("text"):
        return None
    return tuple(p.strip() for p in query.split(",") if p.strip()) or None


def collect_price_list(query: str, fetcher, limit: int):
    """query — префиксы кода через запятую либо URL индексной страницы (если начинается с http)."""
    query = (query or "").strip()
    index_url = query if query.startswith("http") else INDEX_URL
    prefixes = None if query.startswith("http") else select_prefixes(query, fetcher.scope)
    word = (fetcher.scope.get("text") or "").lower()
    file_url, file_day = latest_xlsx(index_url, fetcher)
    fetcher.note(f"MHLW: файл прейскуранта {file_url.rsplit('/', 1)[-1]} от {file_day}")

    data = fetcher.get_file(file_url, suffix=".xlsx", chunked=True).content
    workbook = load_workbook(io.BytesIO(data), read_only=True)
    ws = workbook[workbook.sheetnames[0]]
    found: list[Record] = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        code = str(row[COL["code"]] or "").strip()
        if len(code) < 3:
            continue
        name = str(row[COL["name"]] or "").strip()
        ingredient = str(row[COL["ingredient"]] or "").strip()
        if prefixes:
            if not code.startswith(prefixes):
                continue
        elif word and word not in f"{name} {ingredient} {code}".lower():
            continue
        found.append(Record(
            record_id=code,
            url=index_url,
            title=name or code,
            org=str(row[COL["maker"]] or "").strip() or None,
            dates={"price_listed": file_day},
            raw_ref=fetcher.last_raw_ref,
            extra={
                "ingredient": ingredient or None,
                "spec": str(row[COL["spec"]] or "").strip() or None,
                "form_category": str(row[COL["category"]] or "").strip() or None,
                "price_jpy": _num(row[COL["price"]]),
                "event": "yakka_price_list",
                "list_file": file_url.rsplit("/", 1)[-1],
            },
        ))
    fetcher.seen = len(found)
    for record in found:
        record.source = fetcher.source_id
        record.record_type = "approval"
        yield record
