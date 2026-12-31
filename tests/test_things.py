"""Things owned outside of any broker: gold coins, and things that lose value on a schedule."""
from datetime import date, datetime, timedelta

import httpx
import pytest
from conftest import sign_in
from sqlalchemy import select

from app import charts, main, prices, things
from app.db import SessionLocal, user_session
from app.models import Asset, Candle, PriceDay, Snapshot, Thing, Transaction

TODAY = date.today()
FLAT = {"kind": "WEAR", "name": "Flat", "start_eur": 50000, "start_on": "2014-01-01", "method": "LINE", "rate": 0.01}


def coins(**more):
    return {"kind": "GOLD", "name": "Gold coins", "quantity": 18, "each_eur": 1468, "bought": "2019-03-01", "cut": 0.01, **more}


@pytest.fixture
def gold(monkeypatch):
    monkeypatch.setattr(main, "_gold_quote", lambda: prices.Quote(3000.0, datetime(2026, 12, 26, 12)))


@pytest.fixture
def client(client, google, monkeypatch):
    """Signed in as someone who has nothing else."""
    monkeypatch.setenv("ALLOWED_EMAILS", "things@example.com, bob@example.com")
    sign_in(client, google, "things@example.com")
    yield client
    for t in client.get("/api/things").json():
        client.delete(f"/api/things/{t['symbol']}")


def add(client, body, status=201):
    r = client.post("/api/things", json=body)
    assert r.status_code == status, r.text
    return r.json().get("symbol") if status == 201 else r.json()["detail"]


def held(client, symbol):
    return next(h for h in client.get("/api/holdings").json() if h["symbol"] == symbol)


def thing(client, symbol):
    return next(t for t in client.get("/api/things").json() if t["symbol"] == symbol)


# ---- schedule ----
def wear(**more):
    return Thing(**{"kind": "WEAR", "start_eur": 1000.0, "start_on": date(2020, 1, 1), "method": "LINE", "rate": 0.1, **more})


@pytest.mark.parametrize("more, day, value", [
    ({}, date(2020, 1, 1), 1000), ({}, date(2019, 1, 1), 1000), ({}, date(2024, 1, 1), 600), ({}, date(2040, 1, 1), 0),
    ({"method": "REST", "rate": 0.5}, date(2024, 1, 1), 62.5), ({"rate": 0.0}, date(2040, 1, 1), 1000),
    ({"method": "DATE", "end_eur": 200.0, "end_on": date(2024, 1, 1)}, date(2022, 1, 1), 600), ({"method": "DATE", "end_eur": 200.0, "end_on": date(2024, 1, 1)}, date(2030, 1, 1), 200),
    # corrected: the old schedule until then, the same yearly amount from there on
    ({"fixed_eur": 500.0, "fixed_on": date(2022, 1, 1)}, date(2021, 12, 31), 800), ({"fixed_eur": 500.0, "fixed_on": date(2022, 1, 1)}, date(2024, 1, 1), 300),
])
def test_schedule(more, day, value):
    assert things.worth(wear(**more), day) == pytest.approx(value, abs=0.5)


def test_a_thing_that_loses_value(client):
    s = add(client, FLAT)
    years = (TODAY - date(2014, 1, 1)).days / 365.25
    h = held(client, s)
    assert h["value_eur"] == pytest.approx(50000 - 500 * years, abs=0.01)
    assert (h["cost_eur"], h["asset_class"], h["price_source"], h["broker"]) == (50000, "FIXED ASSET", "PLAN", "My things")
    past = client.get("/api/past").json()
    assert past["since"] == "2014-01-01"
    assert next(y for y in past["years"] if y["year"] == 2015)["gain_eur"] == pytest.approx(-500, abs=2)
    line = client.get(f"/api/performance/{s}?period=all").json()["points"]
    assert line[0][1:] in ([0, 0], [50000, 50000]) and line[-1][1] == pytest.approx(h["value_eur"], abs=0.01)
    t = thing(client, s)
    assert t["next_year_eur"] == pytest.approx(500, abs=1) and len(t["ahead"]) == 20
    assert client.get("/api/charts").json() == []  # it has no market price


def test_changing_and_correcting(client):
    s = add(client, FLAT)
    assert client.put(f"/api/things/{s}", json={**FLAT, "name": "My flat", "start_eur": 40000, "rate": 0}).status_code == 200
    assert (held(client, s)["value_eur"], held(client, s)["cost_eur"], held(client, s)["name"]) == (40000, 40000, "My flat")
    assert client.put(f"/api/things/{s}/value", json={"value_eur": 30000, "on": TODAY.isoformat()}).status_code == 200
    assert held(client, s)["value_eur"] == 30000
    assert client.put(f"/api/things/{s}/value", json={"value_eur": None}).status_code == 200
    assert held(client, s)["value_eur"] == 40000


def test_days_that_pass_are_filled(client):
    s = add(client, FLAT)
    with SessionLocal() as db:
        a = db.query(Asset).filter_by(symbol=s).one()
        db.query(PriceDay).filter(PriceDay.asset_id == a.id, PriceDay.date > TODAY - timedelta(days=10)).delete()
        a.price_eur = 1.0
        db.commit()
        things.refresh(db)
        db.commit()
        assert db.query(PriceDay).filter(PriceDay.asset_id == a.id).count() == (TODAY - date(2014, 1, 1)).days + 1
        assert a.price_eur == pytest.approx(held(client, s)["price_eur"]) and a.price_eur > 40000


@pytest.mark.parametrize("more, words", [
    ({"name": " "}, "name"), ({"start_on": (TODAY + timedelta(days=2)).isoformat()}, "future"), ({"method": "DATE"}, "end"),
    ({"method": "DATE", "end_eur": 60000, "end_on": "2030-01-01"}, "above"), ({"method": "DATE", "end_eur": 1, "end_on": "2013-01-01"}, "after")])
def test_a_wrong_schedule_changes_nothing(client, more, words):
    assert words in add(client, {**FLAT, **more}, 422)
    assert client.get("/api/things").json() == []
    assert client.get("/api/holdings").json() == []


def test_the_freedom_plan_leaves_it_out(client, gold):
    add(client, coins())
    before = client.get("/api/freedom?monthly_spend=1000").json()
    s = add(client, FLAT)
    after = client.get("/api/freedom?monthly_spend=1000").json()
    assert after["rows"] == before["rows"] and after["left_out_eur"] == held(client, s)["value_eur"] and before["left_out_eur"] == 0
    client.put(f"/api/things/{s}", json={**FLAT, "in_plan": True})
    assert client.get("/api/freedom?monthly_spend=1000").json()["rows"][0]["assets"] > before["rows"][0]["assets"] + 40000


# ---- gold coins ----
def test_gold_coins(client, gold):
    s = add(client, coins())
    h = held(client, s)
    assert (h["quantity"], h["price_eur"], h["value_eur"], h["cost_eur"]) == (18, 2970, 53460, 26424)
    row = next(p for p in client.get("/api/tax").json()["positions"] if p["symbol"] == s)
    assert (row["taxable_gain_eur"], row["tax_free_gain_eur"], row["income_gain_eur"]) == (0, 27036, 0)
    assert client.get("/api/tax").json()["if_sold"]["tax_eur"] == 0
    perf = client.get("/api/performance").json()
    assert perf["assets"][0]["thing"] and perf["total"]["all"] is None


def test_buying_and_selling_coins(client, gold):
    s = add(client, coins())
    url = f"/api/things/{s}/bookings"
    assert client.post(url, json={"type": "BUY", "quantity": 2, "each_eur": 2900, "date": TODAY.isoformat()}).status_code == 201
    t = client.post(url, json={"type": "SELL", "quantity": 8, "each_eur": 2950, "date": TODAY.isoformat()}).json()[0]
    assert held(client, s)["quantity"] == 12
    assert (t["tax_free_gain_eur"], t["short_gain_eur"]) == (10 * (2970 - 1468), 2 * 70)  # the oldest were sold
    r = client.post(url, json={"type": "SELL", "quantity": 13, "each_eur": 2950, "date": TODAY.isoformat()})
    assert r.status_code == 422 and "more coins" in r.json()["detail"] and held(client, s)["quantity"] == 12
    first, bought, sold = t["bookings"]
    assert client.delete(f"{url}/{first['id']}").status_code == 422  # then more would have been sold than were there
    assert client.put(f"{url}/{first['id']}", json={"type": "BUY", "quantity": 18, "each_eur": 1200, "date": "2019-03-01"}).status_code == 200
    assert client.delete(f"{url}/{sold['id']}").status_code == 200
    assert held(client, s)["cost_eur"] == 18 * 1200 + 2 * 2900
    assert client.delete(f"{url}/{bought['id']}").status_code == 200
    assert client.delete(f"{url}/{first['id']}").status_code == 422  # the last one


@pytest.mark.parametrize("bought, first_free", [(date(2025, 12, 26), date(2026, 12, 27)), (date(2024, 2, 29), date(2025, 3, 1))])
def test_tax_free_only_after_more_than_a_year(bought, first_free):
    assert things._after_a_year(bought) == first_free


def test_changing_the_dealers_cut_changes_all_prices(client, gold):
    s = add(client, coins())
    client.put(f"/api/things/{s}", json={"kind": "GOLD", "name": "Coins", "cut": 0.1})
    assert held(client, s)["price_eur"] == pytest.approx(2700)
    assert [p[1] for p in client.get(f"/api/prices/{s}").json()["points"]] == [pytest.approx(2700)]


def test_without_a_gold_price_they_are_worth_their_cost(client):
    s = add(client, coins())
    assert held(client, s)["value_eur"] == 26424 and thing(client, s)["gold_eur"] is None


def test_kraken_prices_the_coins(client, monkeypatch):
    s = add(client, coins())
    day = datetime(2026, 12, 26, 12)

    def answer(request):
        path = request.url.path.rsplit("/", 1)[1]
        body = {"AssetPairs": {"PAXGEUR": {"wsname": "PAXG/EUR"}}, "Ticker": {"PAXGEUR": {"a": ["3000"], "b": ["3000"], "c": ["3000"]}},
                "OHLC": {"PAXGEUR": [[int((day.replace(hour=0) - timedelta(days=n)).timestamp()), "1990", "2010", "1980", "2000", "2000", "1", 1] for n in (3, 2)]}}[path]
        return httpx.Response(200, json={"error": [], "result": body})

    monkeypatch.setattr(prices.KrakenDays, "PAUSE_S", 0)
    assert prices.Kraken(httpx.MockTransport(answer), lambda: day).tick() == 0  # they are no cryptocurrency
    assert prices.Gold(httpx.MockTransport(answer), lambda: day).tick() == 1
    assert held(client, s)["price_eur"] == pytest.approx(2970)
    prices.GoldDays(httpx.MockTransport(answer), lambda: day).tick()
    assert [p[1] for p in client.get(f"/api/prices/{s}").json()["points"] if p[0] > "2020"] == [pytest.approx(1980)] * 2 + [pytest.approx(2970)]


# ---- both ----
def test_removing_leaves_nothing(client, gold):
    a, b = add(client, coins()), add(client, FLAT)
    assert client.delete(f"/api/things/{a}").status_code == 200 and client.delete(f"/api/things/{b}").status_code == 200
    with SessionLocal() as db:
        assert not db.query(Thing).count() and not db.query(Transaction).filter(Transaction.external_id.like("thing-%")).count()
        assert not db.query(Asset).filter(Asset.symbol.in_([a, b])).count()


def test_nobody_else_sees_them(client, google, gold):
    s = add(client, coins())
    sign_in(client, google, "bob@example.com")
    assert client.get("/api/things").json() == []
    assert client.delete(f"/api/things/{s}").status_code == 404 and client.put(f"/api/things/{s}/value", json={"value_eur": 1}).status_code == 404
    sign_in(client, google, "things@example.com")
    assert held(client, s)


def test_feeds_and_prices_cannot_be_set(client):
    s = add(client, FLAT)
    assert client.put(f"/api/assets/{s}/price", json={"price_eur": 1}).status_code == 409
    assert client.put(f"/api/assets/{s}/feed", json={"feed": "MANUAL", "price_eur": 1}).status_code == 422


def test_candles_are_after_the_dealers_cut(client, gold):
    symbol = add(client, coins(cut=0.1))
    with SessionLocal() as s:
        a = s.scalars(select(Asset).where(Asset.symbol == symbol).order_by(Asset.id.desc())).first()
        uid = a.user_id
    feed, at = prices.GoldHours(), datetime(2026, 12, 26, 12)
    with user_session(uid, SessionLocal) as s:
        a = s.get(Asset, a.id)
        feed._save(s, a, "H", {at: charts.Bar(1000, 1000, 1100, 900, 5)})
        s.commit()
        assert charts._stored(s, a, "H")[at] == charts.Bar(900, 900, pytest.approx(990), 810, 5)
        things.change_gold(s, s.get(things.Thing, a.id), "Coin", 0.55, True)
        s.commit()
        assert charts._stored(s, a, "H")[at] == charts.Bar(pytest.approx(450), pytest.approx(450), pytest.approx(495), pytest.approx(405), 5)
    assert client.delete(f"/api/things/{symbol}").status_code == 200
    with SessionLocal() as s:
        assert not s.scalars(select(Candle).where(Candle.asset_id == a.id)).all()


def test_coins_added_later_in_the_day_get_their_history(client, gold):
    feed = prices.GoldDays()
    feed.done[prices.GOLD_TOKEN] = TODAY
    assert not feed._due(prices.GOLD_TOKEN, TODAY)
    add(client, coins())
    assert feed._due(prices.GOLD_TOKEN, TODAY)
