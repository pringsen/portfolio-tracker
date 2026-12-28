import pytest

from app.freedom import FUTURES, LAST_AGE, MOST, Scenario, can_stop_saving, capital_needed, independent_after, outcomes, path, simulate


def scenario(**kw):
    base = dict(start_assets=248572.53, monthly_spend=3016.77, expected_return=0.10, inflation=0.0333,
                tax_on_yield=0.257, pension_start_year=2044, pension_monthly_net=2746.35, start_year=2026, birth_year=1984)
    base.update(kw)
    return Scenario(**base)


def test_real_net_return_is_after_tax_and_inflation():
    assert simulate(scenario()).real_net_return == pytest.approx(1.0743 / 1.0333 - 1, abs=1e-6)


def test_requirement_is_a_perpetuity_at_the_real_net_return():
    s = scenario(pension_start_year=None)
    assert capital_needed(s, 2026) == pytest.approx(3016.77 * 12 / s.real_net_return)


@pytest.mark.parametrize("pension", [0, 2746.35, 9_000])
def test_requirement_pays_the_living_costs_for_good(pension):
    """Living off exactly the requirement leaves exactly the requirement, 60 years on."""
    s = scenario(pension_monthly_net=pension)
    capital = capital_needed(s, 2026)
    for year in range(2026, 2086):
        capital = capital * (1 + s.net_return) - max(s.spending(year) - s.pension(year), 0) * (1 + s.inflation)
    assert capital == pytest.approx(capital_needed(s, 2086), abs=1)


def test_independence():
    r = simulate(scenario())
    assert (r.freedom_year, r.freedom_age, r.years_to_freedom) == (2041, 57, 15)
    assert r.funded_ratio_today == pytest.approx(248572.53 / r.capital_needed_today, abs=1e-4)
    assert r.expense_coverage_today == pytest.approx(248572.53 * r.real_net_return / 12 / 3016.77, abs=1e-4)
    assert r.monthly_gap_today == pytest.approx(3016.77 * (1 - r.expense_coverage_today), abs=0.5)


def test_tax_on_the_gain_or_every_year():
    later, yearly = simulate(scenario()), simulate(scenario(tax_yearly=True))
    assert later.freedom_year < yearly.freedom_year
    assert later.rows[1].assets == pytest.approx(248572.53 * 1.10) and yearly.rows[1].assets == pytest.approx(248572.53 * 1.0743)
    assert later.rows[1].available == pytest.approx(yearly.rows[1].available) == yearly.rows[1].assets  # one year of tax is the same
    assert later.rows[9].available > yearly.rows[9].available


def test_crash_delays_and_savings_speed_up():
    base = simulate(scenario()).freedom_year
    assert simulate(scenario(shock=0.3)).freedom_year > base > simulate(scenario(monthly_savings=1000)).freedom_year


@pytest.mark.parametrize("rate", [0.0, 0.04])
def test_never_without_a_positive_real_net_return(rate):
    r = simulate(scenario(expected_return=rate, pension_monthly_net=0))
    assert r.freedom_year is None and r.capital_needed_today is None and r.funded_ratio_today == 0 and r.rows[0].monthly_income_net == 0


def test_a_pension_that_covers_everything_needs_no_return():
    r = simulate(scenario(expected_return=0.0, pension_monthly_net=20_000, start_assets=950_000))
    assert r.freedom_year == 2026


@pytest.mark.parametrize("kw", [{}, {"monthly_savings": 1000}, {"tax_yearly": True}, {"shock": 0.3}, {"expected_return": 0.0}])
def test_without_volatility_every_future_is_the_simple_model(kw):
    s = scenario(**kw)
    r, o = simulate(s), outcomes(s, 0.0)
    assert set(o.years.values()) == {r.freedom_year}
    assert o.bands["10"] == o.bands["90"] == pytest.approx([row.available for row in r.rows], abs=0.02)


@pytest.mark.parametrize("kw", [{}, {"monthly_savings": 1000}, {"tax_yearly": True}])
def test_the_middle_future_is_close_to_the_simple_model(kw):
    s = scenario(**kw)
    assert outcomes(s, 0.17).years["50"] == pytest.approx(simulate(s).freedom_year, abs=1)


def test_range_of_outcomes():
    s = scenario(monthly_savings=1000)
    calm, wild = outcomes(s, 0.1), outcomes(s, 0.25)
    for o in (calm, wild):
        years = [o.years[c] or 9999 for c in ("25", "50", "70", "90")]
        assert years == sorted(years) and years[0] < years[2]
        assert all(o.bands["10"][t] < o.bands["50"][t] < o.bands["90"][t] for t in range(1, 41))
        assert o.bands["10"][0] == o.bands["90"][0] == s.start_assets
        # a year counts once the capital is enough in that many futures
        first = o.years["50"] - s.start_year
        assert o.enough[first] >= 0.5 > o.enough[first - 1]
    assert wild.years["25"] <= calm.years["25"] and (wild.years["70"] or 9999) > calm.years["70"]
    assert outcomes(s, 0.25) == wild and wild.futures == FUTURES  # the same futures every time


def test_spread_of_the_futures_matches_the_volatility():
    """One year, no savings, no tax: the 90th percentile is 1.2816 standard deviations up."""
    o = outcomes(scenario(tax_on_yield=0.0), 0.2)
    assert o.bands["90"][1] == pytest.approx(248572.53 * 1.10 * 2.718281828 ** (0.2 * 1.2816), rel=0.02)


# ---- the way there ----

def small(**kw):
    base = dict(start_assets=140_000, monthly_spend=1886, expected_return=0.08, inflation=0.025, tax_on_yield=0.257, monthly_savings=714,
                pension_start_year=2049, pension_monthly_net=1900, start_year=2026, birth_year=1984)
    return Scenario(**(base | kw))


def test_steps_share_the_futures_of_the_range():
    s = small()
    p, o = path(s, 0.18, {"need": 1169, "all": 1886}), outcomes(s, 0.18)
    assert p.steps["all"]["years"] == o.years and p.steps["all"]["enough"] == o.enough
    assert p.steps["need"]["years"]["50"] < o.years["50"]
    assert p.steps["need"]["years"] == outcomes(small(monthly_spend=1169), 0.18).years
    t = 18
    assert p.levels["50"][t] == pytest.approx(o.bands["50"][t] / capital_needed(s, 2026 + t), abs=1e-3)


@pytest.mark.parametrize("kw", [{}, {"tax_yearly": True}, {"shock": 0.3}, {"pension_start_year": None}])
def test_money_lasts_if_it_is_paid_out_until_the_last_age(kw):
    """Without good and bad years it lasts in all futures or in none, as a plain account shows."""
    s = small(**kw)
    p, rows = path(s, 0.0, {"all": s.monthly_spend}), simulate(s).rows
    assert set(p.lasts) == {0.0, 1.0}
    for t in range(0, 41, 4):
        left = rows[t].available
        for year in range(2026 + t, s.birth_year + LAST_AGE):
            left = left * (1 + s.net_return) - max(s.spending(year) - s.pension(year), 0) * (1 + s.inflation)
        assert p.lasts[t] == (left >= 0), t


def test_money_lasts_with_good_and_bad_years():
    """Against futures of its own that are played forward."""
    import math
    import random

    s, rng, stop, n, fine = small(), random.Random(5), 18, 4000, 0
    for _ in range(n):
        money = paid = s.start_assets
        for _ in range(stop):
            money, paid = money * 1.08 * math.exp(0.18 * rng.gauss(0, 1)) + 714 * 12, paid + 714 * 12
        money -= max(money - paid, 0) * s.tax_on_yield
        for year in range(2026 + stop, s.birth_year + LAST_AGE):
            money = money * (1 + s.net_return) * math.exp(0.18 * rng.gauss(0, 1)) - max(s.spending(year) - s.pension(year), 0) * (1 + s.inflation)
            if money < 0:
                break
        fine += money >= 0
    assert path(s, 0.18, {}).lasts[stop] == pytest.approx(fine / n, abs=0.035)


def test_levels_without_a_requirement():
    assert set(path(small(expected_return=0.0, pension_start_year=None), 0.1, {}).levels["90"]) == {0.0}  # no capital is enough
    assert set(path(small(monthly_spend=0), 0.1, {}).levels["10"]) == {MOST}


def test_independence_in_parts_of_a_year():
    for kw in ({}, {"tax_yearly": True}, {"monthly_savings": 0}, {"shock": 0.3}):
        s = small(**kw)
        after = independent_after(s)
        assert simulate(s).years_to_freedom - 1 < after <= simulate(s).years_to_freedom
    assert independent_after(small(start_assets=5_000_000)) == 0
    assert independent_after(small(expected_return=0.0, pension_start_year=None)) is None


def test_saving_can_stop_before_the_goal():
    s = small()
    year = can_stop_saving(s, 2044)
    t = year - s.start_year
    assert independent_after(s, t) <= 18 < independent_after(s, t - 1)
    assert can_stop_saving(s, 2030) is None  # not even with saving on
    assert can_stop_saving(small(start_assets=5_000_000), 2030) == 2026
