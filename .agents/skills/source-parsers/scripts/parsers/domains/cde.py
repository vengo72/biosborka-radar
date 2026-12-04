"""CDE — 化学药品目录集, каталог зарегистрированных химических лекарственных препаратов
(Центр оценки лекарственных средств Китая, www.cde.org.cn/hymlj). Китайский аналог
«Оранжевой книги»: препараты, одобренные по действующей классификации регистрации.

Доступ (проверено 26.11.2026). Сайт закрыт антиботом RiverSecurity для прямых запросов,
настоящий браузер проходит. Работает схема «браузер доставляет сырьё, скрипт разбирает»:
сценарий browser/cn_cde.deliver.js сохраняет JSON-ответы, этот адаптер их читает.

Что выяснено про сайт (запросы, которые делает сама страница):
- список: POST /hymlj/getList, форма (pageNum, pageSize, ypmc — название, hxcf — действующее
  вещество, sccs — производитель, pzwh — номер, ssxkzcyr — владелец, pzrq1/pzrq2 — даты
  одобрения, jx, gg, sllb, cbzj, classId) → JSON data.records[], total, pages;
- карточка: POST /hymlj/getInfoById (idCode) → JSON data — английское название, действующее
  вещество, номер заявки, способ применения, статус продаж, категория.

Без слова поиска сайт отдаёт первые записи списка; наблюдавшиеся первые строки имели самые
поздние даты одобрения. Пагинация в сценарии не реализована: охват — одна страница.
Личных данных в каталоге нет — только препараты и компании.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from ..contract import Record

SITE = "https://www.cde.org.cn"
DETAIL_URL = SITE + "/hymlj/detailPage/"
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def parse_list(text: str) -> tuple[int | None, list[dict]]:
    """Ответ списка: всего записей по запросу и записи страницы."""
    payload = json.loads(text)
    if payload.get("code") != 200 or not isinstance(payload.get("data"), dict):
        raise RuntimeError(f"каталог CDE ответил ошибкой: code={payload.get('code')} msg={payload.get('msg')}")
    data = payload["data"]
    records = [r for r in data.get("records") or [] if isinstance(r, dict) and r.get("pzwh")]
    return data.get("total"), records


def parse_card(text: str) -> dict | None:
    payload = json.loads(text)
    if payload.get("code") != 200 or not isinstance(payload.get("data"), dict):
        return None
    return payload["data"]


def build_record(item: dict, card: dict | None, raw_ref: str | None) -> Record:
    card = card or {}
    dates = {}
    approval = card.get("scpzrq") or item.get("scpzrq") or ""
    if ISO_DATE.fullmatch(approval):
        dates["approval"] = approval
    return Record(
        record_id=item.get("pzwh") or card.get("pzwh") or item.get("idCode"),
        url=DETAIL_URL + (item.get("idCode") or card.get("idCode") or ""),
        title=card.get("ypmc") or item.get("ypmc") or item.get("pzwh"),
        org=card.get("ssxkzcyr") or item.get("ssxkzcyr") or None,
        dates=dates,
        raw_ref=raw_ref,
        extra={
            "name_en": card.get("ypmcen"),
            "ingredient": card.get("hxcf"),
            "application_no": card.get("slh"),
            "dosage_form": card.get("jx") or item.get("jx"),
            "route": card.get("gytj"),
            "strength": card.get("gg") or item.get("gg"),
            "reference_drug": card.get("cbzj") or item.get("cbzj"),
            "manufacturer": card.get("sccs") or item.get("sccs"),
            "market_status": card.get("ssxszt"),
            "category": card.get("sllb"),
            "catalog": "化学药品目录集",
        },
    )


def collect_delivered(query: str, fetcher, limit: int):
    """Разбирает сырьё из каталога scope['from_dir']: list.json и detail_<idCode>.json."""
    source_dir = Path(fetcher.scope.get("from_dir") or "")
    list_path = source_dir / "list.json"
    if not list_path.exists():
        raise RuntimeError(f"в {source_dir} нет list.json — доставьте сырьё сценарием browser/cn_cde.deliver.js")
    list_text = list_path.read_text(encoding="utf-8")
    total, items = parse_list(list_text)
    if not items:
        raise RuntimeError("в доставленном списке CDE нет записей — по запросу ничего не найдено или изменился формат")
    list_ref = fetcher.save_raw(list_text.encode("utf-8"), ".json")
    fetcher.seen = total if total is not None else len(items)

    with_cards, without = [], []
    for item in items:
        card_path = source_dir / f"detail_{item.get('idCode')}.json"
        card = parse_card(card_path.read_text(encoding="utf-8")) if card_path.exists() else None
        if card:
            raw_ref = fetcher.save_raw(card_path.read_bytes(), ".json")
            with_cards.append(build_record(item, card, raw_ref))
        else:
            without.append(build_record(item, None, list_ref))
    chosen = with_cards or without  # с карточкой запись полная: английское название, ингредиент, статус продаж
    fetcher.note(f"на странице {len(items)} записей, всего по запросу {total if total is not None else 'неизвестно'}; "
                 f"карточки доставлены для {len(with_cards)}")
    for record in chosen:
        record.source = fetcher.source_id
        record.record_type = "approval"
        yield record
