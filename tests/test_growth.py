"""What an asset brought a year over fixed periods, and the return the user expects from it."""
from datetime import date, timedelta

import pytest
from conftest import sign_in
from test_performance import book, db  # noqa: F401

from app import asset_settings, growth, portfolio
from app.models import Asset, Broker, PriceDay, Transaction


def ago(days):
    return date.today() - timedelta(days=days)


def priced(db, symbol, now, days, **more):  # noqa: F811
    a = db.query(Asset).filter_by(symbol=symbol).one()
    a.price_eur, a.price_source = now, "LS"
    for k, v in more.items():
        setattr(a, k, v)
    db.add_all(PriceDay(asset_id=a.id, date=ago(d), price_eur=p, source="LS_DAY") for d, p in days.items())
    db.commit()
    return a


def buy(db, symbol, days, units, eur, **more):  # noqa: F811
    book(db, (ago(days).isoformat(), "BUY", units, -eur), symbol=symbol, **more)


def row(db, symbol):  # noqa: F811
    return next(a for a in growth.overview(db)["assets"] if a["symbol"] == symbol)


def test_growth_a_year(db):  # noqa: F811
    buy(db, "ETF", 100, 1, 100)
    priced(db, "ETF", 200, {4000: 1, 3660: 50, 1830: 100, 1070: 150, 1300: 190})
    past = row(db, "ETF")["past"]
    assert set(past) == {5, 10}  # the price before the last 3 years is too old, and there is none a year ago
    assert past[10]["rate"] == pytest.approx(4 ** 0.1 - 1, abs=1e-6) and past[5]["rate"] == pytest.approx(2 ** 0.2 - 1, abs=1e-6)
    assert past[5]["payouts"] == 0


def test_payouts_count_for_the_years_in_which_it_was_held(db):  # noqa: F811
    buy(db, "ETF", 730, 10, 1000)
    priced(db, "ETF", 100, {1826: 100, 1096: 100, 600: 100, 365: 100, 200: 100})
    book(db, (ago(600).isoformat(), "DIVIDEND", 0, 40), (ago(200).isoformat(), "DIVIDEND", 0, 40), symbol="ETF")
    past = lambda: row(db, "ETF")["past"]  # noqa: E731
    db.query(Broker).one().withholds_kest = False
    db.commit()
    assert past()[1]["payouts"] == pytest.approx(0.04) and past()[1]["rate"] == pytest.approx(0.04)
    assert past()[3]["payouts"] == pytest.approx(0.04) == past()[5]["payouts"]  # two payments in two years
    # what such a broker booked without naming a tax is after tax
    db.query(Broker).one().withholds_kest = True
    db.commit()
    assert past()[1]["payouts"] == pytest.approx(0.04 / 0.725, abs=1e-6)
    db.query(Transaction).filter_by(type="DIVIDEND").update({"tax_withheld_eur": 11})
    db.commit()
    assert past()[1]["payouts"] == pytest.approx(0.04)


def test_payout_after_a_sale_and_in_a_short_time(db):  # noqa: F811
    buy(db, "ETF", 100, 10, 1000)
    book(db, (ago(12).isoformat(), "SELL", 9, 900), (ago(5).isoformat(), "DIVIDEND", 0, 10), symbol="ETF")
    db.query(Broker).one().withholds_kest = False
    priced(db, "ETF", 100, {365: 100, 20: 100})
    assert row(db, "ETF")["past"][1]["payouts"] == pytest.approx(0.01)  # of the 10 units held before, and not four times a year


def test_choice_by_period_and_by_number(db):  # noqa: F811
    buy(db, "A1", 10, 1, 300)
    buy(db, "A2", 10, 1, 100)
    a1, a2 = priced(db, "A1", 300, {365: 250}), priced(db, "A2", 100, {})
    assert portfolio.average_expected_return(db) == 0.1
    growth.choose(db, {"A1": (1, None), "A2": (None, 0.04)})
    db.commit()
    assert (a1.return_years, a1.own_return, a2.return_years, a2.own_return) == (1, None, None, 0.04)
    assert growth.expected(db) == {"A1": 0.2, "A2": 0.04}
    assert portfolio.average_expected_return(db) == growth.overview(db)["average"] == pytest.approx(0.16)
    a1.price_eur = 275  # the period stays, the return follows the price
    db.commit()
    assert growth.expected(db)["A1"] == pytest.approx(0.1)
    a1.price_eur = 1000  # more than anyone should expect
    db.commit()
    assert row(db, "A1")["past"][1]["rate"] == 3 and row(db, "A1")["rate"] == 1
    # saving the settings of the asset keeps the period, a number there replaces it
    asset_settings.save(db, a1, "One", "STOCKS", "", None)
    assert a1.return_years == 1
    asset_settings.save(db, a1, "One", "STOCKS", "", 0.07)
    db.commit()
    assert a1.return_years is None and row(db, "A1")["own"] == 0.07
    growth.choose(db, {"A1": (None, None)})
    db.commit()
    assert growth.expected(db)["A1"] == 0.1
    for bad in ({"A2": (1, None)}, {"A1": (2, None)}, {"A1": (None, 1.5)}, {"NOPE": (None, 0.1)}):
        with pytest.raises(growth.Invalid):
            growth.choose(db, bad)


def test_a_period_without_prices_falls_back_to_the_settings(db):  # noqa: F811
    buy(db, "A1", 10, 1, 300)
    a = priced(db, "A1", 300, {}, return_years=5)
    assert growth.expected(db) == {"A1": 0.1} and row(db, "A1")["years"] is None
    a.price_source = "PLAN"
    db.commit()
    assert not row(db, "A1")["market"]


def test_a_new_asset_shares_the_history_of_the_one_it_is_shown_under(db):  # noqa: F811
    buy(db, "BTC", 10, 1, 1000, asset_class="CRYPTO")
    buy(db, "ETP", 10, 1, 500)
    priced(db, "BTC", 1000, {1826: 500, 365: 800})
    priced(db, "ETP", 500, {365: 300}, part_of="BTC")
    only, = growth.overview(db)["assets"]
    assert only["symbol"] == "BTC" and only["value_eur"] == 1500 and only["past"][1]["rate"] == 0.25
    growth.choose(db, {"BTC": (5, None)})
    db.commit()
    assert growth.expected(db) == {"BTC": pytest.approx(2 ** 0.2 - 1, abs=1e-6), "ETP": pytest.approx(2 ** 0.2 - 1, abs=1e-6)}
    db.query(Asset).filter_by(symbol="ETP").one().return_years = None
    db.commit()
    mixed = row(db, "BTC")
    assert mixed["mixed"] and mixed["years"] is None and mixed["rate"] == pytest.approx((1000 * (2 ** 0.2 - 1) + 50) / 1500, abs=1e-5)


def test_growth_routes(client, google):
    sign_in(client, google, "alice@example.com")
    csv = ("Date,Asset,Platform,Type,Quantity,Fee,Fee Currency,Price,Price Currency,FX Rate,Value EUR,Comment\n"
           "2026-01-05,GROWA,Manual,BUY,1,0,EUR,100,EUR,1,-100,growa\n")
    assert client.post("/api/import", files={"file": ("x.csv", csv)}).status_code == 200
    assert "GROWA" in [a["symbol"] for a in client.get("/api/growth").json()["assets"]]
    saved = client.put("/api/growth", json=[{"symbol": "GROWA", "rate": 0.03}])
    assert next(a for a in saved.json()["assets"] if a["symbol"] == "GROWA")["rate"] == 0.03
    assert client.get("/api/dashboard").json()["summary"]["expected_return"] == saved.json()["average"]
    assert client.get("/api/assets/GROWA/settings").json()["expected_return"] == 0.03
    assert client.put("/api/growth", json=[{"symbol": "GROWA", "years": 10}]).status_code == 422
    assert client.put("/api/growth", json=[{"symbol": "GROWA", "rate": 2}]).status_code == 422
    sign_in(client, google, "bob@example.com")
    assert "GROWA" not in [a["symbol"] for a in client.get("/api/growth").json()["assets"]]
    assert client.put("/api/growth", json=[{"symbol": "GROWA", "rate": 0.05}]).status_code == 422
