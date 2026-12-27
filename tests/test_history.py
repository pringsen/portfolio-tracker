"""The past, rebuilt from transactions: value, money put in, gain per year and per asset. All figures are made up."""
from datetime import date, timedelta
from statistics import stdev

import pytest
from test_tax_cost import TODAY, book, db, price  # noqa: F401  (fixture)

from app import history, ingest, portfolio
from app.importers.base import ParsedTx
from app.models import PriceDay, Asset


def test_nothing_yet(db):  # noqa: F811
    assert history.overview(db, TODAY) == {"since": None}


def test_sold_assets_and_years(db):  # noqa: F811
    book(db, ("2024-01-01", "BUY", "AAA", 10, -1_000), ("2025-06-30", "SELL", "AAA", 10, 1_500), ("2025-07-01", "BUY", "BBB", 10, -1_500), asset_class="STOCKS")
    price(db, BBB=120)
    r = history.overview(db, TODAY)
    assert (r["put_in_eur"], r["net_worth_eur"], r["gain_eur"]) == (1_000, 1_200, 200)
    assert [(a["symbol"], a["gain_eur"], a["held"]) for a in r["assets"]] == [("AAA", 500, False), ("BBB", -300, True)]
    # The price at the end of 2024 lies on the line between the two trades
    assert r["years"][0]["gain_eur"] == pytest.approx(500 * 365 / 546, abs=2)
    assert sum(y["gain_eur"] for y in r["years"]) == pytest.approx(200)
    assert r["return_pa"] == pytest.approx(1.2 ** (365 / 1091) - 1, rel=0.01)
    assert r["points"][0][1:] == [0, 0] and r["points"][-1] == ["2026-12-26", 1_200, 1_000]


def test_stored_prices_win_over_trades(db):  # noqa: F811
    book(db, ("2026-01-01", "BUY", "AAA", 1, -100), asset_class="STOCKS")
    a = db.query(Asset).one()
    db.add_all([PriceDay(asset_id=a.id, date=date(2026, 1, 1), price_eur=90, source="LS_DAY"), PriceDay(asset_id=a.id, date=date(2026, 1, 11), price_eur=110, source="LS_DAY")])
    price(db, AAA=130)
    line = history.Past(db, TODAY).lines[0]
    assert [line.price(date(2026, 1, d)) for d in (1, 6, 11)] == [90, 100, 110] and line.price(TODAY) == 130


def test_loan_fees_and_tax(db):  # noqa: F811
    """What was paid into the account is "put in"; what it cost is part of the gain."""
    ingest.store(db, [
        ParsedTx("Bank", date(2026, 1, 1), "DEPOSIT", "k1", amount_eur=5_000),
        ParsedTx("Bank", date(2026, 1, 2), "BUY", "d1", symbol="ETF", asset_class="STOCKS", quantity=10, amount_eur=-8_000, order_ref="7"),
        ParsedTx("Bank", date(2026, 1, 2), "SETTLEMENT", "k2", symbol="ETF", amount_eur=-8_006, order_ref="7"),
        ParsedTx("Bank", date(2026, 2, 1), "FEE", "k3", amount_eur=-10, fee_eur=10),
        ParsedTx("Bank", date(2026, 3, 1), "SELL", "d2", symbol="ETF", quantity=2, amount_eur=2_000, order_ref="8"),
        ParsedTx("Bank", date(2026, 3, 1), "SETTLEMENT", "k4", symbol="ETF", amount_eur=1_884, order_ref="8"),
        ParsedTx("Bank", date(2026, 4, 1), "DIVIDEND", "k5", symbol="ETF", amount_eur=50)])
    from app import settlement
    settlement.reconcile(db)
    price(db, ETF=900)
    r = history.overview(db, TODAY)
    assert r["put_in_eur"] == pytest.approx(5_000) and r["net_worth_eur"] == portfolio.summary(db)["net_worth_eur"] == 7_200 - 1_082
    assert r["gain_eur"] == pytest.approx(1_118) and r["accounts"] == {"fees": -10, "tax": -110}


def test_lost_coins_lower_the_gain(db):  # noqa: F811
    from app import tax_cost
    from app.models import Transaction
    book(db, ("2025-01-01", "BUY", "BTC", 2, -20_000), ("2025-02-01", "SELL", "BTC", 1, 0))
    price(db, BTC=30_000)
    assert history.overview(db, TODAY)["put_in_eur"] < 20_000  # taken out, as far as the app knows
    tax_cost.set_note(db, db.query(Transaction).filter_by(type="SELL").one(), "LOST")
    db.commit()
    r = history.overview(db, TODAY)
    assert (r["put_in_eur"], r["gain_eur"]) == (20_000, 10_000)


def at_month_ends(db, asset, prices, start=(2025, 9)):  # noqa: F811
    year, month = start
    for p in prices:
        year, month = (year, month + 1) if month < 12 else (year + 1, 1)
        db.add(PriceDay(asset_id=asset.id, date=date(year, month, 1) - timedelta(days=1), price_eur=p, source="LS_DAY"))
    db.commit()


def test_time_weighted_return_ignores_when_money_came(db):  # noqa: F811
    """Doubles, then halves: the investment is where it was. Most of the money came before the fall, so the money lost."""
    book(db, ("2025-01-01", "BUY", "AAA", 10, -1_000), ("2025-12-31", "BUY", "AAA", 100, -20_000), asset_class="STOCKS")
    price(db, AAA=100)
    r = history.overview(db, date(2026, 12, 31))
    whole = next(p for p in r["periods"] if p["period"] == "all")
    # Money paid in works from the start of its day, so the small rise of that day counts for all of it
    assert whole["time_weighted"] == pytest.approx(0, abs=2e-3) and whole["money_weighted"] < -0.4 and whole["annualised"]
    assert [y["time_weighted"] for y in r["years"]] == pytest.approx([1.0, -0.5], abs=3e-3)


def test_time_weighted_return_with_withdrawals_and_months(db):  # noqa: F811
    book(db, ("2026-01-01", "BUY", "AAA", 10, -1_000), ("2026-02-15", "SELL", "AAA", 5, 600), asset_class="STOCKS")
    a = db.query(Asset).one()
    db.add_all([PriceDay(asset_id=a.id, date=d, price_eur=p, source="LS_DAY") for d, p in
                [(date(2026, 1, 1), 100), (date(2026, 1, 31), 110), (date(2026, 2, 14), 120), (date(2026, 2, 15), 120), (date(2026, 2, 28), 90), (date(2026, 3, 15), 99)]])
    price(db, AAA=99)
    r = history.overview(db, date(2026, 3, 15))
    assert r["monthly"]["2026"][:4] == pytest.approx([0.10, 90 / 110 - 1, 0.10, None])
    ytd = next(p for p in r["periods"] if p["period"] == "all")
    assert ytd["time_weighted"] == pytest.approx(-0.01) and not ytd["annualised"]


def test_a_period_can_start_between_two_payments(db):  # noqa: F811
    book(db, ("2026-01-01", "BUY", "AAA", 10, -1_000), asset_class="STOCKS")
    a = db.query(Asset).one()
    db.add_all([PriceDay(asset_id=a.id, date=d, price_eur=p, source="LS_DAY") for d, p in [(date(2026, 1, 1), 100), (date(2026, 11, 26), 200), (date(2026, 11, 30), 100)]])
    price(db, AAA=300)
    r = history.overview(db, TODAY)
    month = next(p for p in r["periods"] if p["period"] == "1m")
    assert month["from"] == "2026-11-26" and month["time_weighted"] == pytest.approx(0.5) and month["money_weighted"] == pytest.approx(0.5, abs=1e-3)


def test_risk_needs_a_year_of_stored_prices(db):  # noqa: F811
    book(db, ("2025-09-30", "BUY", "AAA", 10, -1_000), asset_class="STOCKS")
    a, prices = db.query(Asset).one(), [100, 110, 99, 108.9, 98.01, 107.811, 97.0299, 106.73289, 96.059601, 105.6655611, 95.09900499, 104.608905489]
    price(db, AAA=104.6)
    assert "volatility" not in history.overview(db, TODAY)["risk"]  # only a line between two trades
    at_month_ends(db, a, prices)
    r = history.overview(db, date(2026, 9, 15))["risk"]
    assert r["months"] == 11 and "volatility" not in r
    db.add(PriceDay(asset_id=a.id, date=date(2026, 9, 30), price_eur=prices[-1] * 0.9, source="LS_DAY"))
    db.commit()
    r = history.overview(db, date(2026, 10, 1))["risk"]
    returns = [0.1, -0.1] * 6
    assert r["months"] == 12 and r["volatility"] == pytest.approx(stdev(returns) * 12**0.5)
    assert r["max_drawdown"] == pytest.approx(prices[-1] * 0.9 / 110 - 1) and (r["drawdown_from"], r["drawdown_to"]) == ("2025-10-31", "2026-09-30")
    assert r["sharpe"] == pytest.approx((0 - 0.02) / r["volatility"])


def test_contribution_of_this_year_adds_up(db):  # noqa: F811
    book(db, ("2025-12-31", "BUY", "AAA", 10, -1_000), ("2026-06-30", "BUY", "BBB", 1, -100), asset_class="STOCKS")
    price(db, AAA=130, BBB=80)
    r = history.overview(db, TODAY)
    assert {a["symbol"]: a["ytd_eur"] for a in r["assets"]} == {"AAA": 300, "BBB": -20}
    assert sum(a["ytd_eur"] for a in r["assets"]) + r["accounts_ytd_eur"] == pytest.approx(r["years"][-1]["gain_eur"])


def test_route(client):
    assert "since" in client.get("/api/past").json()
