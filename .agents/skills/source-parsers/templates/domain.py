"""Шаблон адаптера нового домена.

Скопируйте в scripts/parsers/domains/<домен>.py. Порядок добавления — в SKILL.md,
раздел «Как добавить домен». Документируйте в шапке способ доступа, дату проверки
и известные ограничения.
"""

from __future__ import annotations

from ..contract import Record

BASE = "https://example.org"
SEARCH_URL = BASE + "/search"
DEFAULT_QUERY = ""


def parse_page(page_html: str) -> list[dict]:
    """Разбор одного ответа в список словарей с полями записи."""
    raise NotImplementedError


def to_record(item: dict) -> Record:
    """Словарь из parse_page → запись контракта."""
    return Record(
        record_id=item["id"],
        url=BASE + "/items/" + item["id"],
        title=item["title"],
        org=item.get("org"),
        indication=item.get("indication"),
        dates=item.get("dates", {}),      # только YYYY-MM-DD; не разобралась — не добавляйте
        extra={},                         # остальное специфичное
    )


def collect(query: str, fetcher, limit: int):
    """Один запрос к одному домену. query — строка поиска; scope прогона — в fetcher.scope."""
    q = (query or "").strip() or DEFAULT_QUERY
    response = fetcher.get(SEARCH_URL, params={"q": q}, suffix=".json")
    if response.status != 200:
        raise RuntimeError(f"поиск: HTTP {response.status}")
    items = parse_page(response.text)
    if not items:
        # Пустой ответ и неопознанная разметка выглядят одинаково. Если ответ непустой,
        # а структура не найдена — это изменение сайта, а не «ничего не найдено».
        raise RuntimeError("в ответе нет ожидаемой структуры — разметка могла измениться")
    fetcher.seen = len(items)  # сколько элементов сайт отдал по запросу
    for item in items:
        record = to_record(item)
        record.source = fetcher.source_id      # ядро подставит само, но адаптеру виднее
        record.record_type = "trial"           # trial / approval / patent / guideline / statistics / purchase
        record.raw_ref = response.raw_path     # сырой ответ, из которого взята запись
        yield record
