"""Экономика карточки: модель пациентов, упаковки, цена и сценарии."""
import pytest

from src.molecule_card import economics as e


def test_optimistic_sales_cannot_exceed_entire_market():
    assert e.sales_range(20, 1, 1, 1)["optimistic"] == 24


def test_active_patients_follows_partner_model_example():
    assert e.active_patients([10, 6], [1, 0.8]) == [10, 14]


def test_card_funnel_reproduces_example_numbers():
    result = e.funnel(1440, [1], 0.30, 13, 350_000)
    assert (result["pool_peak"], result["ours_peak"], result["packs_peak"]) == (120, 36, 468)
    assert result["sales"]["base"] == pytest.approx(163_800_000)
    assert result["sales"]["pessimistic"] == pytest.approx(65_520_000)
    assert result["sales"]["optimistic"] == pytest.approx(294_840_000)


def test_packs_median_and_fair_price():
    assert e.packs_per_year(1000, 250, 120) == pytest.approx(12.1667, abs=1e-4)
    assert e.median([280, 300, 320, 350, 420]) == 320
    assert e.median([300, 320]) == 310
    assert e.fair_price([280, 300, 320, 350, 420]) == pytest.approx(288)


def test_retention_ramp_and_peak():
    assert e.geometric_retention(2, 4) == pytest.approx([1, 0.70711, 0.5, 0.35355, 0.25], rel=1e-4)
    assert e.ramp_years(33) == pytest.approx(9.135, abs=1e-3)
    retention = e.geometric_retention(12, 60)
    assert e.peak_patients(1200, retention) == pytest.approx(100 * sum(retention))
    assert e.peak_patients(1200, retention) == pytest.approx(1729.3, abs=1)


@pytest.mark.parametrize("call", [
    lambda: e.packs_per_year(1000, 0, 120),
    lambda: e.median([]),
    lambda: e.sales_range(120, 1.5, 13, 10),
    lambda: e.geometric_retention(0, 12),
    lambda: e.peak_patients(-1, [1]),
])
def test_invalid_inputs_are_rejected(call):
    with pytest.raises(ValueError):
        call()
