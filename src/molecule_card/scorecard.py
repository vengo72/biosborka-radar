"""Ранжирование исследований одной молекулы: 17 условий в пяти блоках.

Условие даёт +1, 0 или −1. Балл блока — среднее оценок, умноженное на вес блока;
итог — сумма пяти блоков, от −100 до +100. Чего нет в фактах исследования, даёт
нейтральное значение там, где оно предусмотрено правилом, и −1 там, где отсутствие
данных само по себе минус. Правила и пороги — в плане задачи (plans/2026-12-03-...).
"""
from __future__ import annotations

from datetime import date

WEIGHTS = {"A": 30, "B": 30, "V": 15, "G": 15, "D": 10}
BLOCKS = {
    "A": "Проверенность источника",
    "B": "Сила эффекта",
    "V": "Сопоставимость",
    "G": "Относимость к РФ",
    "D": "Готовность к экономике",
}
CONDITIONS = {
    "A": [("A1", "Публикация"), ("A2", "Регистрация"), ("A3", "Дизайн"), ("A4", "Ослепление"),
          ("A5", "Извлекаемость")],
    "B": [("B1", "Значимость по ОС"), ("B2", "Величина HR по ОС"), ("B3", "Выигрыш по ОС"),
          ("B4", "Зрелость")],
    "V": [("V1", "Клиническая ситуация"), ("V2", "Скорректированный эффект")],
    "G": [("G1", "Компаратор"), ("G2", "Россия"), ("G3", "Свежесть публикации")],
    "D": [("D1", "Режим дозирования"), ("D2", "Длительность терапии"),
          ("D3", "Фоновая терапия и мониторинг")],
}
RULES = {
    "A1": ("рецензируемая, есть DOI или PMID", "—", "только реестр, пресс-релиз, тезисы"),
    "A2": ("номер в публичном реестре назван в публикации", "—", "не зарегистрировано"),
    "A3": ("рандомизированное контролируемое", "—", "однорамовое или нерандомизированное"),
    "A4": ("двойное слепое", "открытое или не указано", "—"),
    "A5": ("HR с ДИ и медианы по группам", "что-то одно", "нет ни того, ни другого"),
    "B1": ("верхняя граница ДИ HR меньше 1", "—", "иначе; ОС нет"),
    "B2": ("0,70 и меньше", "0,71–0,85", "больше 0,85 или нет"),
    "B3": ("3 мес и больше", "1 — меньше 3 мес", "меньше 1 мес; медиана не достигнута — +1 с пометкой"),
    "B4": ("финальный анализ", "промежуточный", "—"),
    "V1": ("та же линия, что у цели; признаки сбалансированы", "признаки не оценены", "другая линия или дисбаланс"),
    "V2": ("взят объединённый или непрямой эффект", "в своей линии хватает прямого", "дисбаланс без поправки"),
    "G1": ("плацебо или стандарт на фоне стандартной терапии", "устаревший активный", "без контроля"),
    "G2": ("российские сайты или пациенты", "не указано", "нет по реестру"),
    "G3": ("5 лет и меньше", "6–10 лет", "больше 10 лет или год не указан"),
    "D1": ("доза + частота или доза + цикл", "—", "нет (по «КЕЙС» — остановка расчёта)"),
    "D2": ("медиана лечения или медиана PFS", "—", "нет"),
    "D3": ("описаны фоновая терапия и мониторинг", "описано что-то одно", "не описаны"),
}
COMPARATOR_SCORES = {"placebo": 1, "standard_of_care": 1, "outdated_active": 0}
STATUS_BOUNDS = ((60, "опорное"), (30, "поддерживающее"), (0, "слабое"))
NOT_STATED = "Не указано"


def block_score(values, block):
    """Балл блока: среднее оценок условий, умноженное на вес блока."""
    return WEIGHTS[block] * sum(values) / len(values)


def status(total):
    for bound, name in STATUS_BOUNDS:
        if total >= bound:
            return name
    return "не использовать"


def evaluate(study, target_line=None, same_line=1, today=None):
    """Оценки {код: +1/0/−1} и пометки {код: текст} для одного исследования."""
    today = today or date.today()
    pub, design, os_ = study.get("publication") or {}, study.get("design") or {}, study.get("os") or {}
    reg = study.get("regimen") or {}
    scores, notes = {}, {}
    scores["A1"] = 1 if pub.get("peer_reviewed") and (pub.get("doi") or pub.get("pmid")) else -1
    scores["A2"] = 1 if study.get("registry_id") else -1
    scores["A3"] = 1 if design.get("randomized") is True else -1
    scores["A4"] = 1 if design.get("double_blind") is True else 0
    has_hr = all(os_.get(key) is not None for key in ("hr", "ci_lower", "ci_upper"))
    has_medians = all(os_.get(key) is not None for key in ("median_treatment", "median_control"))
    scores["A5"] = 1 if has_hr and has_medians else (0 if has_hr or has_medians else -1)
    upper = os_.get("ci_upper")
    scores["B1"] = 1 if upper is not None and upper < 1 else -1
    hr = os_.get("hr")
    scores["B2"] = -1 if hr is None or hr > 0.85 else (1 if hr <= 0.70 else 0)
    scores["B3"] = _survival_gain(os_, notes)
    scores["B4"] = 1 if design.get("analysis") == "final" else 0
    scores["V1"] = _clinical_setting(study, target_line, same_line)
    scores["V2"] = 1 if study.get("adjusted_effect") is True else (
        -1 if study.get("imbalance_uncorrected") is True else 0)
    scores["G1"] = COMPARATOR_SCORES.get((study.get("comparator") or {}).get("type"), -1)
    scores["G2"] = _sign(study.get("rf_sites"))
    scores["G3"] = _freshness(pub.get("year"), today)
    scores["D1"] = 1 if reg.get("dose_mg") is not None and (
        reg.get("frequency") or reg.get("cycle_days")) else -1
    scores["D2"] = 1 if reg.get("duration_months") is not None else -1
    background, monitoring = bool(study.get("background")), bool(study.get("monitoring"))
    scores["D3"] = 1 if background and monitoring else (0 if background or monitoring else -1)
    return scores, notes


def rank(studies, target_line=None, today=None):
    """Исследования с оценками и баллами, отсортированные по итоговому баллу."""
    same_line = sum(1 for s in studies if target_line and s.get("line") == target_line)
    rows = []
    for study in studies:
        scores, notes = evaluate(study, target_line, same_line, today)
        blocks = {b: block_score([scores[code] for code, _ in CONDITIONS[b]], b) for b in WEIGHTS}
        rows.append({"study": study, "id": study.get("id") or NOT_STATED, "scores": scores,
                     "notes": notes, "blocks": blocks, "total": sum(blocks.values()),
                     "status": status(sum(blocks.values()))})
    return sorted(rows, key=lambda row: (-row["total"], str(row["id"])))


def _survival_gain(os_, notes):
    """Выигрыш по медиане общей выживаемости: ≥ 3 мес → +1, 1 — меньше 3 → 0, меньше 1 → −1."""
    treatment, control = os_.get("median_treatment"), os_.get("median_control")
    if treatment is None and control is None:
        return -1
    if treatment is None or control is None:
        if not os_.get("median_not_reached"):
            return -1
        notes["B3"] = "медиана не достигнута — данные незрелые"
        return 1
    gain = treatment - control
    return 1 if gain >= 3 else (0 if gain >= 1 else -1)


def _clinical_setting(study, target_line, same_line):
    """Та же линия, что у цели: +1, 0 — признаки не оценены, −1 — другая линия или дисбаланс."""
    if not target_line or not study.get("line"):
        return 0
    if study["line"] != target_line:
        return -1
    balanced = study.get("balanced")
    if balanced is False:
        return -1
    return 1 if balanced is True or same_line <= 1 else 0


def _sign(value):
    return 1 if value is True else (-1 if value is False else 0)


def _freshness(year, today):
    if not year:
        return -1
    age = today.year - year
    return 1 if age <= 5 else (0 if age <= 10 else -1)
