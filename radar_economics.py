#!/usr/bin/env python3
"""Помесячная экономика кандидата и российской альтернативы.

Поместите рядом с radar.py. Команды:
    python radar_economics.py template scenario.json
    python radar_economics.py calculate scenario.json --out economics.json
Только стандартная библиотека Python. Все цены вводятся в рублях.
"""

from __future__ import annotations

import argparse
import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_HALF_UP
from pathlib import Path


STATUSES = {
    "ready": "Готовая молекула",
    "partially_ready": "Частично готовая",
    "absent": "Отсутствует на рынке",
    "review": "Требует проверки",
}
ZERO = Decimal(0)
CENT = Decimal("0.01")


def number(value, field, *, minimum=ZERO):
    if isinstance(value, bool):
        raise ValueError(f"{field}: требуется число")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f"{field}: требуется число") from None
    if not result.is_finite() or result < minimum:
        raise ValueError(f"{field}: требуется конечное число ≥ {minimum}")
    return result


def month_index(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", value):
        raise ValueError(f"Месяц должен быть в формате YYYY-MM: {value!r}")
    year, month = map(int, value.split("-"))
    if year < 1:
        raise ValueError("Год должен быть положительным")
    return year * 12 + month - 1


def iso_day(value, field):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError(f"{field}: требуется дата YYYY-MM-DD")
    return value


def required_text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field}: требуется непустой текст")
    return value.strip()


def model_arm(arm, months, mode, as_of):
    name = required_text(arm["name"], "name")
    status = arm["market_status"]
    if status not in STATUSES:
        raise ValueError(f"{name}: допустимые статусы рынка — {', '.join(STATUSES)}")
    evidence_date = iso_day(arm["evidence_date"], "evidence_date")
    if evidence_date > as_of:
        raise ValueError(f"{name}: дата основания позже даты среза")
    evidence = required_text(arm["evidence"], "evidence")
    launch = arm.get("launch_month")
    launch_index = month_index(launch) if launch is not None else None
    restriction = arm.get("availability_note")
    if status == "partially_ready":
        required_text(restriction, "availability_note")
    if mode == "forecast" and launch_index is None:
        raise ValueError(f"{name}: в прогнозе требуется месяц запуска launch_month")
    if mode == "current" and status == "partially_ready" and launch_index is None:
        raise ValueError(f"{name}: для частичной готовности требуется launch_month")
    if mode == "current" and status == "review":
        raise ValueError(f"{name}: текущую доступность нельзя рассчитать до проверки статуса")

    starts = [number(value, "starts[]") for value in arm["starts"]]
    if len(starts) != len(months):
        raise ValueError(f"{name}: требуется по одному значению starts на каждый месяц")
    retention = [number(value, "retention[]") for value in arm["retention"]]
    if (not retention or retention[0] != 1
            or any(right > left for left, right in zip(retention, retention[1:]))):
        raise ValueError(f"{name}: retention начинается с 1 и не возрастает")

    administrations = number(arm["administrations_per_month"], "administrations_per_month")
    dose = number(arm["amount_per_administration"], "amount_per_administration")
    package_size = number(arm["amount_per_pack"], "amount_per_pack", minimum=Decimal("0.000001"))
    packs_per_administration = (dose / package_size).to_integral_value(rounding=ROUND_CEILING)
    pack_cost = number(arm["purchase_price_per_pack"], "purchase_price_per_pack")
    net_price = arm.get("net_revenue_per_pack")
    net_price = number(net_price, "net_revenue_per_pack") if net_price is not None else None
    administration_cost = number(arm.get("administration_cost", 0), "administration_cost")
    ancillary_costs = {key: number(value, f"monthly_ancillary_costs.{key}")
                       for key, value in arm.get("monthly_ancillary_costs", {}).items()}
    ancillary_total = sum(ancillary_costs.values(), ZERO)

    actual_starts, rows = [], []
    for offset, month in enumerate(months):
        allowed = ((mode == "forecast" or status != "absent")
                   and (launch_index is None or month_index(month) >= launch_index))
        new = starts[offset] if allowed else ZERO
        actual_starts.append(new)
        continuing = sum((actual_starts[offset - age] * retention[age]
                          for age in range(1, min(offset + 1, len(retention)))), ZERO)
        active = new + continuing
        doses = active * administrations
        packs = doses * packs_per_administration
        drug_cost = packs * pack_cost
        service_cost = doses * administration_cost
        monthly_cost = drug_cost + service_cost + active * ancillary_total
        rows.append({
            "month": month,
            "planned_starts": starts[offset],
            "new_starts": new,
            "blocked_starts": starts[offset] - new,
            "continuing": continuing,
            "active_patients": active,
            "expected_packs": packs,
            "drug_cost_rub": drug_cost,
            "administration_cost_rub": service_cost,
            "ancillary_cost_rub": active * ancillary_total,
            "treatment_cost_rub": monthly_cost,
            "cost_per_active_patient_rub": monthly_cost / active if active else None,
            "company_revenue_rub": packs * net_price if net_price is not None else None,
        })
    totals = {key: sum((row[key] for row in rows), ZERO) for key in
              ("new_starts", "blocked_starts", "active_patients", "expected_packs", "treatment_cost_rub")}
    totals["patient_months"] = totals.pop("active_patients")
    totals["company_revenue_rub"] = (
        sum((row["company_revenue_rub"] for row in rows), ZERO) if net_price is not None else None
    )
    return {
        "name": name, "market_status": status, "market_status_label": STATUSES[status],
        "evidence_date": evidence_date, "evidence": evidence, "availability_note": restriction,
        "launch_month": launch, "packs_per_administration": packs_per_administration,
        "months": rows, "totals": totals,
    }


def calculate(config):
    months = config["months"]
    if not isinstance(months, list) or not months:
        raise ValueError("Требуется непустой список месяцев")
    indices = [month_index(month) for month in months]
    if any(right != left + 1 for left, right in zip(indices, indices[1:])):
        raise ValueError("Месяцы должны идти подряд, без пропусков и повторов")
    mode = config["mode"]
    if mode not in {"current", "forecast"}:
        raise ValueError("mode должен быть current или forecast")
    as_of = iso_day(config["as_of"], "as_of")
    report = {key: required_text(config[key], key) for key in
              ("candidate_id", "cohort", "region", "channel", "cost_perspective")}
    report.update(as_of=as_of, mode=mode)
    candidate = model_arm(config["candidate"], months, mode, as_of)
    comparator = model_arm(config["comparator"], months, mode, as_of)
    report.update(candidate=candidate, comparator=comparator)
    report["budget_difference_rub"] = (
        candidate["totals"]["treatment_cost_rub"] - comparator["totals"]["treatment_cost_rub"]
    )
    report["budget_difference_basis"] = "Разница сумм двух сценариев с их собственными стартами и длительностью."
    report["assumptions"] = config.get("assumptions", [])
    return report


def json_report(value, field=""):
    """Деньги округляются при выводе. Количества остаются ожидаемыми величинами."""
    if isinstance(value, Decimal):
        return format(value.quantize(CENT, rounding=ROUND_HALF_UP) if field.endswith("_rub") else value, "f")
    if isinstance(value, dict):
        return {key: json_report(item, key) for key, item in value.items()}
    if isinstance(value, list):
        return [json_report(item, field) for item in value]
    return value


def template():
    """Условный пример. Перед расчётом замените параметры и укажите источники."""
    arm = {
        "name": "Условный кандидат", "market_status": "absent",
        "evidence_date": "2026-12-01", "evidence": "Учебный пример. Заменить основанием статуса.",
        "launch_month": "2027-01", "starts": [10, 6, 0],
        "retention": [1, 0.8, 0.5], "administrations_per_month": 2,
        "amount_per_administration": 15, "amount_per_pack": 10,
        "purchase_price_per_pack": 1000, "net_revenue_per_pack": 700,
        "administration_cost": 200,
        "monthly_ancillary_costs": {"background": 0, "concomitant": 0, "monitoring": 0},
    }
    return {
        "candidate_id": "example", "as_of": "2026-12-01", "mode": "forecast",
        "cohort": "Целевая группа и линия терапии", "region": "Указать регион",
        "channel": "Указать канал", "cost_perspective": "Расходы покупателя",
        "months": ["2027-01", "2027-02", "2027-03"],
        "candidate": arm,
        "comparator": dict(arm, name="Условная российская альтернатива", market_status="ready",
                           purchase_price_per_pack=800, net_revenue_per_pack=None),
        "assumptions": [
            "Учебный пример. В starts указываются плановые старты после учёта размера когорты и доли назначений.",
            "retention содержит доли остающихся на лечении по месяцам от старта. После конца профиля доля равна нулю.",
            "Содержимое упаковки и количество на введение выражены в одних единицах. Остатки не используются.",
            "Каждый активный пациент получает заданное число введений в месяц. В прогнозе все требуемые упаковки куплены.",
        ],
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    create = commands.add_parser("template", help="сохранить пример входных данных")
    create.add_argument("path", type=Path)
    run = commands.add_parser("calculate", help="рассчитать помесячные показатели")
    run.add_argument("path", type=Path)
    run.add_argument("--out", type=Path, help="файл отчёта, по умолчанию вывод в терминал")
    args = cli.parse_args(argv)
    try:
        if args.command == "template":
            payload, destination = template(), args.path
        else:
            config = json.loads(args.path.read_text(encoding="utf-8-sig"), parse_float=Decimal)
            payload, destination = json_report(calculate(config)), args.out
            if destination and args.path.resolve() == destination.resolve():
                raise ValueError("Файл отчёта должен отличаться от входного файла")
        rendered = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        if destination:
            with destination.open("x", encoding="utf-8") as file:
                file.write(rendered)
        else:
            print(rendered, end="")
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError) as error:
        cli.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
