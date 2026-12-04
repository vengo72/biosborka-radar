"""Роспатент — «Поисковая платформа» (searchplatform.rospatent.gov.ru).

Проверено 26.11.2026: API жив, без ключа отвечает 401 Authorization error.
Endpoint: POST /patsearch/v0.2/search, тело {"q": "<запрос>"}.
Ключ выпускается в ЛК после регистрации; документация — PDF на
https://online.rospatent.gov.ru/open-data/open-api. Лимиты free tier не
подтверждены — уточнить при регистрации.

НЕ ПОДТВЕРЖДЕНО (нет ключа на момент написания): точное имя заголовка
авторизации и структура ответа. Адаптер перебирает два распространённых
варианта заголовка (X-API-KEY, Authorization: Bearer) и запоминает рабочий
в notes.txt; парсинг ответа — по наиболее вероятным полям, при расхождении
запись контракта попадёт в журнал ошибок, а не потеряется.
"""

from __future__ import annotations

import json
import os

from ..contract import Record

SEARCH_URL = "https://searchplatform.rospatent.gov.ru/patsearch/v0.2/search"

AUTH_HEADERS = ("X-API-KEY", "Authorization")


def _require_key() -> str:
    key = os.environ.get("ROSPATENT_API_KEY", "").strip()
    if not key:
        raise RuntimeError(
            "нет ключа Роспатента: зарегистрируйтесь на searchplatform.rospatent.gov.ru, "
            "выпустите ключ и положите в .env как ROSPATENT_API_KEY (см. .env.example)"
        )
    return key


def _iter_candidates(payload: object):
    """Итерирует патентные записи из наиболее вероятных структур ответа."""
    if isinstance(payload, dict):
        for key in ("results", "docs", "items", "hits", "data"):
            value = payload.get(key)
            if isinstance(value, list):
                if not all(isinstance(item, dict) for item in value):
                    raise RuntimeError("Роспатент вернул элементы неожиданного формата")
                yield from value
                return
    elif isinstance(payload, list) and all(isinstance(item, dict) for item in payload):
        yield from payload
        return
    raise RuntimeError("В ответе Роспатента не удалось распознать массив результатов")


def _first(doc: dict, *keys: str):
    for key in keys:
        value = doc.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, dict):
            for sub in ("name", "value", "ru", "text"):
                v = value.get(sub)
                if isinstance(v, str) and v.strip():
                    return v.strip()
        if isinstance(value, list) and value:
            first = value[0]
            if isinstance(first, str) and first.strip():
                return first.strip()
            if isinstance(first, dict):
                for sub in ("name", "value", "ru"):
                    v = first.get(sub)
                    if isinstance(v, str) and v.strip():
                        return v.strip()
    return None


def collect_patents(query: str, fetcher, limit: int):
    """Запрос = название молекулы или ключевые слова патентного поиска."""
    key = _require_key()
    tried = []
    for header_name in AUTH_HEADERS:
        headers = {header_name: f"Bearer {key}" if header_name == "Authorization" else key}
        response = fetcher.post(SEARCH_URL, json_body={"q": query, "limit": min(limit, 100)},
                                headers=headers, suffix=".json")
        tried.append(f"{header_name}={response.status}")
        if response.status == 200:
            fetcher.note(f"Роспатент: рабочий заголовок авторизации — {header_name}")
            break
    else:
        raise RuntimeError(f"Роспатент отклонил ключ (401/ошибка) для всех вариантов заголовка: {tried}")

    try:
        payload = response.json()
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Роспатент вернул не JSON: {exc}") from exc

    documents = list(_iter_candidates(payload))
    counts = [payload.get(name) for name in ("total", "totalCount", "count")] if isinstance(payload, dict) else []
    fetcher.seen = max([len(documents), *(value for value in counts if type(value) is int)])
    for doc in documents[:limit]:
        patent_id = _first(doc, "id", "documentId", "patentNumber", "number") or ""
        url = _first(doc, "url", "link", "href") or (
            f"https://searchplatform.rospatent.gov.ru/search?q={query}"
        )
        title = _first(doc, "title", "name", "inventionTitle") or patent_id
        holder = _first(doc, "owner", "assignee", "applicant", "holder", "patentHolder")
        dates = {}
        for name, *keys in (
            ("application", "applicationDate", "filingDate", "dateApplic"),
            ("publication", "publicationDate", "datePublication"),
            ("grant", "grantDate", "dateGrant", "registrationDate"),
        ):
            for k in keys:
                v = doc.get(k)
                if isinstance(v, str) and len(v) >= 10 and v[4:5] == "-":
                    dates[name] = v[:10]
                    break
        status = _first(doc, "status", "patentStatus", "legalStatus")
        yield Record(
            source=fetcher.source_id,
            record_type="patent",
            record_id=patent_id,
            url=url,
            title=title,
            org=holder,
            dates=dates,
            raw_ref=response.raw_path,
            extra={"status": status, "territory": "RU", "query": query},
        )
