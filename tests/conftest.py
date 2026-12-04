"""Пакет src лежит в корне репозитория — добавляем корень в путь импорта."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
