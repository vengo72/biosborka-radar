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
    doss = {"molecule": {"nosology": "Рак предстательной железы: пример"}, "verdict": {"text": label, "total": 6}}
    report = {"area": "РПЖ", "candidates": [
        {"name": "Registered", "market": {"status": "registered"}, "card": doss},
        {"name": "Unknown", "market": {"status": "not_confirmed"}, "card": doss},
        {"name": "Qualified", "market": {"status": "not_found"}, "screening": "cleared", "card": doss},
        {"name": "Patent review", "market": {"status": "not_found"}, "screening": "patent_review", "card": doss},
        {"name": "Sparse", "preliminary": {"verdict": {"total": 0, "evaluated": 0}}},
    ]}
    rows = ranking_rows(report)
    assert [row["index"] for row in rows if row["shortlisted"]] == [2]
    assert rows[-1]["text"] == "Вне отбора: зарегистрирован в РФ" and rows[-1]["place"] is None
    assert rows[-1]["verdict"]["text"] == label
    assert next(row for row in rows if row["index"] == 4)["total"] is None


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
    assert card["Карточка"]["C8"].value == "6 из 10"
    assert card["Карточка"]["F9"].hyperlink.target == "https://example.test/T1"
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


def test_preliminary_efficacy_point_requires_named_rct_and_significant_os():
    quote = "Compound improved overall survival (HR 0.70, 95% CI 0.60–0.90)."
    paper = {"pmid": "101", "types": ["Randomized Controlled Trial"],
             "finding": {"topic": "clinical", "quote": quote}}
    source = {"state": "found", "publications": [paper]}
    card = preliminary_card({"name": "Compound"}, "РПЖ", "2026-12-03", source)
    assert card["verdict"]["evaluated"] == 1 and card["verdict"]["total"] == 1
    assert card["verdict"]["text"] == "Отложить рекомендацию"
    paper["finding"]["quote"] = quote.replace("0.90", "1.02")
    assert preliminary_card({"name": "Compound"}, "РПЖ", "2026-12-03", source)["verdict"]["evaluated"] == 0
    paper["title"] = "Compared with Compound, Otherdrug"
    paper["finding"]["quote"] = "Compared with Compound, Otherdrug improved overall survival (HR 0.70, 95% CI 0.60–0.90)."
    assert preliminary_card({"name": "Compound"}, "РПЖ", "2026-12-03", source)["verdict"]["evaluated"] == 0


def test_documented_dossier_scores_and_funnel_use_matching_population():
    pluvicto = preliminary_card({"name": "Pluvicto"}, "РПЖ", "2026-12-03")
    assert pluvicto["verdict"]["total"] == 2 and pluvicto["verdict"]["evaluated"] == 2
    fields = {row["number"]: row for row in pluvicto["rows"]}
    assert "0.62" in fields["2"]["value"] and fields["2"]["url"].startswith("https://")
    assert fields["4"]["needed"].startswith("Производитель")
    assert "сопоставимых цен" in fields["13"]["needed"]
    assert any("68 975" in row["value"] for row in pluvicto["patient_funnel"])
    assert all("7 644" not in row["value"] for row in pluvicto["patient_funnel"])
    enzalutamide = preliminary_card({"name": "Enzalutamide"}, "РПЖ", "2026-12-03")
    assert "7 644" in enzalutamide["patient_scenario"][-1]["value"]
    assert all("7 644" not in row["value"] for row in enzalutamide["patient_funnel"])
    ipilimumab = preliminary_card({"name": "Ipilimumab"}, "РПЖ", "2026-12-03")
    assert ipilimumab["verdict"]["total"] == -1
    assert preliminary_card({"name": "Ipilimumab"}, "Меланома", "2026-12-03")["verdict"]["total"] is None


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
