"""Карточка препарата: правила шапки, пункты, вердикт и выгрузка xlsx."""
from datetime import date

import pytest
from openpyxl import load_workbook

from src.molecule_card import card as cards

TODAY = date(2026, 12, 3)


def ralinepag_dossier():
    """Досье по мотивам карточки-примера (ралинепаг): значения условные."""
    return {
        "molecule": {"inn": "ралинепаг", "title": "Ралинепаг", "nosology": "Лёгочная артериальная гипертензия"},
        "as_of": "2026-12-03", "target_line": "ЛАГ",
        "patents": [{"kind": "substance", "status": "active", "validity_end": "2029-12-31", "source": "ЕАПВ 1"}],
        "values": {
            "readiness_year": {"value": 2027, "source": "план разработки", "assumption": True},
            "moa": {"text": "агонист IP-рецептора", "source": "инструкция"},
            "developers": {"text": "оригинатор — United Therapeutics", "source": "ГРЛС"},
            "substance": {"text": "статус OAI после инспекции", "risk": True, "source": "FDA"},
            "formulation": {"text": "таблетка пролонгированного высвобождения", "complex": True, "source": "инструкция"},
            "production": {"text": "нет", "features": False, "source": "эксперт"},
            "composition_known": {"value": True, "source": "инструкция"},
            "new_patients_per_year": {"value": 720, "source": "учебное значение", "assumption": True},
            "share": {"value": 0.30, "source": "эксперт", "assumption": True},
            "pack": {"value": {"dose_mg_day": 1, "unit_mg": 1, "units_per_pack": 28}, "source": "ГРЛС"},
            "price": {"value": {"pack_prices_rub": [320_000, 350_000, 350_000, 380_000, 350_000], "discount": 0},
                      "source": "ЕИС"},
            "pool_orphan": {"value": True, "source": "кейс"},
            "orphan_list": {"value": True, "source": "перечень"},
            "zhnvlp": {"value": "со временем", "source": "ЖНВЛП"},
            "lifecycle": {"value": {"plateau_years": 5, "decline_annual": 0.06}, "source": "эксперт",
                          "assumption": True},
        },
        "market": {"same_inn_competitors": 3, "registrations": 4, "holders": 2, "source": "ГРЛС, 03.12.2026"},
        "studies": [{"id": "S1", "registry_id": "NCT9", "line": "ЛАГ",
                     "publication": {"peer_reviewed": True, "pmid": "9", "year": 2020},
                     "design": {"randomized": True, "double_blind": True, "n": 300, "analysis": "interim"},
                     "os": {"median_treatment": None, "median_control": None, "hr": 0.8, "ci_lower": 0.6,
                            "ci_upper": 1.1},
                     "comparator": {"type": "placebo"},
                     "regimen": {"dose_mg": 1, "frequency": "1 раз в сутки", "duration_months": 1}}],
    }


def item(card, number):
    return next(row["value"] for row in card["rows"] if row["number"] == number)


def test_launch_waits_for_patent_and_readiness():
    assert cards.launch_year(2029, 2027, 0) == 2029
    assert cards.launch_year(None, 2027, 0) == 2027
    assert cards.launch_year(2025, 2027, 1) == 2027
    assert cards.launch_year(None, None, 0) is None


def test_patent_stop_uses_full_years_from_the_assessment_date():
    assert cards.patent_wait_years(date(2033, 10, 10), TODAY) == 6
    assert cards.patent_wait_years(date(2033, 12, 3), TODAY) == 7


def test_card_funnel_and_verdict_on_example_like_dossier():
    card = cards.build_card(ralinepag_dossier(), TODAY)
    assert card["launch"] == 2029
    assert item(card, "7") == "120 чел."
    assert item(card, "10") == "36 чел."
    assert item(card, "12") == "469 уп."
    assert item(card, "13").startswith("350 000 RUB/уп.")
    millions = [float(part.replace(",", ".").strip())
                for part in item(card, "15").split("(")[0].split("–")]
    assert millions == pytest.approx([65.7, 164.25, 295.65], abs=0.06)
    assert "не включать" in item(card, "17")
    assert card["verdict"]["total"] == -2 and not card["verdict"]["stop"]


def test_patent_stop_factor():
    dossier = ralinepag_dossier()
    dossier["patents"][0]["validity_end"] = "2040-12-31"
    card = cards.build_card(dossier, TODAY)
    assert card["launch"] == 2040
    assert card["verdict"]["stop"] and "патент до 2040" in card["verdict"]["text"]
    assert "Рекомендация — не включать: патент до 2040" in item(card, "17")


def test_share_falls_back_to_equal_split():
    dossier = ralinepag_dossier()
    dossier["values"]["share"] = {}
    card = cards.build_card(dossier, TODAY)
    assert item(card, "9") == "25 %"


def test_too_few_prices_block_price_and_sales():
    dossier = ralinepag_dossier()
    dossier["values"]["price"]["value"]["pack_prices_rub"] = [320_000, 350_000]
    card = cards.build_card(dossier, TODAY)
    assert item(card, "13") == "Не указано" and item(card, "15") == "Не указано"


def test_lead_study_comes_from_target_line_even_if_other_scores_higher():
    dossier = ralinepag_dossier()
    stronger = dict(dossier["studies"][0], id="S2", line="другая линия",
                    os={"median_treatment": 10, "median_control": 5, "hr": 0.5, "ci_lower": 0.4, "ci_upper": 0.6})
    dossier["studies"].append(stronger)
    card = cards.build_card(dossier, TODAY)
    assert card["studies"][0]["id"] == "S2" and "Опорное — S1:" in item(card, "2")


def test_use_patents_do_not_block():
    dossier = ralinepag_dossier()
    dossier["patents"].append({"kind": "use", "status": "active", "validity_end": "2035-12-31", "source": "ЕАПВ 2"})
    assert cards.build_card(dossier, TODAY)["launch"] == 2029


def test_formulation_patent_blocks_only_without_generics():
    formulation = {"kind": "formulation", "status": "active", "validity_end": "2043-08-05", "source": "ЕАПВ 1"}
    assert cards.patent_summary([formulation], True)["until"] is None
    assert cards.patent_summary([formulation], False)["until"] == 2043
    dossier = ralinepag_dossier()
    dossier["patents"] = [formulation]
    card = cards.build_card(dossier, TODAY)  # в досье три конкурента — дженерики на рынке есть
    assert card["launch"] == 2027 and "субстанция свободна" in card["patent"]["text"]


def test_empty_dossier_is_not_stated_without_crash():
    card = cards.build_card({"molecule": {}, "values": {}}, TODAY)
    assert card["counts"]["not_stated"] == 18
    assert card["launch"] is None and card["studies"] == []
    assert card["verdict"]["total"] is None and card["verdict"]["text"] == "Отложить рекомендацию"
    assert card["verdict"]["evaluated"] == 0
    assert all(score["score"] is None for score in card["molecule_scores"])


@pytest.mark.parametrize(("total", "evaluated", "stop", "expected"), [
    (8, 9, False, "Отложить рекомендацию"),
    (4, 10, False, "условно, нишевый потенциал"),
    (5, 10, False, "рекомендовать к разработке"),
    (8, 12, False, "рекомендовать к разработке"),
    (8, 12, True, "не включать"),
])
def test_development_verdict_thresholds(total, evaluated, stop, expected):
    assert cards.verdict(total, stop, evaluated) == expected


def test_study_in_wrong_line_cannot_be_used_for_effect_pool_or_sales():
    dossier = ralinepag_dossier()
    dossier["studies"][0]["line"] = "другая линия"
    dossier["studies"][0]["os"].update(hr=0.6, ci_lower=0.4, ci_upper=0.8)
    card = cards.build_card(dossier, TODAY)
    assert all(item(card, number) == "Не указано" for number in ("2", "7", "15"))
    assert next(score["score"] for score in card["molecule_scores"] if score["code"] == "efficacy") is None


def test_xlsx_has_all_items_and_sheets(tmp_path):
    path = tmp_path / "card.xlsx"
    cards.write_xlsx(cards.build_card(ralinepag_dossier(), TODAY), path)
    book = load_workbook(path)
    assert book.sheetnames == ["Карточка", "Исследования", "Оценка молекулы", "Правила"]
    labels = [row[0] for row in book["Карточка"].iter_rows(min_col=2, max_col=2, values_only=True)]
    numbers = ["1)", "9)", "14в)", "16)", "17)"]
    assert all(any(str(label).startswith(number) for label in labels) for number in numbers)
    assert "КАРТОЧКА ПРЕПАРАТА" in labels and "Ралинепаг" in labels
    assert book["Исследования"]["A2"].value == "S1"
    assert book["Оценка молекулы"]["D14"].value == -2
    assert book["Оценка молекулы"]["A16"].value == "Сценарий продаж"
