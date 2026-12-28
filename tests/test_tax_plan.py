"""The year-end tax planner. All figures are made up."""
from datetime import date

import pytest
from test_tax_cost import book, db, price  # noqa: F401  (fixture)
from test_tax_return import ETP, FUND, bank

from app import ingest, tax_plan, tax_return
from app.importers.base import ParsedTx
from app.models import Asset, Broker

TODAY = date(2026, 12, 27)


def plan(db):  # noqa: F811
    return tax_plan.overview(db, TODAY)


def value(db, symbol, eur):  # noqa: F811
    db.query(Asset).filter_by(symbol=symbol).one().price_eur = eur
    db.commit()


def fund_income(db):  # noqa: F811
    """4,000 to tax: 1,100 of KESt."""
    return bank(db, ("2025-01-01", "BUY", FUND, 100, -10_000, 0), ("2026-06-01", "TAX", FUND, 0, -1_100, 1_100))


def test_the_loss_of_coins_lowers_the_tax_on_fund_income(db):  # noqa: F811
    fund_income(db)
    book(db, ("2023-01-10", "BUY", "BTC", 1, -18_200))
    price(db, BTC=13_000)
    value(db, FUND, 120)
    p = plan(db)
    [btc] = p["positions"]  # the fund has a gain
    assert (p["mode"], p["tax_eur"], p["can_save_eur"], p["useful_eur"]) == ("LOSSES", 1_100, 1_100, 4_000)
    assert (btc["value_eur"], btc["gain_eur"], btc["sell_eur"], btc["coin"]) == (13_000, -5_200, 10_000, True)
    assert btc["gain_per_eur"] == pytest.approx(-0.4)


def test_the_proposed_sale_really_brings_the_tax_to_zero(db):  # noqa: F811
    """Book it and ask the tax return, with old coins that leave first."""
    fund_income(db)
    book(db, ("2020-01-10", "BUY", "BTC", 0.2, -1_000), ("2023-01-10", "BUY", "BTC", 1, -18_200))
    price(db, BTC=13_000)
    value(db, FUND, 120)
    [btc] = plan(db)["positions"]
    assert (btc["tax_free_first_eur"], btc["gain_eur"], btc["sell_eur"]) == (2_600, -5_200, 12_600)
    book(db, ("2026-12-28", "SELL", "BTC", btc["sell_eur"] / 13_000, btc["sell_eur"]))
    t = tax_return.overview(db, 2026, TODAY)["totals"]
    assert t["result_eur"] == 0 and t["tax_eur"] == 0 and t["balance_eur"] == -1_100
    after = plan(db)
    assert after["positions"] == [] and after["can_save_eur"] == 0


def test_the_largest_loss_goes_first_and_the_rest_is_filled_up(db):  # noqa: F811
    fund_income(db)
    book(db, ("2023-01-10", "BUY", "BTC", 1, -13_000), ("2023-01-10", "BUY", "ETH", 1, -4_000), ("2023-01-10", "BUY", "XRP", 1, -1_100))
    price(db, BTC=10_000, ETH=2_000, XRP=1_000)
    value(db, FUND, 120)
    p = plan(db)
    assert [(r["symbol"], r["sell_eur"]) for r in p["positions"]] == [("BTC", 10_000), ("ETH", 1_000), ("XRP", 0)]
    price(db, BTC=12_500, ETH=3_900, XRP=1_099.5)  # too little loss for all of it; below 1 EUR isn't worth a sale
    p = plan(db)
    assert p["can_save_eur"] == 165 and [(r["symbol"], r["sell_eur"]) for r in p["positions"]] == [("BTC", 12_500), ("ETH", 3_900)]


def test_foreign_tax_is_credited_but_not_paid_back(db):  # noqa: F811
    """So a loss is of no use for the part that is already covered."""
    ingest.store(db, [ParsedTx("Bank", date(2026, 5, 1), "DIVIDEND", "x", symbol="US0000000001", name="Share", asset_class="STOCKS", quantity=0, amount_eur=1_000,
                               tax_withheld_eur=125, foreign_tax_eur=150)])
    book(db, ("2023-01-10", "BUY", "BTC", 1, -2_000))
    price(db, BTC=1_000)
    p = plan(db)
    assert (p["tax_eur"], p["foreign_tax_eur"], p["can_save_eur"], p["useful_eur"]) == (125, 150, 125, 454.55)


def test_losses_that_are_left_make_gains_free_of_tax(db):  # noqa: F811
    bank(db, ("2025-01-01", "BUY", FUND, 100, -10_000, 0), ("2025-01-01", "BUY", ETP, 100, -5_000, 0), ("2026-02-01", "SELL", ETP, 50, 1_500, 0))
    value(db, FUND, 200)
    value(db, ETP, 20)
    p = plan(db)
    [fund] = p["positions"]  # not the position at a loss
    assert (p["mode"], p["useful_eur"], p["tax_eur"], p["can_save_eur"]) == ("GAINS", 1_000, 0, 275)
    assert (fund["symbol"], fund["gain_eur"], fund["sell_eur"]) == (FUND, 10_000, 2_000)


def test_nothing_to_do(db):  # noqa: F811
    p = plan(db)
    assert (p["positions"], p["can_save_eur"], p["useful_eur"]) == ([], 0, 0)
    book(db, ("2023-01-10", "BUY", "BTC", 1, -2_000))
    price(db, BTC=1_000)
    assert plan(db)["positions"] == []  # a loss, but no income


def test_the_report_of_a_broker_counts(db):  # noqa: F811
    fund_income(db)
    book(db, ("2023-01-10", "BUY", "BTC", 1, -18_200))
    price(db, BTC=13_000)
    value(db, FUND, 120)
    tax_return.set_report(db, 2026, db.query(Broker).filter_by(name="Bank").one(), {"936": 2_000, "899": 550}, complete=True)
    db.commit()
    assert plan(db)["can_save_eur"] == 550 and plan(db)["positions"][0]["sell_eur"] == 5_000


@pytest.mark.parametrize("year,day", [(2026, "2026-12-29"), (2027, "2027-12-29"), (2028, "2028-12-27"), (2023, "2023-12-27")])
def test_two_trading_days_to_settle(year, day):
    assert tax_plan.settled_by(year).isoformat() == day


def test_the_page_gets_it(client):
    r = client.get("/api/tax-plan")
    assert r.status_code == 200 and r.json()["year"] == date.today().year
