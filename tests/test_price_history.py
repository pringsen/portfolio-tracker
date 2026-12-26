"""Price history: what is noted for each day, Kraken's daily closes, and files with prices."""
import json
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
from test_prices import ETF, NOW, Clock, Net, asset, hold, name, people, trade  # noqa: F401

from app import price_history, prices
from app.db import user_session
from app.importers import ImportError_
from app.importers.price_file import parse_price_file
from app.models import Asset, PriceDay, utcnow

TODAY = NOW.date()
YESTERDAY = TODAY - timedelta(days=1)


def ts(day):
    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp())


class Candles(Net):
    """Kraken with daily candles for the last `n` days and 3 weekly ones, the last of each still running."""

    def __init__(self, clock, n=4):
        super().__init__()
        self.clock, self.n = clock, n

    def __call__(self, request):
        if not request.url.path.endswith("OHLC"):
            return super().__call__(request)
        q = request.url.params
        self.calls.append(f"{q['pair']} {q['interval']}")
        if self.fail:
            return self.fail
        step = int(q["interval"]) // 1440
        starts = [self.clock.now.date() - timedelta(days=step * i) for i in reversed(range(self.n if step == 1 else 3))]
        rows = [[ts(d), "1", "9", "1", str(100 + i if step == 1 else 50 + i), "5", "1", 1] for i, d in enumerate(starts)]
        return httpx.Response(200, json={"error": [], "result": {q["pair"]: rows, "last": 0}})


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def net(clock):
    return Candles(clock)


@pytest.fixture
def days(net, clock, monkeypatch):
    monkeypatch.setattr(prices.KrakenDays, "PAUSE_S", 0)
    return prices.KrakenDays(httpx.MockTransport(net), clock)


def stored(uid, symbol):
    a = asset(uid, symbol)
    with user_session(uid, prices.SessionLocal) as s:
        return {r.date: (r.price_eur, r.source) for r in s.query(PriceDay).filter_by(asset_id=a.id)}


def test_a_day_ends_up_with_its_last_price(people, net, clock):
    a, b = people
    hold(a, "BTC", "CRYPTO")
    kraken = prices.Kraken(httpx.MockTransport(net), clock)
    kraken.tick()
    clock.now += timedelta(hours=1)
    net.ticker["XXBTZEUR"] = 90000.0
    kraken.tick()
    assert stored(a, "BTC") == {TODAY: (90000, "KRAKEN")}
    clock.now += timedelta(days=1)
    kraken.tick()
    assert set(stored(a, "BTC")) == {TODAY, TODAY + timedelta(days=1)}


def test_xetra_trades_are_noted_for_the_day_they_happened(people, net, clock, monkeypatch):
    monkeypatch.setattr(prices.Xetra, "PAUSE_S", 0)
    hold(people[0], ETF)
    net.files = {"14_40": [trade(ETF, 150, "14:40:01")]}
    clock.now += timedelta(hours=20)  # read the next day
    prices.Xetra(httpx.MockTransport(net), clock).tick()
    assert stored(people[0], ETF) == {TODAY: (150, "XETRA")}


def test_kraken_closes_fill_the_past(people, days, net):
    a, b = people
    hold(a, "BTC", "CRYPTO"), hold(b, "BTC", "CRYPTO"), hold(a, "BEST", "CRYPTO")
    before = asset(a, "BTC")
    days.tick()
    expected = {TODAY - timedelta(days=3): (100, "KRAKEN_DAY"), TODAY - timedelta(days=2): (101, "KRAKEN_DAY"), YESTERDAY: (102, "KRAKEN_DAY"),
                TODAY - timedelta(days=8): (50, "KRAKEN_DAY")}  # the week before the days; the later one overlaps with them
    assert stored(a, "BTC") == stored(b, "BTC") == expected
    assert stored(a, "BEST") == {}
    assert asset(a, "BTC").price_eur == before.price_eur  # current prices are not its business


def test_kraken_closes_are_fetched_once_a_day(people, days, net, clock):
    hold(people[0], "BTC", "CRYPTO"), hold(people[0], "BEST", "CRYPTO")
    days.tick()
    assert net.calls == ["AssetPairs", "XXBTZEUR 1440", "XXBTZEUR 10080"]
    net.calls.clear()
    for _ in range(8 * 6):  # until 23:00
        clock.now += timedelta(minutes=10)
        days.tick()
    assert net.calls == []
    clock.now += timedelta(hours=2)
    days.tick()
    assert net.calls == ["XXBTZEUR 1440"]  # the pairs are a day old only later; weeks only the first time


def test_a_close_replaces_the_live_price_of_its_day_but_no_import(people, days, clock):
    a, _ = people
    hold(a, "BTC", "CRYPTO")
    with user_session(a, prices.SessionLocal) as s:
        row = s.merge(asset(a, "BTC"))
        price_history.fill(s, row, {YESTERDAY: 70.0}, "KRAKEN")
        price_history.fill(s, row, {TODAY - timedelta(days=2): 71.0}, "IMPORT")
        s.commit()
    days.tick()
    got = stored(a, "BTC")
    assert got[YESTERDAY] == (102, "KRAKEN_DAY") and got[TODAY - timedelta(days=2)] == (71, "IMPORT")


def test_failed_fetch_is_repeated_later(people, days, net, clock):
    hold(people[0], "BTC", "CRYPTO")
    net.fail = httpx.Response(200, json={"error": ["EAPI:Rate limit exceeded"]})
    days.tick()
    assert days.failures == 1 and stored(people[0], "BTC") == {}
    net.fail = None
    clock.now += timedelta(minutes=20)
    days.tick()
    assert YESTERDAY in stored(people[0], "BTC")


def test_two_writers_of_the_same_day(people):
    """A feed and an import at the same time: neither fails, and the better price stays."""
    a, _ = people
    hold(a, "BTC", "CRYPTO")
    with user_session(a, prices.SessionLocal) as one, user_session(a, prices.SessionLocal) as two:
        x, y = (s.query(Asset).filter_by(symbol="BTC").one() for s in (one, two))
        assert not one.query(PriceDay).count() and not two.query(PriceDay).count()  # both see that the day is empty
        one.commit(), two.commit()
        price_history.fill(one, x, {YESTERDAY: 80.0}, "IMPORT")
        one.commit()
        y.price_eur, y.price_date, y.price_source = 70.0, YESTERDAY, "KRAKEN"
        price_history.note(two, y)
        two.commit()
    assert stored(a, "BTC") == {YESTERDAY: (80, "IMPORT")}


# ---- Files ----
def ls(points, isin=ETF):
    return json.dumps({"info": {"isin": isin}, "series": {"history": {"data": points}}})


def one(text, today=TODAY):
    (symbol, found), = parse_price_file(text, today).prices.items()
    return symbol, found


def test_lang_schwarz_file():
    text = ls([[1298851200000, 28.91], [1298937600000, None], [ts(YESTERDAY) * 1000 + 79199000, 151.0475], [ts(TODAY) * 1000, 152]])
    assert one(text) == (ETF, {date(2011, 2, 28): 28.91, YESTERDAY: 151.0475})  # today isn't over


@pytest.mark.parametrize("text,price", [
    ("Datum;Schlusskurs\n22.12.2026;1.234,50\n21.12.2026;999,5", 1234.5),
    ("Date,Close\n2026-12-22,\"1,234.50\"\n2026-12-21,999.5", 1234.5),
    ("Datum;Eröffnung;Schluss\n22.12.2026;39;40,015", 40.015),
    ("Date,Open,Close\n2026-12-22,39,40.015", 40.015),
    ("Date;Price EUR\n2026-12-22;€ 1.234.567,5", 1234567.5),
    ("Date,Price,Currency\n2026-12-22,5,EUR", 5),
    (f"{ts(YESTERDAY)},1,9,1,42.5,100,7", 42.5)])
def test_csv_files(text, price):
    symbol, found = one(text)
    assert symbol is None and found[date(2026, 12, 22)] == price


def test_csv_with_several_assets():
    got = parse_price_file(f"Date,ISIN,Close\n2026-12-22,{ETF},5\n2026-12-22,de000a0f5uh1,6", TODAY).prices
    assert got == {ETF: {YESTERDAY: 5}, "DE000A0F5UH1": {YESTERDAY: 6}}


@pytest.mark.parametrize("text,why", [
    ("", "empty"), ("{}", "Lang & Schwarz"), ('{"series": {"intraday": {"data": []}}}', "no daily history"), ("[1]", "Lang & Schwarz"),
    ("A,B\n1,2", "date column"), ("Date,Close\n2026-12-22,x", "Not a price"), ("Date,Close\nsoon,5", "date"),
    ("Date,Close,Currency\n2026-12-22,5,USD", "USD"), ("Date,Close\n2026-12-23,5", "no prices of past days"),
    (f"{ts(YESTERDAY) - 604800},1,9,1,42,1,1\n{ts(YESTERDAY)},1,9,1,42,1,1", "1440")])
def test_files_that_are_refused(text, why):
    with pytest.raises(ImportError_, match=why):
        parse_price_file(text, TODAY)


# ---- API ----
CSV = "Date,Asset,Platform,Type,Quantity,Fee,Fee Currency,Price,Price Currency,FX Rate,Value EUR,Comment\n"


@pytest.fixture
def etf(client):
    """The signed-in user holds 10 units of an asset with a name of its own, at 40 each."""
    symbol = f"XX{abs(hash(utcnow())) % 10**9:09d}0"
    bought = utcnow().date() - timedelta(days=400)
    client.post("/api/import", files={"file": ("t.csv", CSV + f"{bought},{symbol},Manual,BUY,10,0,EUR,40,EUR,1,-400,\n")})
    return symbol


def upload(client, text, **params):
    return client.post("/api/prices/import", params=params, files={"file": ("p", text)})


def test_import_and_read_back(client, etf):
    d = [utcnow().date() - timedelta(days=n) for n in (500, 400, 100, 1)]
    r = upload(client, ls([[ts(x) * 1000, p] for x, p in zip(d, (38, 39, 41, 44))], etf))
    got, = r.json()["assets"]
    assert (got["symbol"], got["added"], got["days"], got["first"]) == (etf, 3, 4, d[0].isoformat())  # the day of the trade is there
    assert upload(client, ls([[ts(d[3]) * 1000, 45]], etf)).json()["assets"][0]["added"] == 0  # days that are there stay

    detail = client.get(f"/api/prices/{etf}").json()
    assert detail["points"] == [[d[0].isoformat(), 38], [d[1].isoformat(), 40], [d[2].isoformat(), 41], [d[3].isoformat(), 44]]
    assert detail["average_cost_eur"] == 40 and detail["imported"] == 3
    assert detail["trades"] == [{"date": d[1].isoformat(), "type": "BUY", "quantity": 10, "amount_eur": 400, "price_eur": 40}]

    def row(**q):
        return next(x for x in client.get("/api/prices/compare", params=q).json() if x["symbol"] == etf)
    assert row()["changes"]["1y"] == pytest.approx(0.1)  # from the last price before the period
    assert row()["changes"]["3y"] is None  # not that far back
    assert row()["points"] == detail["points"]

    assert client.delete(f"/api/prices/{etf}/imported").json() == {"removed": 3}
    assert len(client.get(f"/api/prices/{etf}").json()["points"]) == 1


def test_compare(client, etf):
    today = utcnow().date()
    weekly = {today - timedelta(days=n): 20.0 for n in range(300, 100, -7)}
    daily = {today - timedelta(days=n): 25.0 for n in range(90, 0, -1)}
    upload(client, "Date,Close\n" + "\n".join(f"{d},{p}" for d, p in (weekly | daily).items()), symbol=etf)

    def row(**q):
        return next(x for x in client.get("/api/prices/compare", params=q).json() if x["symbol"] == etf)
    got = row(days=200)
    assert got["complete"] and got["points"][0] == [(today - timedelta(days=200)).isoformat(), 20]
    assert got["changes"] == {"1m": 0, "6m": pytest.approx(0.25), "1y": pytest.approx(-0.375), "3y": None, "5y": None}  # bought at 40, 400 days ago
    assert got["first"] == (today - timedelta(days=400)).isoformat()
    assert got["daily_from"] == (today - timedelta(days=90)).isoformat()
    assert not row(days=1000)["complete"] and len(row(days=1000)["points"]) == len(weekly) + len(daily) + 1


def test_comparing_needs_a_sign_in(google):
    from fastapi.testclient import TestClient

    from app.main import app
    with TestClient(app) as c:
        assert c.get("/prices", follow_redirects=False).headers["location"] == "/login"
        assert c.get("/api/prices/compare").status_code == 401


def test_import_needs_to_know_the_asset(client, etf):
    csv = f"Date,Close\n{utcnow().date() - timedelta(days=1)},40"
    assert "which asset" in upload(client, csv).json()["detail"]
    assert upload(client, csv, symbol=etf).status_code == 200
    assert "no asset" in upload(client, ls([[ts(YESTERDAY) * 1000, 1]], "US0000000001")).json()["detail"]
    assert "not for" in upload(client, ls([[ts(YESTERDAY) * 1000, 1]], "US0000000001"), symbol=etf).json()["detail"]
    assert client.get("/api/prices/NOPE").status_code == 404


def test_import_for_the_wrong_asset_is_questioned(client, etf):
    d = utcnow().date() - timedelta(days=5)
    upload(client, f"Date,Close\n{d},40", symbol=etf)
    wrong = f"Date,Close\n{d},4.4\n{d - timedelta(days=1)},4.5"
    r = upload(client, wrong, symbol=etf)
    assert r.status_code == 409 and "right asset" in r.json()["detail"]
    assert upload(client, wrong, symbol=etf, force=True).json()["assets"][0]["added"] == 1


def test_users_see_only_their_own_history(client, google, etf):
    from conftest import sign_in
    sign_in(client, google, "bob@example.com")
    assert client.get(f"/api/prices/{etf}").status_code == 404
    assert etf not in [x["symbol"] for x in client.get("/api/prices/compare").json()]
