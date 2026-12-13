from app.freedom import Scenario, simulate


def sheet_scenario(**kw):
    base = dict(start_assets=248572.53, monthly_spend=3016.77, expected_return=0.10, inflation=0.0333,
                tax_on_yield=0.257, pension_start_year=2044, pension_monthly_net=2746.35, start_year=2026, birth_year=1984)
    base.update(kw)
    return Scenario(**base)


def test_matches_original_sheet():
    r = simulate(sheet_scenario())
    assert abs(r.freedom_level_today - 0.5102) < 0.001  # sheet: 51,02 %
    assert r.freedom_year == 2037  # sheet: "Can live of of it" first TRUE in 2037
    assert r.freedom_age == 53
    assert abs(r.monthly_gap_today - 1477.69) < 1


def test_crash_delays_freedom():
    assert simulate(sheet_scenario(shock=0.3)).freedom_year > 2037


def test_savings_speed_up_freedom():
    assert simulate(sheet_scenario(monthly_savings=1000)).freedom_year < 2037


def test_zero_return_never_free():
    assert simulate(sheet_scenario(expected_return=0.0)).freedom_year is None
