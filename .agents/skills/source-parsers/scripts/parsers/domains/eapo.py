"""ЕАПВ — реестр евразийских патентов на изобретения (www.eapo.org/pubservices/info).

Доступ (проверено 01.12.2026): открытое приложение отдаёт JSON напрямую, без ключа, антибота
и капчи — браузер не нужен. Адреса найдены в бандлах самого приложения (chunk-messages):
  поиск   POST /pubservices/prod/inventions/patents/search
          тело {"criterias": [{"field": "title", "value": "<слово>", "operator": "LIKE"},
                              {"field": "patentDate", "value": "YYYY-MM-DD", "operator": "AFTER"}],
                "pageSize": N, "page": 0, "sorted": ""}
          → страница Spring: content[], totalElements, totalPages;
  карточка GET /pubservices/prod/inventions/patents/?patentNumber=<номер> — МПК-классы, действие
          патента по странам (currentMaintenance), приоритет, срок действия.

Что выяснено про поиск: поле title с оператором LIKE ищет подстроку в названии (русском и латинском);
поля common, titleIP, applicantOwner бэкенд молча игнорирует и отдаёт весь реестр (79 103 записи),
поэтому в адаптере только title. Порядок выдачи задаёт сервер и он не по дате: в начале идут записи
без даты публикации. Для недельного окна дата публикации отбирается на сайте критерием
patentDate AFTER (значение только в ISO-формате YYYY-MM-DD; с точками сервер отвечает 500).
Параметр sorted с именем поля сервер не принимает (500) — не передаётся.

В реестре, кроме евразийских патентов (region EA, номер 054842), встречаются российские
национальные (region RU, номер 2643515): у них нет карточки (404) и МПК-класса, запись строится
по строке выдачи. Это не полный реестр патентов РФ.

Белая колонка полей: номер патента и заявки, название, заявители и патентообладатели, даты,
классы, статус. Изобретатели, патентные поверенные и адреса в запись не берутся.
"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta

from ..contract import Record

SITE = "https://www.eapo.org"
API = SITE + "/pubservices/prod"
SEARCH_URL = API + "/inventions/patents/search"
CARD_URL = API + "/inventions/patents/"
INFO_URL = SITE + "/pubservices/info"
DEFAULT_QUERY = "абиратерон"
MAX_PAGE_SIZE = 100
INVENTION_TYPE = "InventionPatentCase"
DOT_DATE = re.compile(r"(\d{4})\.(\d{2})\.(\d{2})")


def _iso(value: object) -> str | None:
    m = DOT_DATE.fullmatch(str(value or "").strip())
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None


def _names(party_list: object) -> list[str]:
    """Названия сторон патента (заявители, патентообладатели) — без адресов и идентификаторов."""
    names = []
    for party in party_list or []:
        if isinstance(party, dict):
            name = (party.get("nameRu") or party.get("nameLat") or "").strip()
            if name:
                names.append(name)
    return list(dict.fromkeys(names))


# --- поиск ---

def search_criteria(query: str, window_start: str | None) -> list[dict]:
    """Критерии поиска: название содержит запрос; для недельного окна — публикация не раньше окна."""
    criteria = [{"field": "title", "value": query, "operator": "LIKE"}]
    if window_start:
        # AFTER на сервере строгий: берём день раньше начала окна, лишнее отсеет ядро
        day = date.fromisoformat(window_start) - timedelta(days=1)
        criteria.append({"field": "patentDate", "value": day.isoformat(), "operator": "AFTER"})
    return criteria


def parse_search(text: str) -> tuple[int, list[dict]]:
    """Ответ поиска: всего записей по запросу и записи страницы."""
    payload = json.loads(text)
    if not isinstance(payload, dict) or not isinstance(payload.get("content"), list):
        raise RuntimeError("ответ поиска ЕАПВ без content — изменился формат API")
    items = [item for item in payload["content"] if isinstance(item, dict)]
    total = payload.get("totalElements")
    return (total if isinstance(total, int) else len(items)), items


def item_summary(item: dict) -> dict:
    """Строка выдачи в словарь полей записи."""
    patent = str(item.get("patentNumberI11") or "").strip() or None
    application = str(item.get("applicationNumberI21") or "").strip() or None
    if not patent and not application:
        raise RuntimeError("у записи ЕАПВ нет ни номера патента, ни номера заявки — разметка могла измениться")
    dates = {}
    for name, key in (("application", "applicationDateI22"), ("publication", "publicationDate"),
                      ("grant", "patentRegistrationDate")):
        value = _iso(item.get(key))
        if value:
            dates[name] = value
    return {
        "patent": patent, "application": application, "territory": item.get("region") or None,
        "title": (item.get("titleRuI54") or item.get("titleLatI54") or item.get("title") or "").strip() or None,
        "title_en": (item.get("titleLatI54") or "").strip() or None,
        "applicants": _names(item.get("currentApplicantsI71")), "owners": _names(item.get("currentOwnersI73")),
        "status": (item.get("status") or "").strip() or None, "dates": dates,
    }


def record_url(patent: str | None, application: str | None) -> str:
    """Ссылка, которой само приложение ведёт на реестровую карточку; для заявки без патента — на публикации."""
    if patent:
        return f"{INFO_URL}/registry/inventions/patents/{patent}?ipType={INVENTION_TYPE}"
    return f"{INFO_URL}/publications/{application}"


# --- карточка ---

def parse_card(text: str) -> dict:
    """Карточка патента: МПК-классы, действие по странам, приоритет, срок действия."""
    payload = json.loads(text)
    if not isinstance(payload, dict) or not (payload.get("patentNumberI11") or payload.get("applicationNumberI21")):
        raise RuntimeError("карточка ЕАПВ без номера патента и заявки — разметка могла измениться")
    maintenance = payload.get("currentMaintenance") or {}
    russia = maintenance.get("RU") if isinstance(maintenance, dict) else None
    priorities = payload.get("priorities") or []
    return {
        "patent": str(payload.get("patentNumberI11") or "").strip() or None,
        "application": str(payload.get("applicationNumberI21") or "").strip() or None,
        "ipc": [str(c.get("ipcClass")).strip() for c in payload.get("ipcsI51") or [] if isinstance(c, dict) and c.get("ipcClass")],
        "status_ru": (russia or {}).get("status") if isinstance(russia, dict) else None,
        "validity_end": _iso(payload.get("expiredDate")),
        "priority_date": _iso(priorities[0].get("priorityDateI32")) if priorities and isinstance(priorities[0], dict) else None,
    }


def card_matches(card: dict, summary: dict) -> bool:
    """Карточка относится к той же записи, что строка выдачи (сверка по номеру патента или заявки)."""
    return (card["patent"] and card["patent"] == summary["patent"]) or (card["application"] and card["application"] == summary["application"])


# --- запись ---

def build_record(summary: dict, card: dict | None, raw_ref: str | None) -> Record:
    card = card or {}
    dates = dict(summary["dates"])
    if card.get("validity_end"):
        dates["validity_end"] = card["validity_end"]  # плановый срок — событием не считается
    if card.get("priority_date"):
        dates["priority"] = card["priority_date"]
    parties = summary["applicants"] or summary["owners"]
    return Record(
        record_id=summary["patent"] or f"Заявка {summary['application']}",
        url=record_url(summary["patent"], summary["application"]),
        title=summary["title"] or summary["patent"] or summary["application"],
        org="; ".join(parties) or None,
        dates=dates,
        raw_ref=raw_ref,
        extra={
            "patent_no": summary["patent"],
            "application_no": summary["application"],
            "title_en": summary["title_en"],
            "territory": summary["territory"],
            "applicants": summary["applicants"] or None,
            "owners": summary["owners"] or None,
            "ipc": card.get("ipc") or None,
            "status": summary["status"],
            "status_ru": card.get("status_ru"),
        },
    )


# --- сбор ---

def collect(query: str, fetcher, limit: int):
    """Запрос — слово или фраза из названия изобретения (МНН, механизм, болезнь). Страница выдачи
    отдаётся целиком; карточки — первым `limit` записям с номером патента."""
    q = (query or "").strip() or DEFAULT_QUERY
    page_size = min(max(limit, 10), MAX_PAGE_SIZE)
    window_start = fetcher.scope.get("window_start")  # ставит ядро: начало недельного окна или None
    response = fetcher.post(SEARCH_URL, json_body={"criterias": search_criteria(q, window_start), "pageSize": page_size,
                                                   "page": 0, "sorted": ""},
                            headers={"Accept": "application/json"}, suffix=".json")
    if response.status != 200:
        raise RuntimeError(f"поиск ЕАПВ: HTTP {response.status}")
    if window_start:
        fetcher.site_window = True  # неделю отфильтровал сайт: пустая выдача — «за неделю новых нет»
    total, items = parse_search(response.text)
    fetcher.seen = total
    if not items:
        fetcher.note(f"по запросу {q!r} в реестре ЕАПВ ничего не найдено" + (" за недельное окно" if window_start else ""))
        return
    if window_start:
        fetcher.note(f"на сайте отобраны публикации после {window_start}; всего {total}, получено {len(items)}")

    records, cards, skipped = [], 0, 0
    for index, item in enumerate(items):
        summary = item_summary(item)
        card, raw_ref = None, response.raw_path
        if summary["patent"] and fetcher.scope.get("details", True) and index < limit:
            detail = fetcher.get(CARD_URL, params={"patentNumber": summary["patent"]},
                                 headers={"Accept": "application/json"}, suffix=".json")
            if detail.status == 200:
                card = parse_card(detail.text)
                if not card_matches(card, summary):
                    raise RuntimeError(f"карточка ЕАПВ {summary['patent']} принадлежит другой записи — изменился формат API")
                raw_ref = detail.raw_path
                cards += 1
            elif detail.status == 404:
                skipped += 1  # национальный патент РФ без реестровой карточки — запись по строке выдачи
            else:
                raise RuntimeError(f"карточка ЕАПВ {summary['patent']}: HTTP {detail.status}")
        records.append(build_record(summary, card, raw_ref))
    fetcher.note(f"всего по запросу {total}; на странице {len(items)}; карточки разобраны: {cards}"
                 + (f"; без карточки (национальные патенты РФ): {skipped}" if skipped else ""))
    for record in records:
        record.source = fetcher.source_id
        record.record_type = "patent"
        yield record
