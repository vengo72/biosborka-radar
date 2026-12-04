"""Экономика карточки: пациенты на лечении, упаковки, цена и сценарии.

Формулы взяты из помесячной модели radar_economics.py (пациенты на лечении),
инструкции «КЕЙС» (медиана цены) и плана задачи. Веса сценариев и скидка —
допущения первой версии.
"""
from __future__ import annotations

import math

# Множители доли и цены для сценариев пиковых продаж.
SCENARIOS = {"pessimistic": {"share": 0.5, "price": 0.8},
             "base": {"share": 1.0, "price": 1.0},
             "optimistic": {"share": 1.5, "price": 1.2}}
SCENARIO_TITLES = {"pessimistic": "пессим.", "base": "базовый", "optimistic": "оптим."}
DEFAULT_DISCOUNT = 0.10


def active_patients(starts, retention):
    """Пациенты на лечении по месяцам: новые старты плюс продолжающие.

    Повторяет модель radar_economics.py: продолжающие — сумма стартов прошлых
    месяцев, умноженных на удержание через k месяцев.
    """
    series = []
    for month, start in enumerate(starts):
        continuing = sum(starts[month - k] * retention[k]
                         for k in range(1, min(month + 1, len(retention))))
        series.append(start + continuing)
    return series


def geometric_retention(median_months, horizon):
    """Удержание r_k = 0.5 ** (k / медиана): экспоненциальная кривая.

    Допущение на случай, когда кривой Каплана—Мейера нет.
    """
    if median_months <= 0:
        raise ValueError("медиана должна быть положительной")
    return [0.5 ** (k / median_months) for k in range(horizon + 1)]


def peak_patients(new_per_year, retention):
    """Пик пациентов на лечении при постоянных стартах — стационарное состояние ряда."""
    if new_per_year < 0:
        raise ValueError("число новых пациентов не может быть отрицательным")
    series = active_patients([new_per_year / 12] * len(retention), retention)
    return series[-1]


def ramp_years(median_months):
    """Вывод: годы до 90 % пика при постоянных стартах и экспоненциальном удержании."""
    if median_months <= 0:
        raise ValueError("медиана должна быть положительной")
    return median_months * math.log(0.1) / math.log(0.5) / 12


def packs_per_year(dose_mg_day, unit_mg, units_per_pack):
    """Упаковок на пациента в год для приёма внутрь: 365 × D / (d × u)."""
    if dose_mg_day <= 0 or unit_mg <= 0 or units_per_pack <= 0:
        raise ValueError("доза, дозировка единицы и размер упаковки должны быть положительными")
    return 365 * dose_mg_day / (unit_mg * units_per_pack)


def median(prices):
    """Медиана по «КЕЙС»: нечётное n — средний элемент, чётное — среднее двух средних."""
    ordered = sorted(prices)
    if not ordered:
        raise ValueError("пустая выборка цен")
    count = len(ordered)
    if count % 2:
        return ordered[count // 2]
    return (ordered[count // 2 - 1] + ordered[count // 2]) / 2


def fair_price(prices, discount=DEFAULT_DISCOUNT):
    """Справедливая цена дженерика: медиана цен закупки × (1 − скидка)."""
    if not 0 <= discount < 1:
        raise ValueError("скидка должна быть в пределах от 0 до 1")
    return median(prices) * (1 - discount)


def sales_range(pool_patients, share, packs_year, price):
    """Пиковые продажи по трём сценариям, RUB: пул × доля × упаковок × цена."""
    if not 0 <= share <= 1:
        raise ValueError("доля должна быть в пределах от 0 до 1")
    return {name: pool_patients * min(1.0, share * mult["share"]) * packs_year * price * mult["price"]
            for name, mult in SCENARIOS.items()}


def funnel(new_per_year, retention, share, packs_year, price):
    """Воронка карточки: пул на пике → наши пациенты → упаковки в год → продажи."""
    pool = peak_patients(new_per_year, retention)
    ours = pool * share
    return {"pool_peak": pool, "ours_peak": ours, "packs_peak": ours * packs_year,
            "sales": sales_range(pool, share, packs_year, price)}
