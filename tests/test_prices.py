"""Price feeds: Kraken for coins, Deutsche Börse's Xetra files for ISINs, and what happens when they fail."""
import gzip
import json
from datetime import date, datetime, timedelta

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import ingest, prices
from app.db import Base, user_session
from app.importers.base import ParsedTx
from app.main import live_prices_on
from app.models import Asset, User

ETF, THIN = "IE00B3ZW0K18", "DE000A0F5UH1"
NOW = datetime(2026, 12, 23, 15, 0)  # a Wednesday, 16:00 in Frankfurt


class Clock:
    def __init__(self, now=NOW):
        self.now = now

    def __call__(self):
        return self.now


class Net:
    """Stands in for Kraken and Deutsche Börse. files: 'HH_MM' of 23 December -> trades."""

    def __init__(self):
        self.calls, self.fail, self.files, self.ticker = [], None, {}, {"XXBTZEUR": 80000.0, "XDGEUR": 0.3, "LUNAEUR": 0.0001}
        self.pairs = {"XXBTZEUR": "XBT/EUR", "XXBTZUSD": "XBT/USD", "XDGEUR": "XDG/EUR", "LUNAEUR": "LUNA/EUR", "HOUSEEUR": "HOUSE/EUR"}

    def __call__(self, request):
        path = request.url.path
        self.calls.append(path.rsplit("/", 1)[-1])
        if self.fail:
            if isinstance(self.fail, Exception):
                raise self.fail
            return self.fail
        if path.endswith("AssetPairs"):
            return httpx.Response(200, json={"error": [], "result": {k: {"wsname": v} for k, v in self.pairs.items()}})
        if path.endswith("Ticker"):
            asked = request.url.params["pair"].split(",")
            return httpx.Response(200, json={"error": [], "result": {
                p: {"a": [str(self.ticker[p] * 1.001)], "b": [str(self.ticker[p] * 0.999)], "c": [str(self.ticker[p])]} for p in asked}})
        if path.endswith("/DETR-posttrade"):
            return httpx.Response(200, json={"CurrentFiles": [name(m) for m in sorted(self.files, reverse=True)]})
        minute = path[-13:-8]
        return httpx.Response(200, content=gzip.compress("\n".join(json.dumps(t) for t in self.files[minute]).encode()))

    def downloads(self):
        out = [c[-13:-8] for c in self.calls if c.endswith(".gz")]
        self.calls.clear()
        return out


def name(minute):
    return f"DETR-posttrade-2026-12-23T{minute}.json.gz"


def trade(isin, price, at, **more):
    return {"instrumentIdentificationCode": isin, "price": price, "priceCurrency": "EUR", "priceNotation": "MONE",
            "tradingDateAndTime": f"2026-12-23T{at}.123456789Z", **more}


@pytest.fixture
def people(monkeypatch, tmp_path):
    """Two users in a database of their own; returns their ids."""
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(prices, "SessionLocal", sessionmaker(bind=engine, expire_on_commit=False))
    with prices.SessionLocal() as s:
        users = [User(name="A"), User(name="B")]
        s.add_all(users)
        s.commit()
        return [u.id for u in users]


def hold(uid, symbol, asset_class="STOCKS", day=date(2026, 12, 1), amount=-100.0, qty=10):
    with user_session(uid, prices.SessionLocal) as s:
        ingest.store(s, [ParsedTx(f"B{uid}", day, "BUY", f"{symbol}{day}{amount}", symbol=symbol, asset_class=asset_class, quantity=qty, amount_eur=amount)])


def asset(uid, symbol):
    with user_session(uid, prices.SessionLocal) as s:
        return s.query(Asset).filter_by(symbol=symbol).one()


@pytest.fixture
def net():
    return Net()


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def kraken(net, clock):
    return prices.Kraken(httpx.MockTransport(net), clock)


@pytest.fixture
def xetra(net, clock, monkeypatch):
    monkeypatch.setattr(prices.Xetra, "PAUSE_S", 0)
    return prices.Xetra(httpx.MockTransport(net), clock)


def test_kraken_prices_coins_for_everyone(people, kraken, net):
    a, b = people
    hold(a, "BTC", "CRYPTO"), hold(b, "BTC", "CRYPTO"), hold(b, "DOGE", "CRYPTO"), hold(b, "BEST", "CRYPTO")
    assert kraken.tick() == 3
    for uid in people:
        btc = asset(uid, "BTC")
        assert (btc.price_eur, btc.price_at, btc.price_date, btc.price_source) == (80000, NOW, NOW.date(), "KRAKEN")
    assert asset(b, "DOGE").price_eur == 0.3
    best = asset(b, "BEST")  # not at Kraken: keeps the price of the last trade
    assert (best.price_eur, best.price_date, best.price_at, best.price_source) == (10, date(2026, 12, 1), None, "TRADE")


def test_kraken_does_not_mix_up_names(people, kraken):
    a, _ = people
    hold(a, "LUNA", "CRYPTO"), hold(a, "LUNC", "CRYPTO"), hold(a, "HOUSE", "FIXED ASSET")
    assert kraken.tick() == 1
    assert asset(a, "LUNC").price_eur == 0.0001  # Kraken's LUNA is the old one
    assert asset(a, "LUNA").price_eur == asset(a, "HOUSE").price_eur == 10


def test_kraken_uses_the_order_book_when_the_last_trade_is_off(people, net, clock):
    hold(people[0], "BTC", "CRYPTO")

    def answer(request):
        if request.url.path.endswith("Ticker"):
            return httpx.Response(200, json={"error": [], "result": {"XXBTZEUR": {"a": ["101"], "b": ["100"], "c": ["150"]}}})
        return net(request)

    prices.Kraken(httpx.MockTransport(answer), clock).tick()
    assert asset(people[0], "BTC").price_eur == 101


def test_runs_once_per_interval_and_only_for_what_is_held(people, kraken, net, clock):
    assert kraken.tick() == 0 and net.calls == []  # nobody holds a coin
    hold(people[0], "BTC", "CRYPTO")
    clock.now += timedelta(minutes=1)
    kraken.tick(), kraken.tick()
    assert net.calls == ["AssetPairs", "Ticker"]
    clock.now += timedelta(minutes=1)
    kraken.tick()
    assert net.calls == ["AssetPairs", "Ticker", "Ticker"]


@pytest.mark.parametrize("failure", [
    httpx.Response(429), httpx.Response(503, text="down"), httpx.Response(200, text="<html>"), httpx.ConnectError("no route"),
    httpx.Response(200, json={"error": ["EGeneral:Temporary lockout"]}), httpx.Response(200, json={"error": [], "result": {"X": 1}})])
def test_a_failing_source_keeps_the_price_and_is_left_alone(people, kraken, net, clock, failure):
    hold(people[0], "BTC", "CRYPTO")
    kraken.tick()
    good, net.fail = clock.now, failure
    kraken.pairs_until = datetime.min
    clock.now += timedelta(minutes=1)
    net.calls.clear()
    for _ in range(24 * 60):  # a day of trying every minute
        kraken.tick()
        clock.now += timedelta(minutes=1)
    assert 24 <= len(net.calls) <= 30
    btc = asset(people[0], "BTC")
    assert (btc.price_eur, btc.price_at) == (80000, good)
    net.fail = None
    clock.now += timedelta(hours=1)
    assert kraken.tick() == 1 and kraken.failures == 0


def test_retry_after_is_respected(people, kraken, net, clock):
    hold(people[0], "BTC", "CRYPTO")
    net.fail = httpx.Response(429, headers={"Retry-After": "7200"})
    kraken.tick()
    assert kraken.next_try == NOW + timedelta(hours=2)


def test_xetra_takes_the_last_trade(people, xetra, net):
    a, _ = people
    hold(a, ETF), hold(a, THIN)
    net.files = {
        "14_40": [trade(ETF, 150, "14:40:01"), trade(THIN, 40.2, "14:40:30")],
        "14_41": [],
        "14_42": [trade(ETF, 152, "14:42:50"), trade(ETF, 151, "14:42:10"), trade("DE0000000001", 1, "14:42:11")],
    }
    assert xetra.tick() == 2
    etf, thin = asset(a, ETF), asset(a, THIN)
    assert (etf.price_eur, etf.price_at, etf.price_source) == (152, datetime(2026, 12, 23, 14, 42, 50), "XETRA")
    assert (thin.price_eur, thin.price_at) == (40.2, datetime(2026, 12, 23, 14, 40, 30))


def test_xetra_ignores_what_is_no_market_price_in_euro(people, xetra, net):
    a, _ = people
    hold(a, ETF)
    net.files = {"14_40": [trade(ETF, 99, "14:40:01", flags="ALGO,RFPT"), trade(ETF, 1, "14:40:02", priceCurrency="USD"),
                           trade(ETF, 2, "14:40:03", flags="ALGO,CANC"), trade(ETF, 3, "14:40:04", priceNotation="PERC"),
                           trade(ETF, None, "14:40:05"), {"note": ETF}]}
    xetra.tick()
    assert asset(a, ETF).price_eur == 99


def test_xetra_reads_each_file_once(people, xetra, net, clock):
    a, b = people
    hold(a, ETF), hold(a, THIN)
    net.files = {"14_40": [trade(THIN, 40, "14:40:01")], "14_41": [trade(ETF, 150, "14:41:01")], "14_42": []}
    xetra.tick()
    assert net.downloads() == ["14_42", "14_41", "14_40"]
    clock.now += timedelta(minutes=5)
    net.files["14_47"] = []
    xetra.tick()
    assert net.downloads() == ["14_47"]
    hold(b, ETF)  # someone else buys it: their price is older, so look again
    clock.now += timedelta(minutes=5)
    xetra.tick()
    assert net.downloads() == ["14_47", "14_42", "14_41", "14_40"]
    assert asset(b, ETF).price_eur == 150


def test_xetra_works_through_a_backlog_in_portions(people, xetra, net, clock, monkeypatch):
    monkeypatch.setattr(prices.Xetra, "MAX_FILES", 2)
    clock.now = datetime(2026, 12, 25, 23, 0)  # closed: still catches up once, then rests
    hold(people[0], ETF)
    net.files = {f"14_4{i}": [] for i in range(5)} | {"14_39": [trade(ETF, 150, "14:39:01")], "02_00": []}
    seen = []
    for _ in range(5):
        xetra.tick()
        seen.append(net.downloads())
        clock.now += timedelta(minutes=5)
    assert seen == [["14_44", "14_43"], ["14_42", "14_41"], ["14_40", "14_39"], [], []]
    assert asset(people[0], ETF).price_eur == 150
    clock.now += timedelta(minutes=5)
    xetra.tick()
    assert net.calls == []


def test_xetra_blocked_half_way(people, net, clock, xetra):
    a, _ = people
    hold(a, ETF), hold(a, THIN)
    net.files = {"14_42": [trade(ETF, 150, "14:42:01")], "14_41": [trade(THIN, 40, "14:41:01")]}
    blocked = True

    def answer(request):
        if blocked and "14_41" in request.url.path:
            net.calls.append("blocked")
            return httpx.Response(429)
        return net(request)

    feed = prices.Xetra(httpx.MockTransport(answer), clock)
    feed.tick()
    assert asset(a, ETF).price_eur == 150 and asset(a, THIN).price_eur == 10  # what came before the block is kept
    assert feed.next_try == NOW + timedelta(minutes=10)
    blocked = False
    clock.now += timedelta(minutes=10)
    net.calls.clear()
    assert feed.tick() == 1 and net.downloads() == ["14_41"]
    assert asset(a, THIN).price_eur == 40


def test_newer_prices_win(people, kraken, clock):
    a, _ = people
    hold(a, "BTC", "CRYPTO")
    kraken.tick()
    hold(a, "BTC", "CRYPTO", day=NOW.date(), amount=-500)  # bought today, but the feed knows the time
    assert asset(a, "BTC").price_eur == 80000
    hold(a, "BTC", "CRYPTO", day=NOW.date() + timedelta(days=1), amount=-700)
    btc = asset(a, "BTC")
    assert (btc.price_eur, btc.price_at, btc.price_source) == (70, None, "TRADE")


def test_a_trade_of_a_few_cents_sets_no_price(people):
    a, _ = people
    hold(a, "DOT", "CRYPTO")
    hold(a, "DOT", "CRYPTO", day=date(2026, 12, 2), amount=-0.01, qty=0.0019)
    assert asset(a, "DOT").price_eur == 10


def test_holdings_tell_when_a_price_is_from(client):
    csv = "Date,Asset,Platform,Type,Quantity,Fee,Fee Currency,Price,Price Currency,FX Rate,Value EUR,Comment\n2026-12-01,BTC,Manual,BUY,1,0,EUR,100,EUR,1,-100,\n"
    client.post("/api/import", files={"file": ("t.csv", csv)})
    row = next(h for h in client.get("/api/holdings").json() if h["symbol"] == "BTC")
    assert (row["price_date"], row["price_at"], row["price_source"]) == ("2026-12-01", None, "TRADE")
    client.put("/api/assets/BTC/price", json={"price_eur": 5})
    row = next(h for h in client.get("/api/holdings").json() if h["symbol"] == "BTC")
    assert row["price_at"].endswith("Z") and row["price_source"] == "MANUAL"


def test_live_prices_can_be_turned_off(monkeypatch):
    for value, on in (("false", False), ("Off", False), ("true", True), ("", True)):
        monkeypatch.setenv("LIVE_PRICES", value)
        assert live_prices_on() is on
