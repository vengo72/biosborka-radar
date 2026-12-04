"""Предварительные карточки по данным, сохранённым в прогоне радара."""

import json
import math
import re
from datetime import date
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from unicodedata import normalize

from radar_economics import model_arm
from radar_evidence import GENERIC, PROSTATE, publication_findings
from src.molecule_card import economics
from src.molecule_card.card import (
    BLOCK_TITLES, MIN_ASSESSED_CRITERIA, MOLECULE_RULES, NOT_STATED, RETENTION_HORIZON, WAIT_MINUS, WAIT_STOP,
    build_card, fmt_num, fmt_pct, patent_wait_years, sales_score_scenarios, verdict as development_verdict,
)

VERDICT_ORDER = {"рекомендовать к разработке": 0, "условно, нишевый потенциал": 1, "не включать": 2}
PRIORITY_MAX = 10
OUTCOME_LEVELS = {
    "no_benefit": (-1, "Выигрыш не подтверждён"),
    "biomarker": (1, "Ответ по биомаркеру"),
    "response": (2, "Объективный ответ без сравнения"),
    "comparative": (3, "Преимущество в сравнительном исследовании"),
    "survival": (4, "Преимущество по выживаемости в РКИ"),
}
NON_TREATMENT = re.compile(r"\bdiagnos(?:is|tic|tics)\b|诊断|診断|диагност", re.I)
PHASE_LEVELS = {(1,): (1, "I"), (1, 2): (2, "I/II"), (2,): (3, "II"),
                (2, 3): (4, "II/III"), (3,): (5, "III"), (4,): (5, "IV")}
PHASE_NUMBERS = {"I": 1, "II": 2, "III": 3, "IV": 4, "1": 1, "2": 2, "3": 3, "4": 4}
PHASE_TOKEN = r"(IV|III|II|I|[1-4])[ABC]?(?![0-9A-Z])"
PHASE_PATTERN = re.compile(
    r"(?:PHASE|ФАЗА)\s*" + PHASE_TOKEN
    + r"(?:\s*[,/–-]\s*(?:(?:PHASE|ФАЗА)\s*)?" + PHASE_TOKEN + r")?\s*(?:期)?"
    + r"|(?<![A-Z0-9])" + PHASE_TOKEN + r"(?:\s*[/–-]\s*" + PHASE_TOKEN + r")?\s*期"
)
FIELD_INPUTS = {
    "1": "Описание механизма в публикации об этой молекуле или в инструкции.",
    "2": "Измеренный клинический результат в целевом показании с группой сравнения.",
    "3": "Подтверждённое МНН и сопоставимые записи ГРЛС или данные о разработчиках.",
    "4": "Производитель субстанции и статус регуляторной инспекции площадки.",
    "5": "Состав, лекарственная форма и технология из регуляторной документации.",
    "6": "Производственная площадка и требования к процессу или контролю качества.",
    "7": "Годовые старты терапии в целевой группе РФ и медианная длительность лечения.",
    "8": "Продукты с тем же МНН и сопоставимые доли по источникам закупок.",
    "9": "Источник доли или подтверждённое число конкурентов для сценария.",
    "10": "Рассчитанный пул из п. 7 и доля из п. 9.",
    "11": "Режим терапии в нужном показании, единица дозирования и упаковка.",
    "12": "Пациенты на пике из п. 10 и количество упаковок из п. 11.",
    "13": "Минимум пять сопоставимых цен на одинаковую упаковку и дозировку.",
    "14а": "Проверка точного показания в российском перечне орфанных заболеваний.",
    "14б": "Подтверждение включения МНН и формы в ЖНВЛП.",
    "14в": "Контракты ЕИС с этим МНН и данными о канале финансирования.",
    "15": "Пул, доля, расход упаковок и сопоставимая цена из п. 7, 9, 11 и 13.",
    "16": "Период удержания и обоснованные длительность плато и темп снижения.",
}
SCORE_INPUTS = dict(zip(("composition", "substance", "formulation", "production", "efficacy", "competitors", "pool",
                         "orphan_list", "zhnvlp", "sales"),
                        (FIELD_INPUTS[item] for item in ("5", "4", "5", "6", "2", "3", "7", "14а", "14б", "15"))))
SCORE_INPUTS.update(patent="Нужны тип, действительность и применимость патента в РФ.",
                    sources="Нужно проверить основания по заполненным пунктам досье и закрыть пробелы.")
PROSTATE_TRIAL = re.compile(
    r"\b(?:prostate|prostatic|mcrpc|mhspc|mcspc|рпж|мкрпж|мгчрпж)\b|предстательн\w+ желез|前列腺癌|前立腺がん", re.I,
)
SURVIVAL = re.compile(
    r"(?:hazard ratio|\bHR)\s*[:=,]?\s*(\d+\.\d+)\s*[,;(]?\s*95\s*%\s*CI"
    r"\s*[:=,]?\s*(\d+\.\d+)\s*(?:to|[–—-])\s*(\d+\.\d+)", re.I,
)


def _indication(value):
    name = (value or "").split(":", 1)[0].strip().casefold()
    return "рак предстательной железы" if name in {"рпж", "prostate", "prostate cancer"} else name


def _mentions(text, name):
    return bool(re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text, re.I))


@lru_cache(maxsize=1)
def _reviewed_sources():
    path = Path(__file__).with_name("knowledge") / "dossier-evidence.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _reviewed_study(sources, name, end):
    return next((study for study in sources.get("studies", [])
                 if study.get("published", f"{study['year']}-01-01") <= end
                 and name.casefold() in {key.casefold() for key in study["names"]}), None)


def _named_evidence(sources, section, name):
    return next((item for item in sources.get(section, [])
                 if any(alias.casefold() == name.casefold() for alias in item["names"])), None)


def _composition_fact(item):
    if item and item.get("cid"):
        return {"detail": f"Формула активного вещества {item['formula']}.",
                "source": f"PubChem CID {item['cid']}", "url": f"https://pubchem.ncbi.nlm.nih.gov/compound/{item['cid']}"}
    if item:
        return {key: item[key] for key in ("detail", "source", "url")}
    return None


def _candidate_identity(candidates):
    """Заводит одну позицию для опубликованных синонимов препарата."""
    prostate = _reviewed_sources().get("prostate", {})
    aliases = {}
    for group in [*prostate.get("products", []), *prostate.get("active_composition", [])]:
        for alias in group["names"]:
            aliases[alias.casefold()] = group["names"][0].casefold()
    return [
        "docetaxel" if candidate["name"].casefold() == "dtx"
        and any(_named_in_title("Docetaxel", study) for study in candidate.get("studies") or [])
        else aliases.get(candidate["name"].casefold(), candidate["name"].casefold())
        for candidate in candidates
    ]


def _patient_funnel(sources, candidate, published):
    """Возвращает данные воронки и отдельно опубликованный исторический сценарий."""
    scenario = next((item for item in sources.get("funnel", [])
                     if candidate.casefold() in {name.casefold() for name in item["names"]}), None)
    if not sources and not published:
        return [], []
    rows = list(sources.get("population", []))
    rows.append({"label": "Новые старты терапии в целевой группе кандидата",
                 "value": "Годовой поток для этой стадии, линии и критериев лечения в РФ не подтверждён."})
    rows.extend({"label": "Длительность лечения в опубликованном исследовании",
                 "value": item["quote"], "source": f"PubMed PMID {item['pmid']}", "url": item["url"]}
                for item in published[:2])
    rows.append({"label": "Пул на терапии",
                 "value": "Для расчёта нужны годовые старты в этом показании и медиана длительности лечения."})
    if not scenario:
        return rows, []
    annual, duration = scenario["annual_starts"], scenario["duration_months"]
    retention = economics.geometric_retention(duration, RETENTION_HORIZON)
    peak = economics.peak_patients(annual, retention)
    return rows, [
        {"label": "Сценарий расчёта", "value": scenario["population"]},
        {"label": "Начинают лечение за год", "value": f"{fmt_num(annual)} человек, оценка из модели",
         "source": scenario["annual_source"], "url": scenario["annual_url"]},
        {"label": "Медиана длительности лечения", "value": f"{fmt_num(duration, 1)} мес.",
         "source": scenario["duration_source"], "url": scenario["duration_url"]},
        {"label": "На терапии при горизонте пять лет", "value": f"≈ {fmt_num(peak)} человек в историческом сценарии",
         "source": "Помесячная модель проекта: постоянные старты, экспоненциальное удержание."},
    ]


def _named_in_title(name, record):
    title = record.get("title") or ""
    if len(name) <= 3:
        return bool(re.search(r"(?<!\w)" + re.escape(name.upper()) + r"(?!\w)", title))
    return _mentions(title, name)


def _phase(value):
    phase = normalize("NFKC", str(value or "")).strip().upper()
    # Some registers prefix their free-text phase with a note.
    match = PHASE_PATTERN.fullmatch(phase) or (PHASE_PATTERN.search(phase) if "期" in phase else None)
    if match:
        levels = tuple(sorted({PHASE_NUMBERS[token] for token in match.groups() if token}))
        return PHASE_LEVELS.get(levels, (0, ""))
    return 0, ""


def _clinical_phase(candidate, names, area_pattern, reviewed, curated_phase):
    options = []
    for study in candidate.get("studies") or []:
        title = study.get("title") or ""
        if not study.get("id") or not area_pattern.search(title) or NON_TREATMENT.search(title):
            continue
        # A medicine listed only after “versus” may be an active comparator.
        subject = re.split(r"\b(?:versus|vs\.?)\s", title, maxsplit=1, flags=re.I)[0]
        if not any(_named_in_title(name, {"title": subject}) for name in names):
            continue
        level, phase = _phase(study.get("phase"))
        if not phase and (match := PHASE_PATTERN.search(title.upper())):
            level, phase = _phase(match[0].strip())
        if phase:
            options.append((level, phase, str(study["id"]), study.get("url")))
    for fact in (reviewed, curated_phase):
        if fact and (phase := fact.get("phase")):
            options.append((*_phase("PHASE " + phase), fact["source"], fact["url"]))
    if options:
        level, phase, source, url = max(options, key=lambda option: option[0])
        return {"level": level, "phase": phase, "detail": f"Фаза {phase} в этом направлении.", "source": source, "url": url}
    return {}


def _clinical_profile(phase, result, safety, missing_phase):
    return {
        "result": {"label": OUTCOME_LEVELS[result["kind"]][1] if result else "Результат не оценён",
                   "detail": "Численный исход в целевой группе пока не подтверждён.", **result},
        "safety": {"detail": "Сопоставимые данные о безопасности в целевой группе пока не проверены.", **safety},
        "phase": {"detail": missing_phase, **phase},
    }


def _clinical_order(clinical):
    kind = clinical.get("result", {}).get("kind")
    return OUTCOME_LEVELS.get(kind, (0, ""))[0], clinical.get("phase", {}).get("level", 0)


def _treatment_costs(sources, name, end, reviewed):
    cost = _named_evidence(sources, "treatment_costs", name)
    if not cost or cost["first_report_end"] > end:
        cost = {}
    rows = []
    if reviewed and reviewed.get("exposure"):
        rows.append({"label": "Режим или длительность в исследовании", "value": reviewed["exposure"],
                     "source": reviewed["source"], "url": reviewed["url"]})
    cycles = cost.get("median_cycles")
    if cycles:
        rows.append({"label": "Наблюдавшееся число введений", "value": f"Медиана {cycles['value']}, диапазон {cycles['range']}.",
                     "source": cycles["source"], "url": cycles["url"]})
    for ref in cost.get("references", []):
        per_course = fmt_num(ref["per_cycle"] * cycles["value"])
        per_cycle = fmt_num(ref["per_cycle"])
        unit = ref["currency"]
        rows.append({"label": ref["label"], "value": f"{per_cycle} {unit} за {ref['unit']} · {per_course} {unit} за {cycles['value']} введений (расчёт).",
                     "source": ref["source"], "url": ref["url"]})
    if cost.get("procurement"):
        rows.append(cost["procurement"])
    rows.extend(cost.get("benchmarks", []))
    return rows, bool(cost.get("references") or cost.get("benchmarks"))


def _development_scenario(spec, end):
    """Помесячная модель проекта на сценарных, а не наблюдавшихся параметрах РФ."""
    incidence = spec["incidence"]
    eligible = incidence["value"] * math.prod(step["share"] for step in spec["eligibility"]["steps"])
    schedule = spec.get("schedule")
    if schedule:
        retention = economics.geometric_retention(schedule["duration_months"], RETENTION_HORIZON)
        packs_per_month = 365 / 12 / schedule["unit_days"]
        pack_name, pack_many = schedule.get("unit_names", ("упаковку", "упаковок"))
        regimen = {"label": "Режим в модели",
                   "value": f"Одна расчётная единица на {schedule['unit_days']} дней. Срок удержания {fmt_num(schedule['duration_months'], 1)} мес.",
                   "source": schedule["source"], "url": schedule["url"]}
    else:
        cycles = spec["cycles"]
        distribution, interval = cycles["patients"], cycles["interval_months"]
        participants = sum(distribution)
        retention = [sum(distribution[int(month / interval):]) / participants
                     for month in range(math.ceil(len(distribution) * interval))]
        mean_cycles = sum(index * count for index, count in enumerate(distribution, 1)) / participants
        packs_per_month = mean_cycles / sum(retention)
        pack_name, pack_many = "флакон", "флаконов"
        regimen = {"label": "Число введений в VISION",
                   "value": f"Наблюдавшаяся медиана 5, для ожидаемого объёма среднее {fmt_num(mean_cycles, 2)} по распределению {participants} пациентов.",
                   "source": cycles["source"], "url": cycles["url"]}
    year = int(end[:4]) + 1
    months = [f"{year + offset // 12}-{offset % 12 + 1:02d}" for offset in range(24)]
    base_share = spec["share"]
    benchmark = spec["price"]
    price = round(benchmark["provider_tariff_rub"] * benchmark["net_fraction"])
    runs = {}
    for key, factors in economics.SCENARIOS.items():
        share = min(1.0, base_share * factors["share"])
        net = round(price * factors["price"])
        model = model_arm({
            "name": spec["name"], "market_status": "review", "launch_month": months[0],
            "evidence_date": end, "evidence": "Проверка чувствительности после условного запуска.",
            "starts": [eligible * share / 12] * len(months), "retention": retention,
            "administrations_per_month": packs_per_month,
            "amount_per_administration": 1, "amount_per_pack": 1,
            "purchase_price_per_pack": net, "net_revenue_per_pack": net,
        }, months, "forecast", end)["months"]
        second_year = model[-12:]
        runs[key] = (sum(row["expected_packs"] for row in second_year),
                     sum(row["company_revenue_rub"] for row in second_year))
        if key == "base":
            peak = model[-1]["active_patients"]
            ramp = next(index for index, row in enumerate(model, 1) if row["active_patients"] >= peak * Decimal("0.9"))
    packs, _ = runs["base"]
    sales = " / ".join(fmt_num(revenue / 1_000_000, 1) for _, revenue in runs.values())
    model_basis = {"source": "Помесячная модель проекта, условный запуск"}
    eligibility_basis = spec["eligibility"].get("source") or "Заболеваемость РФ × доли канадской модели доступа, перенос на РФ для сценария."
    price_reference = benchmark.get("label") or f"тарифа {fmt_num(benchmark['provider_tariff_rub'])} ₽ за введение"
    price_basis = benchmark.get("source") or "Доля цены в тарифе задана для проверки чувствительности."
    values = {
        "7": {"value": f"≈ {fmt_num(eligible)} подходящих стартов в год и ≈ {fmt_num(float(peak) / base_share)} пациентов одновременно на терапии.",
              "source": eligibility_basis,
              "url": spec["eligibility"]["url"]},
        "9": {"value": f"{fmt_num(base_share * 100)} % в базовом варианте. Диапазон {fmt_num(base_share * 50)}–{fmt_num(base_share * 150)} %.", **model_basis},
        "10": {"value": f"≈ {fmt_num(eligible * base_share)} стартов в год. На пике одновременно ≈ {fmt_num(peak)} наших пациентов.", **model_basis},
        "12": {"value": f"≈ {fmt_num(packs)} {pack_many} за второй год после условного запуска.", **model_basis},
        "13": {"value": f"{fmt_num(price)} ₽/{pack_name} как тестовая чистая цена. Основание — {fmt_num(benchmark['net_fraction'] * 100)} % от {price_reference}.",
               "source": price_basis, "url": benchmark["url"]},
        "15": {"value": f"{sales} млн ₽ за второй год, низкий / базовый / высокий вариант.", **model_basis},
        "16": {"value": f"Выход на 90 % расчётного пула за {ramp} мес. после условного запуска при постоянных стартах. Длительность плато и темп спада пока не оценены.", **model_basis},
    }
    inputs = [
        {"label": "Новые диагнозы C61 в РФ за 2025 г.", "value": fmt_num(incidence["value"]), "source": incidence["source"], "url": incidence["url"]},
        {"label": "Фильтры годового потока", "value": " × ".join(f"{step['name']} {fmt_pct(step['share'])}"
                                                              for step in spec["eligibility"]["steps"]),
         "source": eligibility_basis,
         "url": spec["eligibility"]["url"]},
        regimen,
        {"label": "Условия для пересмотра", "value": "Нужны российские годовые старты в нужной линии, цена реализации и договор поставки."},
    ]
    revenues = {key: round(revenue) for key, (_, revenue) in runs.items()}
    return values, inputs, revenues


def screening_priority(candidate, evidence=None):
    """Очередь проверки по сохранённым следам поиска, без вывода об эффективности."""
    name = candidate["name"]
    studies = [study for study in candidate.get("studies") or [] if study.get("id")]
    publications = (evidence or {}).get("publications") or []
    if GENERIC.search(name):
        return {"total": None, "max": PRIORITY_MAX, "reason": "Указана схема лечения или класс препаратов.", "parts": []}

    phase_options = [(*_phase(study.get("phase")), str(study["id"]), study.get("url") or "")
                     for study in studies if _named_in_title(name, study)]
    phase_points, phase, phase_id, phase_url = max(phase_options, default=(0, "", "", ""))
    study_refs = {str(study["id"]).strip().upper(): study.get("url") for study in studies if str(study["id"]).strip()}
    pubmed_refs = {f"PMID {paper['pmid']}": paper.get("url") for paper in publications
                   if paper.get("pmid") and _named_in_title(name, paper)}
    parts = [
        {"label": "Фаза исследования", "points": phase_points, "max": 5,
         "detail": f"Фаза {phase}. Кандидат назван в заголовке." if phase else "Фаза для исследования с названием кандидата в заголовке не подтверждена.",
         "references": [{"id": phase_id, "url": phase_url}] if phase else []},
        {"label": "Связанные исследования", "points": min(len(study_refs), 3), "max": 3,
         "detail": f"Уникальных записей в реестрах: {len(study_refs)}.",
         "references": [{"id": key, "url": study_refs[key]} for key in sorted(study_refs)]},
        {"label": "Публикации с названием кандидата", "points": min(len(pubmed_refs), 2), "max": 2,
         "detail": f"Записей PubMed с названием в заголовке: {len(pubmed_refs)}."
                   if evidence and evidence.get("state") in {"found", "empty"} else "Проверка публикаций не завершена.",
         "references": [{"id": key, "url": pubmed_refs[key]} for key in sorted(pubmed_refs)]},
    ]
    total = sum(part["points"] for part in parts)
    return {"total": total or None, "max": PRIORITY_MAX, "parts": parts,
            "reason": "" if total else "Пока нет записей, по которым можно рассчитать приоритет."}


def ranking_rows(report):
    """Единый порядок и вердикты для экрана и XLSX."""
    area = _indication(report.get("area"))
    candidates = report.get("candidates") or []
    identities = _candidate_identity(candidates)
    registered = {identities[index] for index, candidate in enumerate(candidates)
                  if (candidate.get("market") or {}).get("status") == "registered"}
    rows = []
    for index, candidate in enumerate(candidates):
        card = candidate.get("card") or {}
        preliminary = candidate.get("preliminary") or {}
        partial = preliminary.get("verdict")
        same_area = area and _indication((card.get("molecule") or {}).get("nosology")) == area
        full = card.get("verdict") if same_area and not (partial or {}).get("stop") else None
        verdict = full if full and (full.get("evaluated") or not partial) else partial
        use_full_score = verdict is not None and verdict is full
        total = (verdict or {}).get("total")
        evaluated = (verdict or {}).get("evaluated")
        total = total if type(total) in (int, float) else None
        evaluated = evaluated if type(evaluated) is int else None
        decision = (verdict or {}).get("text") or "Отложить рекомендацию"
        effective = development_verdict(total, (verdict or {}).get("stop"), evaluated or 0)
        if not (verdict or {}).get("stop"):
            decision = effective
        order = VERDICT_ORDER.get(effective, 3)
        market = (candidate.get("market") or {}).get("status")
        shortlisted = order == 0 and market == "not_found" and candidate.get("screening") == "cleared"
        if identities[index] in registered:
            decision, group = "Вне отбора: зарегистрирован в РФ", 3
            shortlisted = False
        elif shortlisted or order == 2:
            group = 0 if shortlisted else 2
        elif market not in {"not_found"}:
            decision, group = "Нужно подтвердить статус в РФ", 1
        elif candidate.get("screening") != "cleared":
            decision, group = "Нужно проверить патенты", 1
        else:
            group = 1
        evidence = preliminary.get("evidence") or {}
        priority = preliminary.get("priority") or screening_priority(candidate, evidence)
        clinical = preliminary.get("clinical_profile") or {}
        score_card = card if use_full_score else preliminary
        title = (score_card.get("molecule") or {}).get("title") or candidate["name"]
        sales_scenario = use_full_score and any(item["number"] == "15" and item["value"] != NOT_STATED
                                                 for item in card.get("rows") or [])
        if preliminary.get("development_inputs"):
            economic_status = "Есть сценарий, входы требуют сверки"
        elif sales_scenario:
            economic_status = "Есть сценарий продаж"
        else:
            economic_status = preliminary.get("economic_status", "Данных для расчёта пока нет")
        rows.append({"index": index, "title": title, "verdict": verdict, "use_full_score": use_full_score,
                     "order": order, "group": group,
                     "shortlisted": shortlisted, "text": decision, "total": total if evaluated else None, "clinical": clinical,
                     "economic_status": economic_status,
                     "scenario_total": next((item["total"] for item in (score_card.get("score_scenarios") or [])
                                             if item["key"] == "base"), None),
                     "evaluated": evaluated,
                     "publications": len(evidence.get("publications") or []), "priority": priority})
    representatives = {}
    for row in rows:
        identity = identities[row["index"]]
        name = candidates[row["index"]]["name"].casefold()
        effect, phase = _clinical_order(row["clinical"])
        preference = (not row["shortlisted"], -effect, -phase, name != identity, name)
        if identity not in representatives or preference < representatives[identity][0]:
            representatives[identity] = (preference, row["index"])
    for row in rows:
        representative = representatives[identities[row["index"]]][1]
        row["alias_of"] = candidates[representative]["name"] if representative != row["index"] else None
        if row["alias_of"]:
            row["shortlisted"] = False
        outcome, phase = _clinical_order(row["clinical"])
        row["has_clinical_data"] = row["group"] == 1 and not row["alias_of"] and outcome >= 0 and bool(outcome or phase)
    rows.sort(key=lambda row: (row["group"], row["alias_of"] is not None, not row["has_clinical_data"],
                               row["order"] if row["shortlisted"] else 0,
                               -(row["total"] or 0) if row["shortlisted"] else 0,
                               tuple(-value for value in _clinical_order(row["clinical"])) if row["has_clinical_data"] else (0, 0),
                               -(row["priority"]["total"] or 0) if row["group"] == 1 and not row["has_clinical_data"] else 0,
                               candidates[row["index"]]["name"].casefold()))
    final_place = 0
    for row in rows:
        final_place += row["shortlisted"]
        row["place"] = final_place if row["shortlisted"] else None
        row.pop("has_clinical_data")
    return rows


def preliminary_card(candidate, area, end, evidence=None, *, area_pattern=None):
    """Заполнить стандартную карточку фактами из среза и отдельно указать покрытие баллов."""
    card = build_card({"molecule": {"inn": candidate["name"], "nosology": area}, "as_of": end})
    card["block_titles"] = BLOCK_TITLES
    card["reference"] = {"molecule_rules": MOLECULE_RULES}
    card["preliminary"] = True
    card["priority"] = screening_priority(candidate, evidence)
    rows = {row["number"]: row for row in card["rows"]}
    name = candidate["name"]
    sources = _reviewed_sources().get("prostate", {}) if _indication(area) in PROSTATE and not GENERIC.search(name) else {}
    reviewed = _reviewed_study(sources, name, end)
    if area_pattern is None:
        area_pattern = _clinical_area_pattern(area)
    active = _named_evidence(sources, "active_composition", name)
    product = _named_evidence(sources, "products", name)
    curated_phase = _named_evidence(sources, "phases", name)
    if curated_phase and curated_phase["published"] > end:
        curated_phase = None
    phase = {} if GENERIC.search(name) else _clinical_phase(
        candidate, (active or product or {}).get("names", [name]), area_pattern, reviewed, curated_phase)
    duration_findings = []

    def fill(number, value, source):
        rows[number].update(value=value, source=source)

    studies = candidate.get("studies") or []
    if studies:
        trial_ids = [record["id"] for record in studies if record.get("id")]
        phases = sorted({str(record["phase"]) for record in studies if record.get("phase")})
        design = f" Фазы в реестрах: {', '.join(phases)}." if phases else ""
        fill("2", f"Связанных исследований в срезе: {len(studies)}.{design} Данных для оценки эффекта пока нет.",
             ", ".join(trial_ids) or "Прогон радара")
    if evidence:
        card["evidence"] = evidence
        publications = evidence.get("publications") or []
        if publications:
            pmids = ", ".join(publication["pmid"] for publication in publications)
            row = rows["2"]
            detail = row["value"] + " " if studies else ""
            source = row["source"] + " · " if studies else ""
            fill("2", f"{detail}По запросу в PubMed найдены публикации: {len(publications)}. "
                      "Клинический эффект требует проверки по результатам исследования.", source + "PubMed PMID " + pmids)
            for publication in publications:
                for finding in publication_findings(publication):
                    quote = finding["quote"]
                    if not _mentions(quote, name) and not _named_in_title(name, publication):
                        continue
                    if finding["topic"] == "mechanism" and rows["1"]["value"] == NOT_STATED:
                        fill("1", f"Механизм в аннотации: «{quote}».", "PubMed PMID " + publication["pmid"])
                    if finding["topic"] == "duration":
                        duration_findings.append({**finding, "pmid": publication["pmid"], "url": publication.get("url")})
        elif evidence["state"] == "empty" and not studies:
            fill("2", "По запросу в PubMed публикаций не найдено.", "PubMed")
    market = candidate.get("market") or {}
    card["registration"] = {"text": market.get("label") or "ГРЛС не проверялся",
                            "source": "ГРЛС" if market.get("searched") else ""}
    records = (market.get("records") or []) if market.get("status") == "registered" else []
    aliases = {name.casefold() for name in candidate.get("russian_names", [])}
    inns = {row["inn"].strip().casefold() for row in records if row.get("inn")}
    if not aliases and len(inns) == 1:
        aliases = inns
    same_inn = [row for row in records if (row.get("inn") or "").strip().casefold() in aliases]
    names = [record.get("title") or record.get("id") for record in same_inn]
    products = {name.strip().casefold(): name.strip() for name in names if name and name.strip()}
    if products:
        fill("3", f"Подтверждённых записей о препаратах с тем же МНН: {len(same_inn)}. "
                  f"Различимых названий: {len(products)}.", "ГРЛС, " + ", ".join(sorted(products.values())))
        fill("8", "Есть зарегистрированные варианты с тем же МНН. Доли рынка не установлены.", "ГРЛС")
    patents = candidate.get("patents") or []
    coverage = ", ".join(item["id"] for item in candidate.get("patent_sources", [])
                         if item.get("state") in {"ok", "partial"})
    card["patent"] = {
        "text": (f"Документов в срезе: {len(patents)}. Тип и применимость патентов требуют проверки."
                 if candidate.get("checked_patents") else "По кандидату патентный поиск не запускался."),
        "source": coverage,
    }

    known = {"competitors": (-1, rows["3"]["source"])} if len(products) >= 2 else {}
    registry = (evidence or {}).get("registration") or {}
    records = registry.get("records") or []
    for number, field in (("4", "substance_manufacturer"), ("5", "dosage_forms"), ("6", "production_stages")):
        for record in records:
            value = record.get(field)
            if value:
                details = "; ".join(value) if isinstance(value, list) else value
                fill(number, details, "ГРЛС, подробная карточка зарегистрированного препарата")
                rows[number]["url"] = record["url"]
                break
    for record in records:
        if str(record.get("vital_essential") or "").strip().casefold() == "да":
            source = "ГРЛС, признак ЖНВЛП в карточке зарегистрированного препарата"
            fill("14б", "Да, для найденной регистрации", source)
            rows["14б"]["url"] = record["url"]
            known["zhnvlp"] = (1, source)
            break
    measured = None
    result = {}
    safety = {}
    for paper in (evidence or {}).get("publications", []):
        for finding in publication_findings(paper):
            quote = finding["quote"]
            if not _mentions(quote, name) and not _named_in_title(name, paper):
                continue
            if (finding["topic"] == "safety" and not safety and paper.get("url")
                    and area_pattern.search(paper.get("title") or "") and _mentions(quote, name)):
                safety = {"detail": f"Аннотация: «{quote}». {paper.get('title', '')}",
                          "source": f"PubMed PMID {paper['pmid']}", "url": paper["url"]}
            if finding["topic"] in {"response", "clinical"} and not measured:
                measured = (f"Результат из аннотации: «{quote}». {paper.get('title', '')}", f"PubMed PMID {paper['pmid']}",
                            paper.get("url"))
            favorable = re.match(re.escape(name) + r"\s+(?:significantly\s+)?improved overall survival\b", quote, re.I)
            match = SURVIVAL.search(quote) if finding["topic"] == "clinical" and favorable else None
            if match and "Randomized Controlled Trial" in paper.get("types", []):
                hr, low, high = map(float, match.groups())
                if 0 < low <= hr <= high < 1:
                    source = f"PubMed PMID {paper['pmid']}"
                    measured = (f"ОС: HR {hr:g} (95 % ДИ {low:g}–{high:g}). {paper.get('title', '')}", source, paper.get("url"))
                    if area_pattern.search(paper.get("title") or "") and all(measured[1:]):
                        known["efficacy"] = (1, source)
                        result = {"kind": "survival", "detail": measured[0],
                                  "source": measured[1], "url": measured[2]}
    if measured:
        fill("2", *measured[:2])
        rows["2"]["url"] = measured[2]
    if reviewed:
        source = reviewed["source"]
        details = f"{reviewed['population']}. {reviewed['outcome']}"
        if reviewed.get("os"):
            hr, low, high = reviewed["os"]
            details += f" ОС: HR {hr:g} (95 % ДИ {low:g}–{high:g})."
            known["efficacy"] = (1 if high < 1 and reviewed["p"] < 0.05 else -1, source)
        fill("2", details, source)
        rows["2"]["url"] = reviewed["url"]
    composition = _composition_fact(active) if phase or reviewed else None
    if product:
        for number, value in product["fields"].items():
            fill(number, value, product["source"])
            rows[number]["url"] = product["url"]
        if product.get("composition_known"):
            known["composition"] = (1, product["source"])
        for item in product.get("criteria", []):
            number = item["field"]
            fill(number, item["detail"], item["source"])
            rows[number]["url"] = item["url"]
            known[item["code"]] = (item["score"], item["source"])
    elif composition:
        if rows["5"]["value"] == NOT_STATED:
            fill("5", composition["detail"] + " Состав готовой лекарственной формы требует подтверждения.", composition["source"])
            rows["5"]["url"] = composition["url"]
    elif (phase or reviewed) and (approved := _named_evidence(sources, "approved_composition", name)):
        composition = {"detail": f"Регулятор опубликовал состав готовой формы {approved['product']}.",
                       "source": f"EMA, {approved['product']}, характеристика препарата, § 2 и 6.1",
                       "url": f"https://www.ema.europa.eu/en/documents/product-information/{approved['ema_id']}-epar-product-information_en.pdf"}
        if rows["5"]["value"] == NOT_STATED:
            fill("5", composition["detail"], composition["source"])
            rows["5"]["url"] = composition["url"]
    if reviewed and reviewed.get("kind"):
        result = {"kind": reviewed["kind"], "detail": rows["2"]["value"],
                  "source": reviewed["source"], "url": reviewed["url"]}
        if reviewed.get("safety"):
            safety = {"detail": reviewed["safety"], "source": reviewed.get("safety_source") or reviewed["source"],
                      "url": reviewed.get("safety_url") or reviewed["url"]}
    missing_phase = "В источниках не подтверждена фаза лечения этим препаратом в данном направлении."
    if GENERIC.search(name):
        missing_phase = "В записи указана схема, комбинация или класс, для которых балл отдельного препарата не считается."
    elif studies and all(NON_TREATMENT.search(trial.get("title") or "") for trial in studies):
        missing_phase = "В срезе указано диагностическое исследование. Шкала применяется к лечебным препаратам."
    card["clinical_profile"] = _clinical_profile(phase, result, safety, missing_phase)
    card["treatment_costs"], priced = _treatment_costs(sources, name, end, reviewed)
    if priced:
        card["economic_status"] = "Есть ориентиры стоимости"
        fill("13", "Цена закупки препарата в РФ не подтверждена. Опубликованные тарифы терапии и зарубежные цены собраны в разделе «Стоимость курса».",
             "Прейскуранты клиник и материалы оценки технологий")
        rows["13"]["needed"] = FIELD_INPUTS["13"]
    elif card["treatment_costs"]:
        card["economic_status"] = "Режим известен, цена не подтверждена"
    card["patient_funnel"], card["patient_scenario"] = _patient_funnel(sources, name, duration_findings)
    if card["patient_funnel"]:
        pool = card["patient_funnel"][-1]
        fill("7", pool["value"], pool.get("source") or "Годовые старты и длительность лечения сверяются по источникам.")
    development = _named_evidence(sources, "development", name)
    revenues = {}
    criteria = {}
    patent_stop = False
    if development and development["first_report_end"] <= end:
        forecast, card["development_inputs"], revenues = _development_scenario(development["scenario"], end)
        card["molecule"]["nosology"] = f"{area}: {development['cohort']}"
        for field in ("registration", "patent"):
            card[field] = development[field]
        if development.get("title"):
            card["molecule"]["title"] = development["title"]
        # Досье может подтвердить статус реестров, который в прогоне остался невыясненным.
        card["registry_status"] = {key: development[section][flag] for key, section, flag
                                   in (("market", "registration", "status"), ("screening", "patent", "screening"))
                                   if flag in development[section]}
        verified_fields = set()
        for number, item in (development["facts"] | forecast).items():
            rows[number].update(item)
            rows[number].pop("needed", None)
            if number in forecast:
                rows[number]["value"] = "Сценарий. " + rows[number]["value"]
        verified_fields.update(number for number, row in rows.items()
                               if row["value"] != NOT_STATED and row["source"] and number not in forecast)
        verified_fields.add("17")
        card["coverage"] = {"fields": len(rows), "verified": len(verified_fields), "scenario": len(forecast)}
        criteria = development.get("criterion_facts", {})
        for code, criterion in criteria.items():
            basis = criterion["basis"] if "basis" in criterion else rows[criterion["field"]]["source"]
            known[code] = (criterion["score"], basis)
        if until := card["patent"].get("active_in_rf_until"):
            if end <= until:
                years = patent_wait_years(date.fromisoformat(until), date.fromisoformat(end))
                patent_stop = years >= WAIT_STOP
                known["patent"] = (-1 if years >= WAIT_MINUS else 0, card["patent"]["source"])
            else:
                card["patent"] = {**card["patent"],
                                  "text": "Реестровый срок истёк. Нужна повторная проверка блокирующих патентов."}
        if card["patient_funnel"]:
            card["patient_funnel"][-1].update(value=rows["7"]["value"], source=rows["7"]["source"], url=rows["7"]["url"])
    for score in card["molecule_scores"]:
        code = score["code"]
        score["score"], score["basis"] = known.get(code, (None, SCORE_INPUTS[code]))
        criterion = criteria.get(code, {})
        url = (card["patent"].get("url") if code == "patent"
               else criterion.get("url") or rows.get(criterion.get("field"), {}).get("url"))
        if url:
            score["url"] = url
    for number, requirement in FIELD_INPUTS.items():
        if rows[number]["value"] == NOT_STATED:
            rows[number]["needed"] = requirement
    evaluated = len(known)
    total = sum(value for value, _ in known.values()) if known else None
    if revenues and total is not None:
        card["score_scenarios"] = sales_score_scenarios(revenues, total, evaluated)
    decision = development_verdict(total, patent_stop, evaluated)
    if patent_stop:
        decision += f": патентный стоп в РФ до {date.fromisoformat(until):%d.%m.%Y}"
    card["verdict"] = {"text": decision, "total": total, "stop": patent_stop, "evaluated": evaluated}
    score_text = f"Подтверждённая сумма {total:+d}." if known else "Балл не рассчитан."
    score_scenario = next((item["total"] for item in card.get("score_scenarios", []) if item["key"] == "base"), None)
    scenario_text = f" При базовом сценарии продаж сумма {score_scenario:+d}." if score_scenario is not None else ""
    minimum = (f" Для решения по сумме нужно оценить {MIN_ASSESSED_CRITERIA} критериев."
               if evaluated < MIN_ASSESSED_CRITERIA and not patent_stop else "")
    fill("17", f"{decision}. {score_text} Оценено критериев: {evaluated} из {len(MOLECULE_RULES)}.{minimum}{scenario_text}",
         "Сведения сохранённого прогона и методика проекта")
    card["counts"].update(sourced=sum(row["value"] != NOT_STATED for row in rows.values()),
                          not_stated=sum(row["value"] == NOT_STATED for row in rows.values()))
    if coverage := card.get("coverage"):
        card["counts"].update(sourced=coverage["verified"], assumptions=coverage["scenario"],
                              not_stated=coverage["fields"] - coverage["verified"] - coverage["scenario"])
    card["launch_source"] = ("Для выпуска без лицензии учитывается срок патента. Год готовности к запуску неизвестен."
                             if patent_stop else "Нужны срок блокирующего патента и год готовности к запуску.")
    return card


def _clinical_area_pattern(area):
    if _indication(area) in PROSTATE:
        return PROSTATE_TRIAL
    from live_radar import _area_terms

    terms = {term.strip() for term in _area_terms(area or "").values() if term and term.strip()}
    return re.compile("|".join(re.escape(term) for term in sorted(terms)) or r"(?!)", re.I)


def _apply_registry_status(candidate):
    """Статус реестров из досье заменяет быструю проверку прогона — только в представлении, не в сохранённом отчёте."""
    from live_radar import SCREENING

    card = candidate.get("preliminary") or {}
    status = card.get("registry_status") or {}
    if "market" in status:
        candidate["market"] = {**(candidate.get("market") or {}), "status": status["market"],
                               "label": card["registration"]["text"]}
    if "screening" in status:
        candidate["screening"] = status["screening"]
        candidate["screening_label"] = SCREENING[status["screening"]][0]


def add_preliminary_cards(report):
    if report.get("mode") != "area" or report.get("legacy"):
        return report
    try:
        end = date.fromisoformat(report.get("end") or "").isoformat()
    except (TypeError, ValueError):
        return report
    area = report.get("area")
    area_pattern = _clinical_area_pattern(area)
    for candidate in report.get("candidates") or []:
        if candidate.get("name"):
            evidence = (report.get("evidence") or {}).get("candidates", {}).get(candidate["name"])
            candidate["preliminary"] = preliminary_card(candidate, area, end, evidence, area_pattern=area_pattern)
            _apply_registry_status(candidate)
    return report
