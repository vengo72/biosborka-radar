"""Склад сырых ответов: один файл на содержимое, срезы хранят только ссылки.

Зачем: крупная выгрузка (реестр целиком, PDF на несколько мегабайт) нужна многим
срезам одного дня. Раньше она копировалась в каталог каждого среза — за сутки
data/ выросли до 189 МБ. Теперь файл лежит на складе в одном экземпляре, а запись
среза ссылается на него полем raw_ref вида «raw-store/ab/<хэш>.csv».

Склад же заменяет кэш: индекс index.json помнит, какой ключ (адрес выгрузки)
когда был загружен, поэтому повторные прогоны дня не скачивают файл заново.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path

FOLDER = "raw-store"
CHUNK = 0x8000


class RawStore:
    def __init__(self, data_root: Path) -> None:
        self.root = Path(data_root).resolve()
        self.folder = self.root / FOLDER
        self.index_file = self.folder / "index.json"

    # --- запись и чтение ---
    def put(self, content: bytes, suffix: str) -> str:
        """Сохраняет содержимое (если его ещё нет) и возвращает ссылку raw_ref."""
        digest = hashlib.sha1(content).hexdigest()
        rel = f"{FOLDER}/{digest[:2]}/{digest}{suffix}"
        path = self.root / rel
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        return rel

    def path(self, raw_ref: str) -> Path:
        return self.root / raw_ref

    # --- кэш дневной загрузки ---
    def _index(self) -> dict:
        if self.index_file.exists():
            try:
                return json.loads(self.index_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {}
        return {}

    def loaded_today(self, key: str) -> str | None:
        """Ссылка на файл, загруженный по этому ключу сегодня; иначе None."""
        entry = self._index().get(key)
        if entry and entry.get("day") == date.today().isoformat() and (self.root / entry["ref"]).exists():
            return entry["ref"]
        return None

    def remember(self, key: str, raw_ref: str) -> None:
        index = self._index()
        index[key] = {"ref": raw_ref, "day": date.today().isoformat()}
        self.folder.mkdir(parents=True, exist_ok=True)
        self.index_file.write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")

    # --- уборка ---
    def collect_garbage(self, referenced: set[str]) -> int:
        """Удаляет файлы склада, на которые никто не ссылается. Возвращает число удалённых."""
        index = self._index()
        alive = set(referenced) | {e["ref"] for e in index.values() if (self.root / e["ref"]).exists()}
        removed = 0
        if not self.folder.exists():
            return 0
        for path in self.folder.rglob("*"):
            if path.is_file() and path.name != "index.json":
                if path.relative_to(self.root).as_posix() not in alive:
                    path.unlink()
                    removed += 1
        for directory in sorted((d for d in self.folder.iterdir() if d.is_dir()), key=lambda d: d.name):
            if not any(directory.iterdir()):
                directory.rmdir()
        return removed

    def size_bytes(self) -> int:
        if not self.folder.exists():
            return 0
        return sum(p.stat().st_size for p in self.folder.rglob("*") if p.is_file())
