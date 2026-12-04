"""Выравнивание выборок: формулы сверены с ручным расчётом из методики."""
import pytest

from src.molecule_card import comparability as c


def test_standardized_differences_match_hand_calculation():
    assert c.smd_mean(71, 7.9, 69, 8.6) == pytest.approx(0.2422, abs=1e-4)
    assert c.smd_prop(0.78, 0.90) == pytest.approx(-0.3318, abs=1e-4)


def test_transitivity_flags_imbalance_and_missing():
    first = {"age": {"control": [71, 7.9]}, "ecog": {"control": 0.78}}
    second = {"age": {"control": [69, 8.6]}, "ecog": {"control": 0.90}, "visceral": {"control": 0.2}}
    rows = c.transitivity(first, second)
    assert [name for name, _, _ in rows] == ["age", "ecog"]
    assert [flag for _, _, flag in rows] == ["дисбаланс", "дисбаланс"]
    assert c.transitivity({"x": {"control": [1, 1]}}, {"x": {}})[0][1:] == (None, "не оценено")


def test_bucher_indirect_comparison_on_published_effects():
    hr, lower, upper, _ = c.bucher(0.19, (0.15, 0.23), 0.53, (0.45, 0.62))
    assert (hr, lower, upper) == pytest.approx((0.3585, 0.2745, 0.4683), abs=1e-4)


def test_random_effects_pooling_of_two_trials():
    pooled = c.dl_pooling([(0.60, 0.45, 0.80), (0.75, 0.60, 0.94)])
    assert pooled["hr"] == pytest.approx(0.6836, abs=1e-4)
    assert (pooled["lower"], pooled["upper"]) == pytest.approx((0.5511, 0.8480), abs=1e-4)
    assert pooled["q"] == pytest.approx(1.4366, abs=1e-4)
    assert pooled["tau2"] == pytest.approx(0.0076, abs=1e-4)
