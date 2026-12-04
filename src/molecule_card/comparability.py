"""Выравнивание выборок: проверка сопоставимости, непрямое сравнение, объединение.

Методы и источники — в research/2026-12-03-выравнивание-выборок.md. Наивная
разность групп из разных исследований не считается никогда.
"""
from __future__ import annotations

import math

SMD_FLAG = 0.1


def smd_mean(mean_a, sd_a, mean_b, sd_b):
    """Стандартизованная разница количественного признака (Austin, 2009)."""
    return (mean_a - mean_b) / math.sqrt((sd_a ** 2 + sd_b ** 2) / 2)


def smd_prop(prop_a, prop_b):
    """Стандартизованная разница доли."""
    return (prop_a - prop_b) / math.sqrt((prop_a * (1 - prop_a) + prop_b * (1 - prop_b)) / 2)


def transitivity(covariates_a, covariates_b):
    """Сопоставимость двух исследований по общим признакам.

    Признак задаётся как {"control": [среднее, SD]} или {"control": доля} — значения
    группы сравнения. Возвращает список (признак, SMD или None, флаг): |SMD| ≥ 0,1 —
    «дисбаланс», нет данных — «не оценено».
    """
    rows = []
    for name in sorted(set(covariates_a) & set(covariates_b)):
        a, b = covariates_a[name].get("control"), covariates_b[name].get("control")
        if a is None or b is None:
            rows.append((name, None, "не оценено"))
            continue
        value = smd_mean(*a, *b) if isinstance(a, list) else smd_prop(a, b)
        rows.append((name, value, "дисбаланс" if abs(value) >= SMD_FLAG else "баланс"))
    return rows


def se_from_ci(lower, upper):
    """Стандартная ошибка ln HR по границам 95 % ДИ."""
    return (math.log(upper) - math.log(lower)) / (2 * 1.96)


def bucher(hr_ab, ci_ab, hr_cb, ci_cb):
    """Непрямое сравнение A с C через общий компаратор B (Bucher, 1997).

    ci_* — (нижняя, верхняя) границы 95 % ДИ. Возвращает (HR, нижняя, верхняя, SE).
    """
    estimate = math.log(hr_ab) - math.log(hr_cb)
    se = math.sqrt(se_from_ci(*ci_ab) ** 2 + se_from_ci(*ci_cb) ** 2)
    return math.exp(estimate), math.exp(estimate - 1.96 * se), math.exp(estimate + 1.96 * se), se


def dl_pooling(trials):
    """Объединение ln HR методом ДерСимониана—Лэйрда (случайные эффекты).

    trials — список (HR, нижняя граница, верхняя граница). Возвращает словарь с
    неоднородностью Q, дисперсией τ² и объединённым HR с 95 % ДИ.
    """
    ys = [math.log(hr) for hr, _, _ in trials]
    variances = [se_from_ci(lo, hi) ** 2 for _, lo, hi in trials]
    weights = [1 / v for v in variances]
    fixed = sum(w * y for w, y in zip(weights, ys)) / sum(weights)
    q = sum(w * (y - fixed) ** 2 for w, y in zip(weights, ys))
    c = sum(weights) - sum(w * w for w in weights) / sum(weights)
    tau2 = max(0.0, (q - (len(trials) - 1)) / c)
    pooled_weights = [1 / (v + tau2) for v in variances]
    theta = sum(w * y for w, y in zip(pooled_weights, ys)) / sum(pooled_weights)
    se = 1 / math.sqrt(sum(pooled_weights))
    return {"q": q, "tau2": tau2, "hr": math.exp(theta), "lower": math.exp(theta - 1.96 * se),
            "upper": math.exp(theta + 1.96 * se)}
