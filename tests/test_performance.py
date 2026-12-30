"""Performance per asset: cash movements, transfers, groups, missing prices. And the settings of an asset."""
from datetime import date, timedelta

import pytest
from conftest import sign_in
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import asset_settings, growth, ingest, performance, portfolio, prices
from app.db import Base, user_session
from app.importers.base import ParsedTx
from app.models import Asset, Broker, PriceDay, Transaction, User, Wallet

TODAY = date(2026, 12, 26)
Y0 = date(2025, 12, 31)


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as s:
        s.add(User(name="A"))
        s.commit()
    with user_session(1, factory) as s:
        yield s


def book(db, *rows, symbol="ETF", broker="B", asset_class="STOCKS"):
    n = db.query(Transaction).count()
    ingest.store(db, [ParsedTx(broker, date.fromisoformat(d), kind, f"{n + i}", symbol=symbol, asset_class=asset_class, quantity=q, amount_eur=eur)
                      for i, (d, kind, q, eur) in enumerate(rows)])


def priced(db, now, days, symbol="ETF"):
    a = db.query(Asset).filter_by(symbol=symbol).one()
    a.price_eur, a.price_source = now, "LS"
    db.add_all(PriceDay(asset_id=a.id, date=date.fromisoformat(d) if isinstance(d, str) else d, price_eur=p, source="LS_DAY") for d, p in days.items())
    db.commit()
    return a


def results(db, symbol="ETF"):
    return next(a for a in performance.overview(db, TODAY)["assets"] if a["symbol"] == symbol)["periods"]


@pytest.mark.parametrize("period, today, start", [
    ("1m", date(2026, 3, 31), date(2026, 2, 28)), ("1m", date(2026, 1, 15), date(2025, 12, 15)), ("3m", date(2026, 2, 28), date(2025, 11, 28)),
    ("1y", date(2028, 2, 29), date(2027, 2, 28)), ("ytd", date(2026, 1, 1), Y0), ("all", TODAY, None)])
def test_period_starts(period, today, start):
    assert performance.start_of(period, today) == start


def test_a_purchase_is_no_gain(db):
    book(db, ("2025-01-01", "BUY", 10, -900), ("2026-12-26", "BUY", 90, -9900))
    priced(db, 110, {Y0: 100})
    r = results(db)["ytd"]
    assert (r["start_value_eur"], r["net_purchases_eur"], r["end_value_eur"], r["gain_eur"]) == (1000, 9900, 11000, 100)
    assert r["return"] == pytest.approx(0.1) and r["price_change"] == pytest.approx(0.1)  # today's purchase had no time to earn anything


def test_buying_before_a_fall_costs_more_than_the_price_says(db):
    book(db, ("2025-01-01", "BUY", 10, -1000), ("2026-06-30", "BUY", 10, -2000))
    priced(db, 100, {Y0: 100, "2026-06-30": 200})
    r = results(db)["ytd"]
    assert r["gain_eur"] == -1000 and r["price_change"] == 0 and r["return"] < -0.3


def test_sales_and_distributions_count_as_money_back(db):
    book(db, ("2025-01-01", "BUY", 20, -2000), ("2026-06-30", "SELL", 10, 1200), ("2026-07-01", "DIVIDEND", 0, 50))
    priced(db, 120, {Y0: 100})
    r = results(db)["ytd"]
    assert (r["net_purchases_eur"], r["distributions_eur"], r["gain_eur"]) == (-1200, 50, 450)
    assert r["return"] > 0.2


def test_days_without_a_holding_do_not_count(db):
    book(db, ("2026-01-01", "BUY", 10, -1000), ("2026-01-11", "SELL", 10, 1000), ("2026-12-16", "BUY", 10, -1000))
    priced(db, 90, {})
    r = results(db)["ytd"]
    assert (r["gain_eur"], r["days_held"], r["price_change"]) == (-100, 20, None)
    assert r["return"] == pytest.approx(-0.1) and r["return_pa"] is None


def test_more_than_a_year_is_also_per_year(db):
    book(db, ((TODAY - timedelta(days=730)).isoformat(), "BUY", 10, -1000))
    priced(db, 121, {})
    r = results(db)["all"]
    assert r["return"] == pytest.approx(0.21, abs=0.002) and r["return_pa"] == pytest.approx(0.1, abs=0.002)


def test_flatex_fees_come_on_top(db):
    book(db, ("2026-02-01", "BUY", 10, -1000))
    t = db.query(Transaction).one()
    t.fee_eur, t.order_ref = 10, "1"
    priced(db, 100, {})
    assert results(db)["all"]["gain_eur"] == -10
    t.order_ref = None  # Bitpanda: the amount already includes the fee
    db.commit()
    assert results(db)["all"]["gain_eur"] == 0


def test_no_result_without_a_price_at_the_start(db):
    book(db, ("2025-01-01", "BUY", 10, -1000))
    a = priced(db, 100, {Y0 - timedelta(days=60): 90})
    db.query(PriceDay).filter(PriceDay.date > Y0 - timedelta(days=60)).delete()
    p = performance.overview(db, TODAY)
    assert p["assets"][0]["periods"]["ytd"] is None and p["missing"]["ytd"] == ["ETF"] and p["total"]["ytd"] is None
    assert performance.series(db, "ETF", "ytd", TODAY) == {"points": []}
    a.price_source = "MANUAL"  # an apartment is worth what was entered until that changes
    db.commit()
    assert results(db)["ytd"]["gain_eur"] == 100


def coins(db, *more):
    book(db, ("2026-01-10", "BUY", 1, -50_000), ("2026-02-01", "SELL", 0.5, 0), *more, symbol="BTC", asset_class="CRYPTO", broker="Bitpanda")
    book(db, ("2026-02-03", "BUY", 0.5, 0), symbol="BTC", asset_class="CRYPTO", broker="Cold")
    db.add(Wallet(broker_id=db.query(Broker).filter_by(name="Cold").one().id, chain="bitcoin", address="x"))
    return priced(db, 80_000, {"2026-01-10": 50_000, "2026-02-01": 60_000, "2026-02-03": 90_000, "2026-03-01": 70_000}, "BTC")


def test_own_transfers_are_no_cash_movement_and_never_missing(db):
    coins(db)
    row = next(a for a in performance.overview(db, TODAY)["assets"])
    assert len(row["places"]) == 2 and row["value_eur"] == 80_000
    r = row["periods"]["ytd"]
    assert (r["net_purchases_eur"], r["gain_eur"], r["unlinked"]) == (50_000, 30_000, False)
    line = {d: (v, p) for d, v, p in performance.series(db, "BTC", "ytd", TODAY)["points"]}
    assert line["2026-02-02"] == (60_000, 50_000) and line[TODAY.isoformat()] == (80_000, 50_000)


def test_coins_that_leave_count_at_their_value(db):
    coins(db, ("2026-03-01", "SELL", 0.2, 0))
    r = results(db, "BTC")["ytd"]
    assert (r["net_purchases_eur"], r["gain_eur"], r["unlinked"]) == (36_000, 28_000, True)


def test_rewards_are_a_gain_but_a_deposit_of_coins_is_not(db):
    coins(db, ("2026-03-01", "BUY", 0.01, 0))
    assert (results(db, "BTC")["ytd"]["gain_eur"], results(db, "BTC")["ytd"]["unlinked"]) == (30_800, False)
    book(db, ("2026-03-02", "BUY", 0.5, 0), symbol="BTC", broker="Bitpanda")
    r = results(db, "BTC")["ytd"]
    assert (r["net_purchases_eur"], r["unlinked"]) == (85_000, True)


def test_assets_shown_under_another(db):
    coins(db)
    book(db, ("2026-02-01", "BUY", 1000, -5000), symbol="ETP")
    etp = priced(db, 4, {}, "ETP")
    alone = performance.overview(db, TODAY)
    asset_settings.save(db, etp, " Bitcoin  ETP ", "CRYPTO", "BTC", None)
    db.commit()
    together = performance.overview(db, TODAY)
    [row] = together["assets"]
    assert (row["symbol"], row["value_eur"], row["weight"], len(row["places"])) == ("BTC", 84_000, 1, 3)
    assert row["periods"]["ytd"]["gain_eur"] == 29_000
    assert together["total"] == alone["total"]
    assert performance.series(db, "BTC", "ytd", TODAY)["points"][-1][1] == 84_000
    assert performance.series(db, "ETP", "ytd", TODAY) is None


def test_growth():
    assert performance.growth([(100, 100.0)], 110.0, 100) == pytest.approx(1.1)
    assert performance.growth([(0, 100.0)], 110.0, 0) is None
    assert performance.growth([], 110.0, 10) is None


# ---- settings ----

def test_own_class_changes_the_allocation_but_not_what_feeds_see(db):
    book(db, ("2026-02-01", "BUY", 1, -50_000), symbol="BTC", asset_class="CRYPTO")
    btc = db.query(Asset).one()
    asset_settings.save(db, btc, "Gold 2.0", "METALS", "", None)
    db.commit()
    assert portfolio.summary(db)["by_class"] == {"METALS": 50_000} and portfolio.holdings(db)[0]["name"] == "Gold 2.0"
    assert prices.Kraken().covers(btc)
    asset_settings.save(db, btc, "Bitcoin", "CRYPTO", "", None)
    assert btc.own_class == ""


def test_expected_return_is_weighted_by_value(db):
    assert portfolio.average_expected_return(db) == 0.1
    book(db, ("2026-02-01", "BUY", 1, -3000), symbol="A1")
    book(db, ("2026-02-01", "BUY", 1, -1000), symbol="A2")
    a1 = db.query(Asset).filter_by(symbol="A1").one()
    asset_settings.save(db, a1, "A1", "STOCKS", "", 0.0)
    db.commit()
    assert portfolio.average_expected_return(db) == 0.025
    assert portfolio.freedom(db)["scenario"]["expected_return"] == 0.025
    assert portfolio.freedom(db, expected_return=0.07)["scenario"]["expected_return"] == 0.07


def test_cash_counts_in_the_allocation_and_has_its_own_return(db):
    book(db, ("2026-02-01", "BUY", 1, -3000), symbol="ETF")
    book(db, ("2026-02-01", "BUY", 500, -500), symbol="EURC", asset_class="CASH")
    broker = db.query(Broker).one()
    broker.cash_eur, broker.cash_on = 1500, date(2026, 2, 2)
    db.commit()
    s = portfolio.summary(db)
    assert s["by_class"] == {"STOCKS": 3000, "CASH": 2000} and s["brokers"][0]["value_eur"] == 5000
    assert (s["assets_eur"], s["cash_eur"], s["net_worth_eur"]) == (3500, 1500, 5000)
    assert s["expected_return"] == 0.06  # 10 % on the fund, nothing on cash and the stablecoin
    portfolio.set_setting(db, "cash_return", "0.02")
    db.commit()
    seen = growth.overview(db)
    assert seen["average"] == 0.068 and seen["cash"] == {"value_eur": 1500, "rate": 0.02}
    assert {a["symbol"]: a["general"] for a in seen["assets"]} == {"ETF": 0.1, "EURC": 0.02}
    broker.cash_eur = -1000  # a loan is no negative cash
    db.commit()
    s = portfolio.summary(db)
    assert s["by_class"] == {"STOCKS": 3000, "CASH": 500} and s["brokers"][0]["value_eur"] == 3500
    assert (s["loans_eur"], s["net_worth_eur"], s["expected_return"]) == (1000, 2500, pytest.approx(0.088571, abs=1e-6))


def test_settings_routes(client, google):
    sign_in(client, google, "alice@example.com")
    head = "Date,Asset,Platform,Type,Quantity,Fee,Fee Currency,Price,Price Currency,FX Rate,Value EUR,Comment\n"
    csv = head + "".join(f"2026-01-05,{s},Manual,BUY,1,0,EUR,100,EUR,1,-100,perf-{s}\n" for s in ("PERFA", "PERFB", "PERFC"))
    assert client.post("/api/import", files={"file": ("x.csv", csv)}).status_code == 200
    ok = {"name": "One", "asset_class": "METALS", "part_of": "PERFB", "expected_return": 0.05}
    put = lambda symbol, **more: client.put(f"/api/assets/{symbol}/settings", json={**ok, **more})  # noqa: E731
    saved = put("PERFA").json()
    assert (saved["name"], saved["asset_class"], saved["part_of"], saved["expected_return"]) == ("One", "METALS", "PERFB", 0.05)
    assert [m["symbol"] for m in client.get("/api/assets/PERFB/settings").json()["members"]] == ["PERFA"]
    for symbol, bad in [("PERFA", {"name": " "}), ("PERFA", {"asset_class": "X"}), ("PERFA", {"expected_return": 7}), ("PERFC", {"part_of": "PERFC"}),
                        ("PERFC", {"part_of": "PERFA"}), ("PERFB", {"part_of": "PERFC"}), ("PERFC", {"part_of": "NOPE"})]:
        assert put(symbol, **bad).status_code == 422, (symbol, bad)
    assert client.get("/api/assets/PERFC/settings").json()["part_of"] == ""
    symbols = [a["symbol"] for a in client.get("/api/performance").json()["assets"]]
    assert "PERFB" in symbols and "PERFA" not in symbols
    assert client.get("/api/performance/PERFB?period=all").json()["points"]
    assert client.get("/api/performance/PERFA").status_code == 404 and client.get("/api/performance/PERFB?period=2w").status_code == 422
    # imports keep the name
    client.post("/api/import", files={"file": ("x.csv", csv.replace("perf-", "again-"))})
    assert client.get("/api/assets/PERFA/settings").json()["name"] == "One"
    sign_in(client, google, "bob@example.com")
    assert client.get("/api/assets/PERFA/settings").status_code == put("PERFA").status_code == client.get("/api/performance/PERFB").status_code == 404


def test_volatility_of_todays_mix(db):
    """Two kinds of assets that don't move together vary less than their average, and a loan makes everything vary more."""
    assert portfolio.expected_volatility(db) == 0
    book(db, ("2025-01-01", "BUY", 1, -100))
    priced(db, 100, {})
    assert portfolio.expected_volatility(db) == 0.17
    book(db, ("2025-01-01", "BUY", 1, -100), symbol="BTC", asset_class="CRYPTO")
    priced(db, 100, {}, symbol="BTC")
    assert portfolio.expected_volatility(db) == 0.31  # not 0.36
    broker = db.query(Broker).one()
    broker.cash_eur, broker.cash_on = -100, date(2025, 1, 2)
    db.commit()
    assert portfolio.net_worth(db) == 100 and portfolio.expected_volatility(db) == 0.62
    assert portfolio.freedom(db)["range"]["volatility"] == 0.62 and "range" not in portfolio.freedom(db, with_range=False)
