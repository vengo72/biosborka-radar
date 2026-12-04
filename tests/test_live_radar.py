"""Поиск радара приложения на синтетических записях: имена кандидатов, отбор по реестрам, отчёт, хранение.

Сеть не используется: сбор источников и проверка по ГРЛС подменяются.
"""
import json
import os
import re
import time
from datetime import date
from pathlib import Path

import openpyxl
import pytest

import live_radar

PATENT_COVERAGE = [
    {"id": "ru_eapo", "source": "ЕАПВ", "country": "ru", "state": "ok", "label": "обработан", "records": 0, "errors": [], "notes": []},
    {"id": "ru_rospatent", "source": "Роспатент", "country": "ru", "state": "needs_key", "label": "нужен API-ключ", "records": 0, "errors": [], "notes": []},
    {"id": "ru_google_patents", "source": "Google Patents", "country": "ru", "state": "blocked", "label": "недоступен", "records": 0, "errors": [], "notes": []},
    {"id": "ru_fips", "source": "ФИПС", "country": "ru", "state": "needs_number", "label": "нужен номер патента", "records": 0, "errors": [], "notes": []},
]
WINDOW = {"start": "2026-11-22", "end": "2026-11-28"}


def trial(source, record_id, drugs, day="2026-11-24", study_type="INTERVENTIONAL"):
    return {"source": source, "record_id": record_id, "url": "https://example.org/" + record_id,
            "title": "Исследование " + record_id, "record_type": "trial", "dates": {"updated": day},
            "extra": {"study_type": study_type, "drug_interventions": drugs, "phase": "PHASE3"}}


def record(source, record_id, kind, day, **extra):
    return {"source": source, "record_id": record_id, "url": "https://example.org/" + record_id,
            "title": "Запись " + record_id, "record_type": kind, "dates": {kind: day}, "extra": extra}


def grls_row(inn, trade):
    return {"source": "ru_grls", "record_id": trade, "url": "https://example.org/grls/" + trade, "title": trade,
            "record_type": "approval", "dates": {"registration": "2020-01-01"},
            "extra": {"inn": inn, "trade_name": trade}}


def candidate(name, **extra):
    base = {"key": live_radar._normalize(name), "name": name, "candidate_id": None, "russian_names": [],
            "code_name": bool(re.search(r"\d", name)), "studies": [], "approvals": []}
    base.update(extra)
    return base


# --- Названия кандидатов -----------------------------------------------------

@pytest.mark.parametrize("raw, expected", [
    ("Tulmimetostat DL1 QD", "Tulmimetostat"),
    ("JSB462 Dose 2 QD", "JSB462"),
    ("Tulmimetostat Doses 1 or 2 QD", "Tulmimetostat"),
    ("Leuprolide Open Label", "Leuprolide"),
    ("Zanzalintinib 200 mg QD", "Zanzalintinib"),
    ("Exampledrug 0,5 %", None),   # запятая — это список названий, а не одно название
    ("Drug (I-DXd)", "Drug"),
    ("Lutetium (177Lu) vipivotide tetraxetan", "Lutetium vipivotide tetraxetan"),
    ("Docetaxel", "Docetaxel"),
    ("AZD2275", "AZD2275"),
    ("N-803", "N-803"),
    ("Rescue Medication", None),
    ("DDI Probe Cocktail", None),
    ("Matching Placebo", None),
    ("Standard of Care Anticancer Therapies", None),
    ("Placebo Dose 1", None),
    ("Cohort 1", None),
    ("25 mg", None),
    ("A", None),
    ("Препарат, с запятой", None),
    ("", None),
    (None, None),
    # соль в конце названия не делает отдельного кандидата
    ("Pemetrexed Disodium", "Pemetrexed"),
    ("Duloxetine Hydrochloride", "Duloxetine"),
    ("Cabozantinib S-malate", "Cabozantinib"),
    ("Abiraterone Acetate", "Abiraterone"),
    ("Potassium Chloride", "Potassium Chloride"),
    # китайский и японский реестры пишут лекарственную форму рядом с кодом препарата
    ("注射用JNJ-98768111", "JNJ-98768111"),
    ("HRS-1738注射液", "HRS-1738"),
    ("注射用BL-M08D1", "BL-M08D1"),
    ("盐酸利多卡因", "盐酸利多卡因"),
    # процедуры и обследования из реального прогона 04.12.2026
    ("Interview", None),
    ("Interviews", None),
    ("Physical Examination", None),
    ("Laser Surgery", None),
    ("ADT", None),
    ("PET imaging", None),
    ("Electronic Health Record Review", None),
    ("Questionnaire Administration", None),
])
def test_candidate_name_strips_arm_labels_and_drops_non_drugs(raw, expected):
    assert live_radar._candidate_name(raw) == expected


def test_typed_interventions_read_jrct_string():
    text = ("DRUG: LY4257496 Administered IV DRUG: Standard of Care Anticancer Therapies Fulvestrant, Imlunestrant, "
            "Capecitabine DIAGNOSTIC_TEST: LY4257529 Administered IV at select sites (Study Arms) Experimental: "
            "LY4257496 Phase 1a Dose Escalation (Cohort A1)")
    names = [name for name in map(live_radar._candidate_name, live_radar._typed_interventions(text)) if name]
    assert names == ["LY4257496", "Imlunestrant", "Capecitabine"]


def test_molecule_names_come_from_interventions_and_approved_ingredients():
    assert live_radar._molecule_names(trial("us_clinicaltrials", "NCT1", ["A", "B"])) == ["A", "B"]
    jp = trial("jp_jrct", "jRCT1", [])
    jp["extra"]["intervention"] = "DRUG: LY4257496 Administered IV DEVICE: Coil"
    assert live_radar._molecule_names(jp) == ["LY4257496"]
    approved = record("jp_pmda", "p1", "approval", "2026-11-25", active_ingredient="Newapproved; Other")
    assert live_radar._molecule_names(approved) == ["Newapproved", "Other"]
    # Реестр с типами вмешательств: пустой список препарата — приговор, общий перечень его не заменяет.
    screening = trial("us_clinicaltrials", "NCT9", [])
    screening["extra"]["interventions"] = ["Electronic Health Record Review", "Survey Administration"]
    assert live_radar._molecule_names(screening) == []


def test_area_candidates_merge_spellings_and_arm_labels_and_know_dossiers():
    rows = [
        trial("us_clinicaltrials", "NCT1", ["Tulmimetostat DL1 QD", "docetaxel", "Rescue Medication"]),
        trial("us_clinicaltrials", "NCT2", ["tulmimetostat DL2 QD", "Docetaxel"]),
        trial("us_clinicaltrials", "NCT3", ["Abiraterone Acetate"]),
        trial("us_clinicaltrials", "NCT4", []),
        record("jp_pmda", "p1", "approval", "2026-11-25", active_ingredient="Tulmimetostat"),
    ]
    rows[3]["extra"]["interventions"] = ["Interview", "Laser Surgery"]
    candidates = live_radar._area_candidates(rows)
    by_name = {item["name"]: item for item in candidates}
    assert [item["name"] for item in candidates] == ["Tulmimetostat", "Docetaxel", "Abiraterone"]
    assert len(by_name["Tulmimetostat"]["studies"]) == 2 and len(by_name["Tulmimetostat"]["approvals"]) == 1
    assert by_name["Tulmimetostat"]["code_name"] is False and by_name["Tulmimetostat"]["candidate_id"] is None
    abiraterone = by_name["Abiraterone"]
    assert abiraterone["candidate_id"] == "abiraterone" and abiraterone["russian_names"] == ["абиратерон"]
    assert by_name["Docetaxel"]["russian_names"] == ["Доцетаксел"]


# --- Регистрация по ГРЛС -------------------------------------------------------

@pytest.mark.parametrize("name, spelled", [
    ("docetaxel", "доцетаксел"), ("prednisone", "преднизон"), ("nivolumab", "ниволумаб"),
    ("darolutamide", "даролутамид"), ("enzalutamide", "энзалутамид"), ("enfortumab vedotin", "энфортумаб ведотин"),
])
def test_russian_spelling_follows_inn_letters(name, spelled):
    assert live_radar._russian_guesses(name) == [spelled]


def test_russian_guess_is_not_made_for_codes_and_short_names():
    assert live_radar._russian_guesses("AZD2275") == [] and live_radar._russian_guesses("N-803") == []
    assert live_radar._russian_guesses("Other") == []


def fake_grls(monkeypatch, answers, failed=()):
    calls = []

    answers = {key.casefold(): value for key, value in answers.items()}   # ГРЛС не различает регистр запроса
    failed = {term.casefold() for term in failed}

    def collect(root, source, term, scope, limit):
        assert source == "ru_grls"
        calls.append(term)
        return answers.get(term.casefold(), ([], live_radar._source_status(
            "ru_grls", "failed" if term.casefold() in failed else "ok")))

    monkeypatch.setattr(live_radar, "_collect", collect)
    return calls


def test_registration_confirms_russian_inn_only_by_an_exact_grls_hit(monkeypatch, tmp_path):
    calls = fake_grls(monkeypatch, {"доцетаксел": ([grls_row("доцетаксел", "Доцетаксел-ТЛЗ")],
                                                   live_radar._source_status("ru_grls", "ok", 1))})
    market = live_radar._registration(tmp_path, candidate("Docetaxel"), {})
    assert market["status"] == "registered" and market["label"] == "Зарегистрирован в РФ"
    # Один запрос по русскому написанию: ГРЛС не ищет по латинскому МНН, второй запрос был бы пустым.
    assert market["searched"] == ["доцетаксел"] and calls == ["доцетаксел"]
    assert market["records"] == [{"title": "Доцетаксел-ТЛЗ", "url": "https://example.org/grls/Доцетаксел-ТЛЗ",
                                  "inn": "доцетаксел"}]


def test_registration_does_not_conclude_absence_from_a_guessed_spelling(monkeypatch, tmp_path):
    fake_grls(monkeypatch, {})
    market = live_radar._registration(tmp_path, candidate("Leuprolide"), {})
    assert market["status"] == "not_confirmed" and market["searched"] == ["леупролид"]


def test_registration_trusts_absence_only_for_a_dictionary_inn(monkeypatch, tmp_path):
    fake_grls(monkeypatch, {})
    # Кодовое название в ГРЛС не встречается, даже если препарат зарегистрирован под МНН или торговым
    # именем (радий-223 в России — «Ксофиго»): отсутствие записи по коду ничего не доказывает.
    code = live_radar._registration(tmp_path, candidate("Radium-223"), {})
    assert (code["status"], code["searched"]) == ("not_confirmed", ["Radium-223"])
    assert code["label"] == live_radar.REGISTRATION_LABELS["not_confirmed"]
    known = candidate("Abiraterone", russian_names=["абиратерон"])
    assert live_radar._registration(tmp_path, known, {})["status"] == "not_found"
    # Русское МНН из словаря важнее догадки о написании.
    assert live_radar._registration(tmp_path, candidate("Docetaxel", russian_names=["доцетаксел"]), {})["searched"] == [
        "доцетаксел"]


def test_registration_reports_site_failure_and_reuses_cached_queries(monkeypatch, tmp_path):
    calls = fake_grls(monkeypatch, {}, failed=("AZD2275",))
    cache = {}
    assert live_radar._registration(tmp_path, candidate("AZD2275"), cache)["status"] == "error"
    assert live_radar._registration(tmp_path, candidate("AZD2275"), cache)["status"] == "error"
    assert calls == ["AZD2275"]


def test_merged_state_keeps_blocking_states_and_does_not_hide_them_behind_a_failure():
    assert live_radar._merged_state(["needs_key", "needs_key"]) == "needs_key"
    assert live_radar._merged_state(["blocked", "blocked"]) == "blocked"
    assert live_radar._merged_state(["needs_number"] * 3) == "needs_number"
    assert live_radar._merged_state(["ok", "ok"]) == "ok"
    assert live_radar._merged_state(["ok", "failed"]) == "partial"
    assert live_radar._merged_state(["failed", "needs_key"]) == "failed"
    assert live_radar._merged_state(["needs_key", "needs_number"]) == "needs_key"


# --- Патенты и отбор ------------------------------------------------------------

def test_active_patents_need_name_in_title_active_status_and_number():
    patents = [
        {"number": "036226", "title": "Композиция на основе наночастиц доцетаксела-альбумина", "title_en": None,
         "status": "ACTIVE", "status_ru": None, "number_confirmed": True},
        {"number": "033374", "title": "Композиции энзалутамида", "title_en": "Enzalutamide", "status": "INACTIVE",
         "status_ru": None, "number_confirmed": True},
        {"number": "x", "title": "Доцетаксел", "status": "ACTIVE", "status_ru": None, "number_confirmed": False},
        {"number": "040001", "title": "Способ получения", "title_en": "Docetaxel", "status": "ACTIVE",
         "status_ru": "Прекратил действие", "number_confirmed": True},
        {"number": "050001", "title": "Способ лечения", "title_en": "Docetaxelin", "status": "ACTIVE",
         "status_ru": None, "number_confirmed": True},
    ]
    active = live_radar._active(patents, ["Docetaxel", "доцетаксел"])
    assert [patent["number"] for patent in active] == ["036226"]


def test_patent_rows_deduplicate_and_take_official_status_from_fips():
    eapo = {"source": "ru_eapo", "record_id": "040001", "record_type": "patent", "title": "Патент",
            "url": "https://example.org/1", "dates": {"validity_end": "2030-01-01"},
            "extra": {"patent_no": "040001", "territory": "RU", "status": "ACTIVE"}}
    fips = {"source": "ru_fips", "record_id": "040001", "record_type": "patent", "title": "Патент",
            "url": "https://example.org/2", "dates": {},
            "extra": {"patent_no": "040001", "status": "Действует", "status_ru": "Действует"}}
    patents = live_radar._patent_rows([eapo, dict(eapo, record_id="dup")], [fips])
    assert len(patents) == 1 and patents[0]["number_confirmed"] and patents[0]["status_ru"] == "Действует"
    assert patents[0]["validity_end"] == "2030-01-01"


def test_screening_status_follows_methodology_order():
    cleared = {"market": {"status": "not_found"}, "checked_patents": True, "active_patents": [],
               "patent_sources": PATENT_COVERAGE}
    assert live_radar.screening_status(cleared) == "cleared"
    assert live_radar.screening_status(dict(cleared, active_patents=[{"number": "1"}])) == "active_patents"
    assert live_radar.screening_status(dict(cleared, patent_sources=PATENT_COVERAGE[1:])) == "patent_review"
    assert live_radar.screening_status(dict(cleared, checked_patents=False)) == "patent_review"
    assert live_radar.screening_status({"market": {"status": "not_confirmed"}}) == "unconfirmed"
    assert live_radar.screening_status({"market": {"status": "registered"}}) == "registered"
    assert live_radar.screening_status({"market": {"status": "skipped"}}) == "skipped"
    assert live_radar.screening_status({"market": {"status": "error"}}) == "error"
    assert live_radar.screening_status({}) == "skipped"


def test_progress_snapshot_is_a_copy():
    progress = live_radar.Progress()
    progress.stage("Проверяем регистрацию")
    progress.source(live_radar._source_status("ru_grls", "ok", 3))
    snapshot = progress.snapshot()
    assert snapshot["stage"] == "Проверяем регистрацию" and snapshot["sources"][0]["records"] == 3
    snapshot["sources"].clear()
    assert len(progress.snapshot()["sources"]) == 1


# --- Отчёт о прогоне -------------------------------------------------------------

def test_scan_reads_chinese_sites_only_from_delivered_raw(monkeypatch, tmp_path):
    """Китайские реестры закрыты для прямых запросов: без доставки — «нужна выгрузка», с доставкой — разбор."""
    calls = []

    def collect(root, source, term, scope, limit):
        calls.append((source, term, scope))
        return [], live_radar._source_status(source, "ok", 0)

    monkeypatch.setattr(live_radar, "_collect", collect)
    data_root, translations = tmp_path / "data", {"zh": "前列腺癌", "ru": "рак предстательной железы", "ja": "前立腺がん"}
    start, end = date(2026, 11, 22), date(2026, 11, 28)
    _, statuses = live_radar._scan(tmp_path / "raw", data_root, "prostate cancer", start, end, translations=translations)
    waiting = [item for item in statuses if item["state"] == "needs_browser"]
    assert [item["id"] for item in waiting] == ["cn_chictr", "cn_cde", "cn_chinadrugtrials"]
    assert "browser-input\\cn_chictr\\前列腺癌" in waiting[0]["notes"][0]
    assert "browser/cn_cde.deliver.js" in waiting[1]["notes"][0]
    assert not [call for call in calls if call[0].startswith("cn_")]

    for source, folder in (("cn_chictr", "前列腺癌"), ("cn_cde", "latest"), ("cn_chinadrugtrials", "前列腺癌")):
        (data_root / "browser-input" / source / folder).mkdir(parents=True)
    _, statuses = live_radar._scan(tmp_path / "raw", data_root, "prostate cancer", start, end, translations=translations)
    delivered = {source: Path(scope["from_dir"]).relative_to(data_root / "browser-input").as_posix()
                 for source, term, scope in calls if source.startswith("cn_")}
    assert delivered == {"cn_chictr": "cn_chictr/前列腺癌", "cn_cde": "cn_cde/latest",
                         "cn_chinadrugtrials": "cn_chinadrugtrials/前列腺癌"}
    assert not [item for item in statuses if item["state"] == "needs_browser"]
    assert next(item for item in statuses if item["id"] == "cn_nmpa")["state"] == "blocked"   # закрыт и без доставки


def fake_world(monkeypatch, records, sources, grls):
    scan_calls = []

    def scan(root, data_root, term, start, end, **options):
        scan_calls.append((term, start.isoformat(), end.isoformat(), options.get("translations")))
        return records, sources

    monkeypatch.setattr(live_radar, "_scan", scan)
    fake_grls(monkeypatch, grls)
    monkeypatch.setattr(live_radar, "_patents_for",
                        lambda root, names: ([], [dict(item) for item in PATENT_COVERAGE]))
    return scan_calls


def test_discover_writes_report_with_meta_screening_and_excel(tmp_path, monkeypatch):
    records = [
        trial("us_clinicaltrials", "NCT1", ["Exampledrug", "Matching Placebo"]),
        trial("us_clinicaltrials", "NCT2", ["exampledrug", "Docetaxel"]),
        trial("us_clinicaltrials", "NCT3", ["AZD2275 Dose 1 QD"]),
        trial("us_clinicaltrials", "NCT4", ["Nothingdrug"], study_type="OBSERVATIONAL"),
        trial("us_clinicaltrials", "NCT5", []),   # вмешательства есть, препарата среди них нет
        trial("jp_jrct", "jRCT1", ["Olddrug"], day="2026-10-01"),
        trial("jp_jrct", "jRCT2", ["=1+1"]),
        record("jp_pmda", "p1", "approval", "2026-11-25", active_ingredient="Newapproved"),
        record("ru_zakupki", "z1", "purchase", "2026-11-26"),
        record("ru_zakupki", "z2", "purchase", "2026-11-01"),
    ]
    next(row for row in records if row["record_id"] == "jRCT2")["title"] = "=1+1"   # текст с «=» не должен стать формулой Excel
    next(row for row in records if row["record_id"] == "NCT5")["extra"]["interventions"] = [
        "Interview", "Electronic Health Record Review"]
    sources = [live_radar._source_status("us_clinicaltrials", "partial", 4), live_radar._source_status("jp_pmda", "ok", 1)]
    scan_calls = fake_world(monkeypatch, records, sources,
                            {"доцетаксел": ([grls_row("доцетаксел", "Доцетаксел")], live_radar._source_status("ru_grls", "ok", 1))})
    data_root, reports = tmp_path / "data", tmp_path / "Отчёты"
    progress = live_radar.Progress()

    report = live_radar.discover({"area": "Рак предстательной железы", **WINDOW}, data_root, reports, progress)

    assert scan_calls == [("prostate cancer", "2026-11-22", "2026-11-28", live_radar.PROSTATE)]
    assert re.fullmatch(r"[a-f0-9]{32}", report["id"]) and report["created"][:10] == date.today().isoformat()
    assert (report["mode"], report["area"], report["start"], report["end"]) == (
        "area", "Рак предстательной железы", WINDOW["start"], WINDOW["end"])
    assert [study["id"] for study in report["studies"]] == ["NCT1", "NCT2", "NCT3", "jRCT2"]  # вне периода, наблюдательные и без препарата — нет
    assert report["trials_skipped"] == 2
    assert [item["id"] for item in report["other_records"]] == ["p1", "z1"]
    by_name = {item["name"]: item for item in report["candidates"]}
    # Кодовое название не доказывает отсутствие регистрации: шорт-лист пуст, патенты всё равно проверены.
    assert [item["name"] for item in report["candidates"]] == ["Exampledrug", "AZD2275", "Newapproved", "Docetaxel"]
    assert by_name["AZD2275"]["screening"] == "unconfirmed" and report["shortlist"] == []
    assert by_name["AZD2275"]["screening_label"] == live_radar.SCREENING["unconfirmed"][0]
    assert by_name["AZD2275"]["market"]["searched"] == ["AZD2275"] and by_name["AZD2275"]["checked_patents"] is True
    assert by_name["Exampledrug"]["screening"] == "unconfirmed" and len(by_name["Exampledrug"]["studies"]) == 2
    assert [study["candidates"] for study in by_name["Exampledrug"]["studies"]] == [["Exampledrug"], ["Docetaxel", "Exampledrug"]]
    assert by_name["Docetaxel"]["screening"] == "registered" and by_name["Docetaxel"]["russian_names"] == ["Доцетаксел"]
    assert [item["id"] for item in report["sources"]] == [
        "us_clinicaltrials", "jp_pmda", "ru_grls", "ru_eapo", "ru_rospatent", "ru_google_patents", "ru_fips"]
    grls = next(item for item in report["sources"] if item["id"] == "ru_grls")
    assert grls["records"] == 1 and "проверено кандидатов: 4" in grls["notes"][0]
    assert progress.snapshot()["stage"].startswith("Патенты:")

    saved = json.loads((data_root / "runs" / report["id"] / "report.json").read_text(encoding="utf-8"))
    assert saved["candidates"] == report["candidates"] and saved["excel_name"] == report["excel_name"]
    assert report["excel_name"] == "Радар_Рак предстательной железы_2026-11-22_2026-11-28.xlsx"
    assert (reports / report["excel_name"]).is_file()
    book = openpyxl.load_workbook(data_root / "cards" / report["excel"])
    assert book.sheetnames == ["Рейтинг", "Шорт-лист", "Кандидаты", "Исследования", "Патентные документы", "Источники"]
    assert book["Рейтинг"]["A1"].value == "Рейтинг лекарственных кандидатов"
    assert book["Рейтинг"].max_row == 4 + len(report["candidates"])
    assert book["Шорт-лист"].max_row == 1          # только заголовок: подтверждённого отсутствия регистрации нет
    assert [cell.value for cell in book["Кандидаты"][2]][:3] == [
        "Exampledrug", live_radar.SCREENING["unconfirmed"][0], 2]
    formula_like = [cell for row in book["Исследования"].iter_rows() for cell in row if cell.value == "=1+1"]
    assert formula_like and all(cell.data_type == "s" for cell in formula_like)


def test_discover_respects_limits_and_builds_dossier_cards(tmp_path, monkeypatch):
    names = ["Abiraterone", "DRG0002", "DRG0003", "DRG0004", "Enzalutamide"]
    records = [trial("us_clinicaltrials", f"NCT{index}", [name]) for index, name in enumerate(names, 1)]
    fake_world(monkeypatch, records, [], {})
    monkeypatch.setattr(live_radar, "REGISTRATION_LIMIT", 3)
    monkeypatch.setattr(live_radar, "PATENT_LIMIT", 1)
    report = live_radar.discover({"area": "Рак предстательной железы", **WINDOW}, tmp_path / "data", None)
    by_name = {item["name"]: item for item in report["candidates"]}
    # проверка регистрации — у первых трёх по порядку; патенты — только у первого без регистрации:
    # сначала с русским МНН из словаря (отсутствие подтверждено), потом с кодовым названием
    assert sorted((name, item["screening"]) for name in by_name if (item := by_name[name])) == [
        ("Abiraterone", "cleared"), ("DRG0002", "unconfirmed"), ("DRG0003", "unconfirmed"),
        ("DRG0004", "skipped"), ("Enzalutamide", "skipped")]
    assert by_name["Abiraterone"]["checked_patents"] is True and by_name["DRG0002"]["checked_patents"] is False
    assert by_name["DRG0004"]["market"]["searched"] == [] and report["limits"] == {"registration": 3, "patents": 1}
    assert report["shortlist"] == []
    for name in ("Abiraterone", "Enzalutamide"):
        card = by_name[name]["card"]
        assert card["verdict"]["text"] == "Отложить рекомендацию" and card["verdict"]["evaluated"] == 8
        assert card["reference"]["blocks"]["A"] == "Проверенность источника" and len(card["block_titles"]) == 5
        assert card["rows"][-1]["number"] == "17" and len(card["rows"]) == 19
        book = openpyxl.load_workbook(tmp_path / "data" / "cards" / card["file"])
        assert book.sheetnames == ["Карточка", "Исследования", "Оценка молекулы", "Правила"]


def test_discover_validates_input(tmp_path, monkeypatch):
    fake_world(monkeypatch, [], [], {})
    for payload in ({"area": "x", **WINDOW}, {"area": "Рак", "start": "2026-11-28", "end": "2026-11-22"},
                    {"area": "Рак", "start": "", "end": "2026-11-28"}, {"area": "Рак (запрос); drop", **WINDOW}):
        with pytest.raises(ValueError):
            live_radar.discover(payload, tmp_path)


def test_search_builds_card_for_dossier_molecule(tmp_path, monkeypatch):
    records = [trial("us_clinicaltrials", "NCT1", ["Abiraterone Acetate", "Placebo"]),
               trial("us_clinicaltrials", "NCT2", ["Otherdrug"])]
    scan_calls = fake_world(monkeypatch, records, [live_radar._source_status("us_clinicaltrials", "ok", 2)], {})
    reports = tmp_path / "Отчёты"
    report = live_radar.search({"molecule": "abiraterone", **WINDOW}, tmp_path / "data", reports)
    assert scan_calls == [("abiraterone", "2026-11-22", "2026-11-28", {"en": "abiraterone", "ru": "абиратерон"})]
    assert (report["mode"], report["name"], report["title"]) == ("molecule", "абиратерон", "Абиратерона ацетат (абиратерон)")
    assert [study["id"] for study in report["studies"]] == ["NCT1"]
    card = report["card"]
    assert card["verdict"]["text"] == "Отложить рекомендацию" and card["dossier_as_of"] == "2026-12-03"
    assert {study["status"] for study in card["studies"]} == {"опорное", "поддерживающее"}
    name = f"Карточка_абиратерон_{date.today().isoformat()}.xlsx"
    assert card["file_name"] == name and (tmp_path / "data" / "cards" / card["file"]).is_file() and (reports / name).is_file()
    saved = json.loads((tmp_path / "data" / "runs" / report["id"] / "report.json").read_text(encoding="utf-8"))
    assert saved["card"]["verdict"] == card["verdict"] and saved["card_file"] == card["file"]
    old_card = {**card, "verdict": {"text": "рекомендовать к разработке", "total": 6}}
    old_card.pop("assessment")
    assert live_radar.refresh_saved_dossier(old_card, "abiraterone")["verdict"] == card["verdict"]
    assert old_card["verdict"]["total"] == 6


def test_search_rejects_molecule_without_dossier(tmp_path, monkeypatch):
    fake_world(monkeypatch, [], [], {})
    with pytest.raises(ValueError, match="досье"):
        live_radar.search({"molecule": "docetaxel", **WINDOW}, tmp_path)


# --- Хранение ----------------------------------------------------------------------

def test_prune_keeps_reports_and_removes_old_raw_data(tmp_path):
    old, new, unfinished = (tmp_path / "runs" / name for name in ("a", "b", "c"))
    for folder in (old, new, unfinished):
        (folder / "area" / "raw-store").mkdir(parents=True)
    for folder in (old, new):
        (folder / "report.json").write_text("{}", encoding="utf-8")
    past = time.time() - 10 * 86400
    os.utime(old / "report.json", (past, past))
    os.utime(unfinished, (past, past))
    live_radar.prune_runs(tmp_path)
    assert (old / "report.json").is_file() and not (old / "area").exists()
    assert (new / "area" / "raw-store").is_dir() and (new / "report.json").is_file()
    assert not unfinished.exists()


def test_report_filename_and_copy(tmp_path):
    assert live_radar.report_filename("Радар", 'Рак: "предстательной"/железы?', "2026-11-22") == (
        "Радар_Рак предстательнойжелезы_2026-11-22.xlsx")
    source = tmp_path / "source.xlsx"
    source.write_bytes(b"x")
    assert live_radar._copy_report(source, None, "Итог.xlsx") == "Итог.xlsx"
    first = live_radar._copy_report(source, tmp_path / "Отчёты", "Итог.xlsx")
    second = live_radar._copy_report(source, tmp_path / "Отчёты", "Итог.xlsx")
    assert first == "Итог.xlsx" and second != first and len(list((tmp_path / "Отчёты").iterdir())) == 2


def test_dossiers_and_areas_lists():
    assert [item["id"] for item in live_radar.dossiers()] == ["abiraterone", "olaparib", "enzalutamide"]
    assert live_radar.areas()[0] == "Рак предстательной железы" and "Онкология" in live_radar.areas()
