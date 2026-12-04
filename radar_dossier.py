"""Предварительные карточки по данным, сохранённым в прогоне радара."""

import json
import re
from datetime import date
from functools import lru_cache
from pathlib import Path
from unicodedata import normalize

from radar_evidence import GENERIC, PROSTATE, publication_findings
from src.molecule_card import economics
from src.molecule_card.card import BLOCK_TITLES, MOLECULE_RULES, NOT_STATED, RETENTION_HORIZON, build_card, fmt_num

VERDICT_ORDER = {"рекомендовать к разработке": 0, "условно, нишевый потенциал": 1, "не включать": 2}
PRIORITY_MAX = 10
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


def _reviewed_study(sources, name, year):
    return next((study for study in sources.get("studies", [])
                 if study["year"] <= year and name.casefold() in {key.casefold() for key in study["names"]}), None)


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
    rows = []
    for index, candidate in enumerate(candidates):
        card = candidate.get("card") or {}
        verdict = card.get("verdict") if area and _indication((card.get("molecule") or {}).get("nosology")) == area else None
        order = VERDICT_ORDER.get(str((verdict or {}).get("text", "")).casefold().split(":", 1)[0])
        if order is None or type(verdict.get("total")) not in (int, float):
            verdict = None
            order = 3
        preliminary = (candidate.get("preliminary") or {}).get("verdict") or {}
        market = (candidate.get("market") or {}).get("status")
        shortlisted = bool(verdict and order <= 1 and market == "not_found" and candidate.get("screening") == "cleared")
        if market == "registered":
            decision, group = "Вне отбора: зарегистрирован в РФ", 3
        elif shortlisted or (verdict and order == 2):
            decision, group = verdict["text"], 0 if shortlisted else 2
        elif market not in {"not_found"}:
            decision, group = "Нужно подтвердить статус в РФ", 1
        elif candidate.get("screening") != "cleared":
            decision, group = "Нужно проверить патенты", 1
        else:
            decision, group = "Нужны данные для решения", 1
        evidence = (candidate.get("preliminary") or {}).get("evidence") or {}
        priority = (candidate.get("preliminary") or {}).get("priority") or screening_priority(candidate, evidence)
        rows.append({"index": index, "verdict": verdict, "order": order, "group": group,
                     "shortlisted": shortlisted, "text": decision,
                     "total": verdict["total"] if verdict else preliminary.get("total") if preliminary.get("evaluated") else None,
                     "evaluated": None if verdict else preliminary.get("evaluated"),
                     "publications": len(evidence.get("publications") or []), "priority": priority})
    rows.sort(key=lambda row: (row["group"], row["order"] if row["shortlisted"] else 0,
                               -(row["total"] or 0) if row["shortlisted"] else 0,
                               -(row["priority"]["total"] or 0) if row["group"] == 1 else 0,
                               candidates[row["index"]]["name"].casefold()))
    for place, row in enumerate(rows, 1):
        row["place"] = place if row["shortlisted"] else None
    return rows


def preliminary_card(candidate, area, end, evidence=None):
    """Заполнить стандартную карточку фактами из среза и отдельно указать покрытие баллов."""
    card = build_card({"molecule": {"inn": candidate["name"], "nosology": area}, "as_of": end})
    card["block_titles"] = BLOCK_TITLES
    card["reference"] = {"molecule_rules": MOLECULE_RULES}
    card["preliminary"] = True
    card["priority"] = screening_priority(candidate, evidence)
    rows = {row["number"]: row for row in card["rows"]}
    name = candidate["name"]
    sources = _reviewed_sources().get("prostate", {}) if _indication(area) in PROSTATE and not GENERIC.search(name) else {}
    reviewed = _reviewed_study(sources, name, int(end[:4]))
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
    for paper in (evidence or {}).get("publications", []):
        for finding in publication_findings(paper):
            quote = finding["quote"]
            if not _mentions(quote, name) and not _named_in_title(name, paper):
                continue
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
                    known["efficacy"] = (1, source)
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
    product = next((item for item in sources.get("products", [])
                    if name.casefold() in {alias.casefold() for alias in item["names"]}), None)
    if product:
        for number, value in product["fields"].items():
            fill(number, value, product["source"])
            rows[number]["url"] = product["url"]
        if product.get("composition_known"):
            known["composition"] = (1, product["source"])
    card["patient_funnel"], card["patient_scenario"] = _patient_funnel(sources, name, duration_findings)
    if card["patient_funnel"]:
        pool = card["patient_funnel"][-1]
        fill("7", pool["value"], pool.get("source") or "Годовые старты и длительность лечения сверяются по источникам.")
    for score in card["molecule_scores"]:
        score["score"], score["basis"] = known.get(score["code"], (None, SCORE_INPUTS[score["code"]]))
    for number, requirement in FIELD_INPUTS.items():
        if rows[number]["value"] == NOT_STATED:
            rows[number]["needed"] = requirement
    total = sum(value for value, _ in known.values()) if known else None
    decision = "Отложить рекомендацию"
    card["verdict"] = {"text": decision, "total": total, "stop": False, "evaluated": len(known)}
    score_text = f"Предварительная сумма {total:+d}." if known else "Балл не рассчитан."
    fill("17", f"{decision}. {score_text} Оценено критериев: {len(known)} из {len(MOLECULE_RULES)}.",
         "Сведения сохранённого прогона и методика проекта")
    card["counts"].update(sourced=sum(row["value"] != NOT_STATED for row in rows.values()),
                          not_stated=sum(row["value"] == NOT_STATED for row in rows.values()))
    card["launch_source"] = "Нужны срок блокирующего патента и год готовности к запуску."
    return card


def add_preliminary_cards(report):
    if report.get("mode") != "area" or report.get("legacy"):
        return report
    try:
        end = date.fromisoformat(report.get("end") or "").isoformat()
    except (TypeError, ValueError):
        return report
    for candidate in report.get("candidates") or []:
        if candidate.get("name"):
            evidence = (report.get("evidence") or {}).get("candidates", {}).get(candidate["name"])
            candidate["preliminary"] = preliminary_card(candidate, report.get("area"), end, evidence)
    return report
