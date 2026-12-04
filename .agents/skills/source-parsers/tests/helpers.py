"""Помощники тестов радара: фикстуры и подменщик сети.

Скрипты скилла подключаются через sys.path, поэтому тесты запускаются из любого места:
  python -m pytest .agents/skills/source-parsers/tests -q

Фикстуры — сокращённые копии реальных ответов источников, снятые 26–27.11.2026,
без личных данных. Даты в фикстурах со временем стареют: тесты, которые проходят
через ядро с недельным окном, отключают окно ключом window_days=0 / --window 0,
а для проверки самого окна берут динамические даты (days_ago).
"""

from __future__ import annotations

import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def days_ago(n: int) -> str:
    """Дата на n дней раньше сегодняшней в YYYY-MM-DD — для проверок недельного окна."""
    return (date.today() - timedelta(days=n)).isoformat()


def this_week_ago(n: int) -> str:
    """Дата на n дней раньше сегодняшней, но не раньше понедельника текущей недели.

    Для записей, которые должны попасть в накопитель недели (add_to_week): он берёт только
    события текущей календарной недели, поэтому days_ago(1) в понедельник и days_ago(2)
    во вторник дают дату прошлой недели — тест падал в начале недели.
    """
    today = date.today()
    monday = today - timedelta(days=today.weekday())
    return max(today - timedelta(days=n), monday).isoformat()


class FakeResponse:
    def __init__(self, status=200, text="", content=b"", raw_path=None):
        self.status = status
        self.text = text
        self.content = content
        self.raw_path = raw_path


class FakeFetcher:
    """Подменяет Fetcher: сырые ответы задаёт тест, любой запрос к сети — ошибка теста."""

    def __init__(self) -> None:
        self.raw_counter = 0
        self.notes: list[str] = []
        self.source_id = ""
        self.last_raw_ref: str | None = None
        self.scope: dict = {}
        self.seen: int | None = None
        self.responses: list = []
        self.timeout = 30.0
        from parsers.store import RawStore
        self._store = RawStore(Path(tempfile.mkdtemp(prefix="radar-store-")))

    @property
    def store(self):
        """Склад сырых ответов; тест кэша подменяет его общим для двух прогонов."""
        return self._store

    @store.setter
    def store(self, value) -> None:
        self._store = value

    def save_raw(self, content: bytes, suffix: str) -> str:
        """Как настоящий: кладёт содержимое на склад и возвращает ссылку на него."""
        self.raw_counter += 1
        self.last_raw_ref = self.store.put(content, suffix)
        return self.last_raw_ref

    def note(self, text: str) -> None:
        self.notes.append(text.rstrip())

    def _no_network(self, *args, **kwargs):
        raise AssertionError("в тесте радара сеть не используется")

    get = post = get_chunked = _no_network

    def get_file(self, url, *, suffix, chunked=False):  # как настоящий: качает, но без склада
        return self.get_chunked(url, suffix=suffix) if chunked else self.get(url, suffix=suffix)


def scripted_fetcher(responses: list[FakeResponse]) -> FakeFetcher:
    """FakeFetcher, который по очереди выдаёт заготовленные ответы на get/post."""
    fetcher = FakeFetcher()
    queue = list(responses)

    def next_response(url, *args, suffix=".bin", **kwargs):
        response = queue.pop(0)
        if not response.content and response.text:  # как в настоящем ответе: content — те же байты
            response.content = response.text.encode("utf-8")
        response.raw_path = fetcher.save_raw(response.content, suffix)  # и он уходит на склад
        fetcher.responses.append({"status": response.status, "bytes": len(response.content),
                                  "raw": response.raw_path, "url": url, "sec": 0.0})
        return response

    fetcher.get = next_response
    fetcher.post = next_response
    return fetcher


def make_record(**overrides):
    from parsers.contract import Record

    base = dict(source="t", record_type="trial", record_id="T-1",
                url="https://example.org/t/1", title="Исследование", org="Спонсор",
                dates={"registration": days_ago(0)})
    base.update(overrides)
    return Record(**base)
