import json
from io import BytesIO

from openpyxl import load_workbook

import radar_app
import radar_evidence
import live_radar
import radar_registration
from radar_dossier import preliminary_card, ranking_rows, screening_priority


def test_project_ranking_requires_russian_registration_and_patent_checks():
    label = "рекомендовать к разработке"
    doss = {"molecule": {"nosology": "Рак предстательной железы: пример"},
            "verdict": {"text": label, "total": 5, "evaluated": 10}}
    report = {"area": "РПЖ", "candidates": [
        {"name": "Registered", "market": {"status": "registered"}, "card": doss},
        {"name": "Unknown", "market": {"status": "not_confirmed"}, "card": doss},
        {"name": "Qualified", "market": {"status": "not_found"}, "screening": "cleared", "card": doss},
        {"name": "Patent review", "market": {"status": "not_found"}, "screening": "patent_review", "card": doss},
        {"name": "Sparse", "preliminary": {"verdict": {"total": 0, "evaluated": 0}}},
        {"name": "Below threshold", "market": {"status": "not_found"}, "screening": "cleared",
         "preliminary": {"verdict": {"text": label, "total": 4, "evaluated": 10}}},
    ]}
    rows = ranking_rows(report)
    assert [row["index"] for row in rows if row["shortlisted"]] == [2]
    assert rows[-1]["text"] == "Вне отбора: зарегистрирован в РФ" and rows[-1]["place"] is None
    assert rows[-1]["verdict"]["text"] == label
    assert next(row for row in rows if row["index"] == 4)["total"] is None


def test_clinical_profile_and_course_estimates_keep_registration_gate():
    def candidate(name, phase, market=None, indication="prostate cancer"):
        return {"name": name, "market": market or {},
                "studies": [{"id": name, "title": f"{name} in {indication}", "phase": phase}]}

    report = {"id": "a" * 32, "mode": "area", "area": "РПЖ", "start": "2026-11-27", "end": "2026-12-03",
              "sources": [], "studies": [], "candidates": [
                  candidate("Sacituzumab tirumotecan", "PHASE2"),
                  candidate("Lutetium Lu 177 Vipivotide Tetraxetan", "PHASE3"),
                  candidate("Ifinatamab deruxtecan", "PHASE3"),
                  candidate("Pluvicto", "PHASE2"),
                  candidate("Examplemab", "PHASE3", indication="breast cancer"),
                  candidate("RO7656594", "PHASE3", {"status": "registered"}),
              ]}
    view = radar_app.report_view(report)
    assert all(row["place"] is None for row in view["ranking"])
    pluvicto = next(row for row in view["ranking"] if row["index"] == 3)
    ifinatamab = next(row for row in view["ranking"] if row["index"] == 2)
    assert (pluvicto["group"], pluvicto["total"], pluvicto["evaluated"], pluvicto["scenario_total"]) == (2, 0, 11, 1)
    assert pluvicto["verdict"]["stop"] and not pluvicto["use_full_score"]
    assert pluvicto["clinical"]["result"]["kind"] == "survival"
    assert "52,7 %" in pluvicto["clinical"]["safety"]["detail"]
    # Патент ифинатамаба действует в РФ до 2033 г.: минус, но не стоп; регистрация из досье допуск не заменяет.
    assert (ifinatamab["group"], ifinatamab["clinical"]["result"]["kind"], ifinatamab["total"]) == (2, "response", -2)
    assert ifinatamab["verdict"]["stop"] is False and ifinatamab["evaluated"] == 11
    assert "10.10.2033" in view["candidates"][2]["preliminary"]["patent"]["text"]
    safety = view["candidates"][2]["preliminary"]["clinical_profile"]["safety"]
    assert "66 (45 %)" in safety["detail"] and "20220910_E.pdf" in safety["url"]
    assert next(row for row in view["ranking"] if row["index"] == 1)["alias_of"] == "Pluvicto"
    assert "phase" not in view["candidates"][4]["preliminary"]["clinical_profile"]["phase"]
    dossier = view["candidates"][3]["preliminary"]
    assert "2 940 000 ₽ за 5 введений" in dossier["treatment_costs"][1]["value"]
    assert dossier["coverage"] == {"fields": 19, "verified": 12, "scenario": 7}
    assert next(item["value"] for item in dossier["rows"] if item["number"] == "15") == (
        "Сценарий. 226,0 / 564,9 / 1 016,8 млн ₽ за второй год, низкий / базовый / высокий вариант.")
    assert {item["code"] for item in dossier["molecule_scores"] if item["score"] is None} == {"sales"}
    assert [item["total"] for item in dossier["score_scenarios"]] == [0, 1, 1]
    assert all(item["evaluated"] == 12 for item in dossier["score_scenarios"])
    card_book = load_workbook(BytesIO(radar_app.export_excel(report, 3)))
    score_sheet = card_book["Оценка молекулы"]
    patent_basis = next(row[4] for row in score_sheet.iter_rows(min_row=2, max_col=5)
                        if row[0].value == "Блокирующий патент")
    assert "eapo.org" in patent_basis.hyperlink.target

    book = load_workbook(BytesIO(radar_app.export_excel(report)))
    assert [book["Рейтинг"][f"A{row}"].value for row in (5, 6, 7)] == [None] * 3
    sheet = book["Рейтинг"]
    row_by_name = {row[1].value: row[1].row for row in sheet.iter_rows(min_row=5, max_col=2)}
    plu_row = row_by_name["Pluvicto"]
    ifi_row = row_by_name["Ifinatamab deruxtecan"]
    assert plu_row > ifi_row
    assert sheet[f"E{plu_row}"].value == 0 and sheet[f"P{plu_row}"].value == 1
    assert sheet[f"E{ifi_row}"].value == -2 and sheet[f"J{ifi_row}"].value == "Объективный ответ без сравнения"
    result = view["candidates"][2]["preliminary"]["clinical_profile"]["result"]
    assert "15 из 59" in result["detail"]
    assert sheet[f"K{ifi_row}"].hyperlink.target == result["url"]
    assert sheet[f"N{ifi_row}"].hyperlink.target == safety["url"]
    assert sheet[f"N{plu_row}"].hyperlink.target == pluvicto["clinical"]["safety"]["url"]

    report["candidates"][1]["market"] = {"status": "registered"}
    updated = radar_app.report_view(report)["ranking"]
    assert all(row["group"] == 3 and row["place"] is None for row in updated if row["index"] in {1, 3})


def test_clinical_outcome_sorts_review_queue_without_awarding_places():
    def candidate(name, phase, kind):
        preliminary = {"verdict": {"total": None, "evaluated": 0},
                       "clinical_profile": {"result": {"kind": kind}, "phase": {"level": phase}}}
        return {"name": name, "preliminary": preliminary}

    report = {"area": "РПЖ", "candidates": [
        candidate("No relevant evidence", 0, None),
        candidate("First", 2, "survival"),
        candidate("Tied A", 3, "response"),
        candidate("Tied B", 3, "response"),
        candidate("Later phase, weaker outcome", 5, "biomarker"),
    ]}
    rows = ranking_rows(report)
    assert [row["index"] for row in rows] == [1, 2, 3, 4, 0]
    assert all(row["place"] is None for row in rows)
    assert rows[-1]["clinical"]["result"]["kind"] is None


def test_clinical_stage_checks_scope_treatment_and_comparator():
    def score(name, title):
        card = preliminary_card({"name": name, "studies": [{"id": "T1", "title": title}]},
                                "bladder cancer", "2026-12-03")
        return card["clinical_profile"]

    clinical = score("Examplemab", "Phase 2 trial of Examplemab for bladder cancer")
    assert clinical["phase"]["phase"] == "II"
    assert "kind" not in clinical["result"] and "source" not in clinical["safety"]
    assert "phase" not in score("Examplemab", "Phase 3 trial of Othermab versus Examplemab for bladder cancer")["phase"]
    assert "phase" not in score("Examplemab", "Phase 3 study of Examplemab for diagnosis of bladder cancer")["phase"]
    assert "phase" not in score("Examplemab", "Phase 3 study of Examplemab for prostate cancer")["phase"]


def test_priority_uses_distinct_records_and_phase_only_when_named():
    candidate = {"name": "Examplemab", "studies": [
        {"id": "T1", "title": "Examplemab trial", "phase": "PHASE1, PHASE2"},
        {"id": "t1", "title": "Examplemab trial", "phase": "PHASE1, PHASE2"},
        {"id": "T2", "title": "Different compound trial", "phase": "PHASE3"},
    ]}
    evidence = {"state": "found", "publications": [
        {"pmid": "11", "title": "Examplemab in the target indication"},
        {"pmid": "11", "title": "Examplemab in the target indication"},
        {"pmid": "12", "title": "Examplemabine trial"},
    ]}
    priority = screening_priority(candidate, evidence)
    assert priority["total"] == 5 and priority["max"] == 10
    assert [part["points"] for part in priority["parts"]] == [2, 2, 1]
    assert screening_priority({**candidate, "name": "Chemotherapy"})["total"] is None
    assert screening_priority({**candidate, "name": "Androgen receptor signaling inhibitor"})["total"] is None
    assert screening_priority({**candidate, "name": "PI3K-beta Inhibitor GSK2636771"})["total"] == 2

    candidate["studies"][0]["phase"] = "其它 其他说明:Ⅲ期"
    assert screening_priority(candidate, evidence)["parts"][0]["points"] == 5


def test_saved_report_priority_is_shared_by_ranking_and_card_export():
    report = {"id": "a" * 32, "mode": "area", "area": "РПЖ", "start": "2026-11-27", "end": "2026-12-03",
              "sources": [], "studies": [], "candidates": [
                  {"name": "Alpha"},
                  {"name": "Omega", "studies": [{"id": "T1", "title": "Omega trial", "phase": "PHASE3",
                                                 "url": "https://example.test/T1"}]},
              ]}
    view = radar_app.report_view(report)
    assert [row["index"] for row in view["ranking"]] == [1, 0]
    assert view["ranking"][0]["priority"]["total"] == 6
    assert view["ranking"][0]["total"] is None
    area = load_workbook(BytesIO(radar_app.export_excel(report)))
    assert [area["Рейтинг"][f"{column}5"].value for column in ("B", "D", "E")] == ["Omega", 6, None]
    card = load_workbook(BytesIO(radar_app.export_excel(report, 1)))
    assert card["Карточка"]["B9"].value == "Эффективность, безопасность и стадия"
    assert card["Карточка"]["C13"].value == "6 из 10"
    assert card["Карточка"]["F14"].hyperlink.target == "https://example.test/T1"
    assert card["Оценка молекулы"][f'D{card["Оценка молекулы"].max_row}'].value is None


def test_publications_validate_quote_and_never_fill_missing_clinical_outcome(monkeypatch):
    snippet = "The compound was tested in the cells and lowered receptor activity."
    article = {"pmid": "101", "abstract": snippet, "title": "Compound study", "year": "2024",
               "url": "https://pubmed.ncbi.nlm.nih.gov/101/", "types": []}
    monkeypatch.setattr(radar_evidence, "_search", lambda session, query: ["101"])
    monkeypatch.setattr(radar_evidence, "_fetch", lambda session, ids: {"101": article})
    result = radar_evidence.collect({"area": "РПЖ", "candidates": [{"name": "Compound"}, {"name": "standard therapy"}]},
        ask=lambda prompt: {"findings": [
            {"pmid": "404", "topic": "clinical", "quote": snippet},
            {"pmid": "101", "topic": "clinical", "quote": "The treatment eliminated all cases in this study."},
            {"pmid": "101", "topic": "mechanism", "quote": snippet},
        ]})
    candidate = result["candidates"]["Compound"]
    assert candidate["publications"][0]["finding"]["quote"] == snippet
    assert "abstract" not in candidate["publications"][0]
    assert result["candidates"]["standard therapy"]["state"] == "skipped"
    card = preliminary_card({"name": "Compound"}, "РПЖ", "2026-12-03", candidate)
    assert card["verdict"]["evaluated"] == 0
    assert "PMID 101" in card["rows"][0]["source"]


def test_publication_pass_includes_prepared_cards_and_candidates_beyond_old_limit(monkeypatch):
    seen = []

    def search(session, query):
        seen.append(query)
        return []

    monkeypatch.setattr(radar_evidence, "_search", search)
    monkeypatch.setattr(radar_evidence, "_fetch", lambda session, ids: {})
    candidates = [{"name": f"Drug{index}"} for index in range(82)]
    candidates[0]["card"] = {"prepared": True}
    report = radar_evidence.collect({"area": "РПЖ", "candidates": candidates})
    assert report["candidates"]["Drug0"]["state"] == "empty"
    assert report["candidates"]["Drug81"]["state"] == "empty"
    assert len(seen) == 164


def test_preliminary_efficacy_point_requires_named_rct_and_significant_os():
    quote = "Compound improved overall survival (HR 0.70, 95% CI 0.60–0.90)."
    paper = {"pmid": "101", "types": ["Randomized Controlled Trial"], "title": "Compound for prostate cancer",
             "url": "https://pubmed.ncbi.nlm.nih.gov/101/",
             "finding": {"topic": "clinical", "quote": quote}}
    source = {"state": "found", "publications": [paper]}
    card = preliminary_card({"name": "Compound"}, "РПЖ", "2026-12-03", source)
    assert card["verdict"]["evaluated"] == 1 and card["verdict"]["total"] == 1
    assert card["verdict"]["text"] == "Отложить рекомендацию"
    paper["title"] = "Compound for breast cancer"
    assert preliminary_card({"name": "Compound"}, "РПЖ", "2026-12-03", source)["verdict"]["evaluated"] == 0
    paper["title"] = "Compound for prostate cancer"
    paper["finding"]["quote"] = quote.replace("0.90", "1.02")
    assert preliminary_card({"name": "Compound"}, "РПЖ", "2026-12-03", source)["verdict"]["evaluated"] == 0
    paper["title"] = "Compared with Compound, Otherdrug"
    paper["finding"]["quote"] = "Compared with Compound, Otherdrug improved overall survival (HR 0.70, 95% CI 0.60–0.90)."
    assert preliminary_card({"name": "Compound"}, "РПЖ", "2026-12-03", source)["verdict"]["evaluated"] == 0


def test_documented_dossier_scores_and_funnel_use_matching_population():
    pluvicto = preliminary_card({"name": "Pluvicto"}, "РПЖ", "2026-12-03")
    assert pluvicto["verdict"]["total"] == 0 and pluvicto["verdict"]["evaluated"] == 11
    assert pluvicto["patent"]["active_in_rf_until"] == "2034-10-17"
    fields = {row["number"]: row for row in pluvicto["rows"]}
    assert "0.62" in fields["2"]["value"] and fields["2"]["url"].startswith("https://")
    assert "99 500 ₽" in fields["4"]["value"]
    assert fields["13"]["value"].startswith("Сценарий. 411 600 ₽/флакон")
    assert "ПСМА-положительный мКРРПЖ не выделен" in fields["14а"]["value"]
    assert any("68 975" in row["value"] for row in pluvicto["patient_funnel"])
    assert all("7 644" not in row["value"] for row in pluvicto["patient_funnel"])
    enzalutamide = preliminary_card({"name": "Enzalutamide"}, "РПЖ", "2026-12-03")
    assert "7 644" in enzalutamide["patient_scenario"][-1]["value"]
    assert all("7 644" not in row["value"] for row in enzalutamide["patient_funnel"])
    ipilimumab = preliminary_card({"name": "Ipilimumab"}, "РПЖ", "2026-12-03")
    assert ipilimumab["verdict"]["total"] == -1
    assert preliminary_card({"name": "Ipilimumab"}, "Меланома", "2026-12-03")["verdict"]["total"] is None


def test_new_candidate_dossiers_keep_modelled_sales_out_of_the_score():
    # Пул «не орфанный» даёт +1 по решению владельца от 04.12.2026; продажи остаются только в сценарии.
    for candidate, points, base, term in (("Saruparib", 2, 3, "2040-07-17"), ("Opevesostat", -2, -3, "2037-12-21")):
        card = preliminary_card({"name": candidate}, "РПЖ", "2026-12-03")
        assert card["coverage"] == {"fields": 19, "verified": 12, "scenario": 7}
        assert card["verdict"]["evaluated"] == 11 and card["verdict"]["total"] == points
        assert card["patent"]["active_in_rf_until"] == term and card["verdict"]["stop"]
        assert {item["code"] for item in card["molecule_scores"] if item["score"] is None} == {"sales"}
        assert next(item["total"] for item in card["score_scenarios"] if item["key"] == "base") == base


def test_dossier_registry_status_replaces_quick_check_in_view_only(tmp_path):
    ident = "b" * 32
    folder = tmp_path / "runs" / ident
    folder.mkdir(parents=True)
    saved = {"id": ident, "mode": "area", "area": "РПЖ", "start": "2026-11-27", "end": "2026-12-03", "sources": [],
             "studies": [], "candidates": [{"name": name, "market": {"status": "not_confirmed"}, "screening": "skipped"}
                                           for name in ("Rinzimetostat", "JSB462")]}
    (folder / "report.json").write_text(json.dumps(saved), encoding="utf-8")
    view = radar_app.report_view(radar_app.read_run(tmp_path, ident))
    assert {(row["title"], view["candidates"][row["index"]]["screening"]) for row in view["ranking"]} == {
        ("Rinzimetostat", "patent_review"), ("Luxdegalutamide (JSB462)", "active_patents")}
    assert all(row["text"] == "Нужно проверить патенты" and row["place"] is None and not row["shortlisted"]
               for row in view["ranking"])
    assert json.loads((folder / "report.json").read_text(encoding="utf-8")) == saved
    assert all(candidate["market"]["status"] == "not_confirmed"
               for candidate in radar_app.read_run(tmp_path, ident)["candidates"])


def test_verified_dossiers_leave_unsourced_criteria_open():
    ifinatamab = preliminary_card({"name": "Ifinatamab deruxtecan"}, "РПЖ", "2026-12-03")
    luxdegalutamide = preliminary_card({"name": "JSB462"}, "РПЖ", "2026-12-03")
    assert (ifinatamab["verdict"]["text"], ifinatamab["verdict"]["total"], ifinatamab["verdict"]["evaluated"]) == (
        "не включать", -2, 11)
    assert (luxdegalutamide["verdict"]["text"], luxdegalutamide["verdict"]["total"], luxdegalutamide["verdict"]["evaluated"]) == (
        "Отложить рекомендацию", 1, 8)
    assert {item["code"] for item in ifinatamab["molecule_scores"] if item["score"] is None} == {"sales"}
    assert {item["code"] for item in luxdegalutamide["molecule_scores"] if item["score"] is None} == {
        "sales", "patent", "formulation", "production"}
    assert ifinatamab["coverage"] == luxdegalutamide["coverage"] == {"fields": 19, "verified": 12, "scenario": 7}
    assert ifinatamab["registry_status"] == {"market": "not_found", "screening": "active_patents"}
    # Конкуренты и пул опираются на реестр и заболеваемость, а не на пресс-релиз разработчика.
    scored = {item["code"]: item for item in ifinatamab["molecule_scores"]}
    assert (scored["competitors"]["url"], scored["pool"]["score"]) == ("https://grls.rosminzdrav.ru/GRLS.aspx", 1)
    assert "68 975" in scored["pool"]["basis"]


def test_model_separates_treatment_duration_from_other_endpoints():
    first = "The median treatment duration was 40.2 months in the Examplemab arm."
    second = "The median follow-up was 44.6 months with Examplemab."
    third = "The response rate with Examplemab was 25 percent."
    articles = {"11": {"pmid": "11", "title": "Examplemab trial", "abstract": f"{first} {second} {third}"}}
    facts, state = radar_evidence._validated_findings(articles, lambda prompt: {"findings": [
        {"pmid": "11", "topic": "duration", "quote": second},
        {"pmid": "11", "topic": "duration", "quote": first},
        {"pmid": "11", "topic": "response", "quote": third},
    ]})
    assert state == "done"
    assert [item["quote"] for item in facts["11"]] == [first, third]


def test_dossier_registration_enriches_only_matching_records(tmp_path, monkeypatch):
    seen = "https://example.test/known"
    candidate = {"name": "Examplemab", "market": {"status": "registered", "records": [
        {"inn": "экзамплемаб", "url": seen, "title": "Known"}]}}
    monkeypatch.setattr(live_radar, "_collect", lambda *args: ([
        {"url": seen, "extra": {"inn": "экзамплемаб", "vital_essential": "Да", "dosage_forms": ["Раствор"]}},
        {"url": "https://example.test/other", "extra": {"inn": "экзамплемаб", "dosage_forms": ["Таблетки"]}},
    ], {"state": "ok"}))
    result = live_radar.collect_dossier_registrations({"candidates": [candidate]}, tmp_path)
    assert [record["url"] for record in result["Examplemab"]["records"]] == [seen]
    card = preliminary_card(candidate, "РПЖ", "2026-12-03",
                            {"state": "empty", "registration": result["Examplemab"]})
    fields = {row["number"]: row for row in card["rows"]}
    assert fields["5"]["value"] == "Раствор" and fields["14б"]["url"] == seen
    assert card["verdict"]["total"] == 1


def test_enrichment_preserves_saved_run_and_reads_results_from_separate_file(tmp_path, monkeypatch):
    ident = "a" * 32
    folder = tmp_path / "runs" / ident
    folder.mkdir(parents=True)
    report = folder / "report.json"
    report.write_text(json.dumps({"id": ident, "mode": "area", "area": "РПЖ", "end": "2026-12-03",
                                  "candidates": [{"name": "Compound"}]}), encoding="utf-8")
    original = report.read_bytes()
    evidence = {"source": "PubMed", "model": "skipped",
                "candidates": {"Compound": {"state": "empty", "publications": []}}}
    monkeypatch.setattr(radar_evidence, "collect", lambda *args, **kwargs: evidence)
    assert radar_app.enrich_run(tmp_path, ident, {}) == evidence
    assert report.read_bytes() == original
    assert radar_app.read_run(tmp_path, ident)["evidence"] == evidence


def test_refresh_registrations_rechecks_unregistered_candidates_by_dictionary(tmp_path, monkeypatch):
    ident = "b" * 32
    folder = tmp_path / "runs" / ident
    folder.mkdir(parents=True)
    candidates = [
        {"name": "Skippedone", "russian_names": [], "market": {"status": "skipped"}},
        {"name": "Guessonly", "market": {"status": "not_confirmed"}},
        {"name": "Outdated", "russian_names": ["Устаревшее"], "market": {"status": "not_found"}},
        {"name": "Knownone", "market": {"status": "registered"}},
    ]
    (folder / "report.json").write_text(json.dumps({"id": ident, "mode": "area", "area": "РПЖ",
                                                    "candidates": candidates}), encoding="utf-8")
    found = {"status": "registered", "records": [{"title": "Паклитаксел", "inn": "Паклитаксел",
                                                  "url": "https://grls.test/1"}]}
    absent = {"status": "not_found", "records": []}

    def fake_registration(root, candidate, cache):
        return found if candidate["name"] == "Skippedone" else absent

    monkeypatch.setattr(live_radar, "_registration", fake_registration)
    monkeypatch.setattr(live_radar, "_catalog_russian_names", lambda: {"skippedone": ["Паклитаксел"]})
    monkeypatch.setattr(live_radar, "collect_dossier_registrations", lambda report, root: {
        candidate["name"]: {"state": "ok", "records": [{"url": "https://grls.test/1", "vital_essential": "Да"}]}
        for candidate in report["candidates"]})
    result = radar_registration.refresh_registrations(tmp_path, ident)
    assert result["checked"] == ["Skippedone", "Guessonly", "Outdated"] and result["registered"] == ["Skippedone"]
    saved = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    assert saved["candidates"][0]["market"]["status"] == "registered"
    assert saved["candidates"][0]["russian_names"] == ["Паклитаксел"]
    assert saved["candidates"][1]["market"]["status"] == "not_found" and saved["candidates"][1]["russian_names"] == []
    # Имя, которого больше нет в словаре, не даёт вывода «в ГРЛС не найден».
    assert saved["candidates"][2]["russian_names"] == []
    assert saved["candidates"][3]["market"]["status"] == "registered"
    assert radar_app.read_run(tmp_path, ident)["evidence"]["candidates"]["Skippedone"]["registration"]["state"] == "ok"


def test_refresh_registrations_requires_area_run(tmp_path):
    ident = "c" * 32
    folder = tmp_path / "runs" / ident
    folder.mkdir(parents=True)
    (folder / "report.json").write_text(json.dumps({"mode": "area", "legacy": True}), encoding="utf-8")
    try:
        radar_registration.refresh_registrations(tmp_path, ident)
    except ValueError as error:
        assert "по области" in str(error)
    else:
        raise AssertionError("Ожидалась ошибка для устаревшего прогона")
