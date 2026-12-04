"""Ранжирование исследований: правила +1 / 0 / −1 и баллы."""
from datetime import date

from src.molecule_card import scorecard

TODAY = date(2026, 12, 3)


def trial(**overrides):
    """РКИ с полными данными; недостающие поля задаются через аргументы."""
    study = {
        "id": "A", "registry_id": "NCT1", "line": "mHSPC",
        "publication": {"peer_reviewed": True, "doi": "10.1/x", "pmid": "1", "year": 2025},
        "design": {"randomized": True, "double_blind": True, "n": 600, "analysis": "final"},
        "os": {"median_treatment": 40.0, "median_control": 30.0, "hr": 0.65, "ci_lower": 0.55, "ci_upper": 0.77},
        "comparator": {"type": "placebo"}, "rf_sites": True,
        "regimen": {"dose_mg": 100, "frequency": "1 раз в сутки", "duration_months": 20},
        "background": "преднизон", "monitoring": "ПСА каждые 3 мес.",
    }
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(study.get(key), dict):
            study[key].update(value)
        else:
            study[key] = value
    return study


def total_of(study, target="mHSPC"):
    scores = scorecard.evaluate(study, target, 1, TODAY)[0]
    return sum(scorecard.block_score([scores[code] for code, _ in scorecard.CONDITIONS[b]], b)
               for b in scorecard.WEIGHTS)


def abiraterone_trials():
    """Три регистрационных исследования абиратерона (публикации из плана задачи)."""
    base = {"publication": {"peer_reviewed": True, "pmid": "0", "year": 2017},
            "design": {"randomized": True, "double_blind": True},
            "comparator": {"type": "placebo"}, "background": "преднизон",
            "regimen": {"dose_mg": 1000, "frequency": "1 раз в сутки"}}
    return [
        dict(base, id="COU-AA-301", registry_id="NCT00638690", line="mCRPC-post",
             publication=dict(base["publication"], year=2011),
             design=dict(base["design"], analysis="interim", n=1195),
             os={"median_treatment": 14.8, "median_control": 10.9, "hr": 0.65, "ci_lower": 0.54, "ci_upper": 0.77},
             regimen={**base["regimen"], "duration_months": 5.6}),
        dict(base, id="COU-AA-302", registry_id="NCT00887198", line="mCRPC-naive",
             publication=dict(base["publication"], year=2015),
             design=dict(base["design"], analysis="final", n=1088),
             os={"median_treatment": 34.7, "median_control": 30.3, "hr": 0.81, "ci_lower": 0.70, "ci_upper": 0.93},
             regimen={**base["regimen"], "duration_months": 16.5}),
        dict(base, id="LATITUDE", registry_id="NCT01715285", line="mHSPC", rf_sites=True,
             design=dict(base["design"], analysis="interim", n=1199),
             os={"median_treatment": None, "median_control": 34.7, "median_not_reached": True,
                 "hr": 0.62, "ci_lower": 0.51, "ci_upper": 0.76},
             regimen={**base["regimen"], "duration_months": 33.0}),
    ]


def test_full_positive_rct_scores_92_and_half():
    assert total_of(trial()) == 92.5
    assert scorecard.status(92.5) == "опорное"


def test_missing_data_gives_minus_where_absence_is_a_minus():
    scores = scorecard.evaluate({}, None, 1, TODAY)[0]
    assert scores == {"A1": -1, "A2": -1, "A3": -1, "A4": 0, "A5": -1, "B1": -1, "B2": -1, "B3": -1,
                      "B4": 0, "V1": 0, "V2": 0, "G1": -1, "G2": 0, "G3": -1, "D1": -1, "D2": -1, "D3": -1}
    assert total_of({}, target=None) == -66.5
    assert scorecard.status(-66.5) == "не использовать"


def test_median_not_reached_counts_as_gain_with_note():
    study = trial(os={"median_treatment": None, "median_control": 34.7, "median_not_reached": True})
    scores, notes = scorecard.evaluate(study, "mHSPC", 1, TODAY)
    assert scores["B3"] == 1 and "незрелые" in notes["B3"]


def test_other_line_interim_and_unknown_monitoring():
    study = trial(line="mCRPC", monitoring=None, design={"double_blind": None, "analysis": "interim"})
    scores = scorecard.evaluate(study, "mHSPC", 1, TODAY)[0]
    assert (scores["V1"], scores["D3"], scores["A4"], scores["B4"]) == (-1, 0, 0, 0)


def test_same_line_needs_balance_when_several_trials():
    assert scorecard.evaluate(trial(), "mHSPC", 2, TODAY)[0]["V1"] == 0
    assert scorecard.evaluate(trial(balanced=True), "mHSPC", 2, TODAY)[0]["V1"] == 1
    assert scorecard.evaluate(trial(balanced=False), "mHSPC", 2, TODAY)[0]["V1"] == -1


def test_abiraterone_trials_rank_latitude_first():
    ranked = scorecard.rank(abiraterone_trials(), "mHSPC", TODAY)
    assert [row["id"] for row in ranked] == ["LATITUDE", "COU-AA-301", "COU-AA-302"]
    # LATITUDE теряет А5: медиана ОС в группе лечения не достигнута — извлечено «что-то одно»;
    # у всех трёх Д3 = 0: мониторинг в аннотациях не описан.
    assert [round(row["total"], 2) for row in ranked] == [70.67, 51.67, 51.67]
    assert [row["status"] for row in ranked] == ["опорное", "поддерживающее", "поддерживающее"]


def test_target_line_changes_the_leader():
    ranked = scorecard.rank(abiraterone_trials(), "mCRPC-naive", TODAY)
    assert [row["id"] for row in ranked] == ["COU-AA-302", "LATITUDE", "COU-AA-301"]
    assert [round(row["total"], 2) for row in ranked] == [66.67, 55.67, 51.67]
