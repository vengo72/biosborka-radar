"""Сценарии браузерной доставки: таблица сфер в сценарии совпадает с настройкой радара.

Сценарий — JavaScript и не может импортировать настройку Python, поэтому термины сфер
на китайском продублированы в каждом файле browser/*.deliver.js. Если настройку поменяют,
а сценарий забудут, доставка уйдёт по старым словам — этот тест ловит расхождение.
"""

import re
from pathlib import Path

import pytest

from parsers.profile import SPHERES

BROWSER = Path(__file__).resolve().parents[1] / "browser"
SCRIPTS = ("cn_chinadrugtrials.deliver.js", "cn_chictr.deliver.js")


def script_spheres(name: str) -> dict[str, str]:
    text = (BROWSER / name).read_text(encoding="utf-8")
    block = re.search(r"const BASE_SPHERES = \[(.*?)\];", text, re.S)
    assert block, f"{name}: нет таблицы BASE_SPHERES"
    return dict(re.findall(r'\["([a-z_]+)",\s*"([^"]+)"\]', block.group(1)))


@pytest.mark.parametrize("name", SCRIPTS)
def test_script_terms_match_profile(name):
    expected = {s["id"]: s["terms"]["zh"] for s in SPHERES}
    assert script_spheres(name) == expected, f"{name}: термины сфер разошлись с profile.py"


@pytest.mark.parametrize("name", SCRIPTS)
def test_script_has_both_modes_and_safe_card_limit(name):
    text = (BROWSER / name).read_text(encoding="utf-8")
    assert 'const MODE = "' in text and 'const SPHERES = "' in text
    cards = int(re.search(r"const CARDS_PER_SPHERE = (\d+);", text).group(1))
    assert 1 <= cards <= 5, "больше карточек на сферу не уложить в двухминутный вызов инструмента"


@pytest.mark.parametrize("name", SCRIPTS)
def test_page_code_does_not_rely_on_outer_variables(name):
    """Код внутри страницы (evaluate) не видит константы сценария — только переданные аргументы."""
    text = (BROWSER / name).read_text(encoding="utf-8")
    body = text[text.index("await tab.playwright.evaluate(("):]
    body = body[:body.index("}, { targets:")]
    outer = ("MODE", "QUERY", "SPHERES", "CARDS_PER_SPHERE", "BASE_SPHERES", "OUT_DIR", "ROOT", "SITE")
    inside = re.sub(r"//.*", "", body)  # без комментариев
    leaked = [name_ for name_ in outer if re.search(rf"\b{name_}\b", inside)]
    assert not leaked, f"{name}: внутри страницы используются внешние переменные {leaked}"
