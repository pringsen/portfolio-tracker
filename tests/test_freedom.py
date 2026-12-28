import pytest

from app.freedom import FUTURES, Scenario, capital_needed, outcomes, simulate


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
