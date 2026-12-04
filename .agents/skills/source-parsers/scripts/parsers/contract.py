"""Единый контракт записи радара.

Каждый адаптер возвращает поток записей Record; ядро проверяет запись и пишет её
в срез (JSONL). Обязательны идентификатор, ссылка, название, источник и тип;
специфичное для сайта уходит в extra. Форма записи — общий интерфейс с напарником
по источникам США: менять только по согласованию.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

# Типы записей: что бывает в реестрах
RECORD_TYPES = (
    "trial",       # клиническое исследование
    "approval",    # регистрационное событие (одобрение, регистрация, прейскурант)
    "patent",      # патентная запись
    "guideline",   # клиническая рекомендация
    "statistics",  # статистическая запись (заболеваемость и т.п.)
    "purchase",    # закупка/контракт
)


@dataclass
class Record:
    record_id: str              # идентификатор записи в источнике
    url: str                    # человекочитаемая ссылка на запись
    title: str                  # название (исследование, препарат, патент)
    source: str = ""            # id источника из реестра, например jp_jrct; ставит адаптер
    record_type: str = ""       # один из RECORD_TYPES; ставит адаптер
    org: str | None = None      # спонсор, компания, правообладатель
    indication: str | None = None  # показание, заболевание
    dates: dict[str, str] = field(default_factory=dict)  # {"approval": "2026-05-01", …} в YYYY-MM-DD
    collected_at: str = ""      # ISO8601 UTC, ставит ядро
    raw_ref: str | None = None  # путь к сырому ответу внутри каталога среза
    extra: dict[str, Any] = field(default_factory=dict)  # остальное специфичное

    def validate(self) -> list[str]:
        """Возвращает список проблем контракта; пустой список — запись валидна."""
        problems: list[str] = []
        if not self.source:
            problems.append("пустой source")
        if not self.record_id:
            problems.append("пустой record_id")
        if not self.url or not self.url.startswith(("http://", "https://")):
            problems.append("некорректный url")
        if not self.title:
            problems.append("пустой title")
        if self.record_type not in RECORD_TYPES:
            problems.append(f"неизвестный record_type: {self.record_type!r}")
        for name, value in self.dates.items():
            if not (isinstance(value, str) and len(value) == 10 and value[4] == "-" and value[7] == "-"):
                problems.append(f"дата {name} не в формате YYYY-MM-DD: {value!r}")
        return problems

    def finalize(self) -> "Record":
        """Дозаполняет collected_at и возвращает готовую к записи запись."""
        if not self.collected_at:
            self.collected_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        return self

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)
