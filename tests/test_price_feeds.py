"""Choosing a price feed per asset, Lang & Schwarz as a feed, and the backup."""
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select
from test_prices import ETF, NOW, Clock, asset, hold, people  # noqa: F401

from app import ingest, price_choice, price_offers, prices
from app.db import user_session
from app.importers.base import ParsedTx
from app.models import PriceDay

INSTRUMENT = "270705"
HOUR = timedelta(hours=1)


def ms(at):
    return int(at.replace(tzinfo=timezone.utc).timestamp() * 1000)


class Site:
    """Stands in for www.ls-tc.de. charts: instrument -> (ISIN, price, days: {date: price})."""

    def __init__(self, clock):
        self.clock, self.calls, self.fail = clock, [], None
        self.charts = {INSTRUMENT: (ETF, 151.0, {date(2026, 12, 21): 149.0, date(2026, 12, 22): 150.0, date(2026, 12, 23): 151.0})}
        self.at = None  # of the latest price, in UTC; default: now

    def __call__(self, request):
        q = request.url.params
        self.calls.append(q.get("q") or f"{q['instrumentId']} {q.get('series', 'all')}")
        if self.fail:
            return self.fail
        if "q" in q:
            return httpx.Response(200, json=[
                {"id": int(i), "instrumentId": int(i), "displayname": "ISHSV-S+P500  EUR", "isin": isin, "wkn": 593396, "categoryName": "ETF"}
                for i, (isin, _, _) in self.charts.items() if q["q"] in isin])
        isin, price, days = self.charts.get(q["instrumentId"], (None, None, {}))
        vienna = (self.at or self.clock.now) + HOUR  # winter
        return httpx.Response(200, json={"info": {"isin": isin}, "series": {
            "intraday": {"data": [[ms(vienna - HOUR), 1.0], [ms(vienna), price]] if price else [[0, None]]},
            "history": {"name": "ISHSV-S+P500  EUR", "data": [[ms(datetime(d.year, d.month, d.day)), p] for d, p in days.items()] or [[0, None]]}}})


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def site(clock):
    return Site(clock)


@pytest.fixture
def ls(site, clock, monkeypatch):
    monkeypatch.setattr(prices.LangSchwarz, "PAUSE_S", 0)
    return prices.LangSchwarz(httpx.MockTransport(site), clock)


def change(uid, symbol, **fields):
    with user_session(uid, prices.SessionLocal) as s:
        a = s.query(prices.Asset).filter_by(symbol=symbol).one()
        for k, v in fields.items():
            setattr(a, k, v)
        s.commit()


def stored(uid):
    with user_session(uid, prices.SessionLocal) as s:
        return {r.date: (r.price_eur, r.source) for r in s.scalars(select(PriceDay))}


def test_only_mapped_assets_are_asked_for(people, ls, site):
    a, b = people
    hold(a, ETF), hold(b, ETF)
    assert ls.tick() == 0 and site.calls == []
    change(a, ETF, price_feed="LS", price_ticker=INSTRUMENT)
    ls.next_try = datetime.min
    assert ls.tick() == 1 and site.calls == [f"{INSTRUMENT} intraday"]
    mapped = asset(a, ETF)
    assert (mapped.price_eur, mapped.price_at, mapped.price_source) == (151, NOW, "LS")  # Vienna's time turned into UTC
    assert asset(b, ETF).price_source == "TRADE"


def test_summer_time(people, ls):
    body = {"series": {"intraday": {"data": [[ms(datetime(2026, 7, 1, 12)), 5]]}}}
    assert ls._quote(body).at == datetime(2026, 7, 1, 10)


def test_rests_while_closed(people, ls, site, clock):
    hold(people[0], ETF)
    change(people[0], ETF, price_feed="LS", price_ticker=INSTRUMENT)
    clock.now = datetime(2026, 12, 26, 1, 0)  # a Saturday
    site.at = NOW
    for _ in range(24):
        ls.tick()
        clock.now += timedelta(minutes=5)
    assert len(site.calls) == 2


@pytest.mark.parametrize("failure", [httpx.Response(500), httpx.Response(200, text="<html>"), httpx.Response(200, json={"info": {}, "series": {}}),
                                     httpx.Response(200, json={"info": {}, "series": {"intraday": {"data": [["x", 1]]}}})])
def test_a_failure_keeps_the_price(people, ls, site, failure):
    hold(people[0], ETF)
    change(people[0], ETF, price_feed="LS", price_ticker=INSTRUMENT)
    site.fail = failure
    assert ls.tick() == 0 and ls.failures == 1
    assert asset(people[0], ETF).price_eur == 10


def test_daily_prices_once_a_day(people, site, clock, monkeypatch):
    monkeypatch.setattr(prices.LangSchwarz, "PAUSE_S", 0)
    feed = prices.LangSchwarzDays(httpx.MockTransport(site), clock)
    a, b = people
    hold(a, ETF), hold(b, ETF)
    change(a, ETF, price_feed="LS", price_ticker=INSTRUMENT), change(b, ETF, price_feed="XETRA", backup_feed="LS", price_ticker=INSTRUMENT)
    for _ in range(3):
        feed.tick()
        clock.now += timedelta(minutes=10)
    assert site.calls == [f"{INSTRUMENT} history"]
    assert stored(a) == {date(2026, 12, 21): (149, "LS_DAY"), date(2026, 12, 22): (150, "LS_DAY")}  # today isn't over
    assert stored(b) == {}


def at(hours):
    return NOW + hours * HOUR


def test_who_may_set_a_price():
    a = prices.Asset(symbol=ETF, price_feed="", backup_feed="", price_at=NOW, price_source="XETRA")
    assert price_choice.may_set(a, "XETRA", at(1)) and not price_choice.may_set(a, "XETRA", at(0))
    a.price_feed, a.backup_feed = "XETRA", "LS"
    assert price_choice.may_set(a, "XETRA", at(1))
    assert not price_choice.may_set(a, "LS", at(23)) and price_choice.may_set(a, "LS", at(25))
    assert not price_choice.may_set(a, "KRAKEN", at(99))
    a.price_source = "LS"  # the backup set it: the first choice gets its turn back even if it is a little behind
    assert price_choice.may_set(a, "XETRA", at(-1)) and not price_choice.may_set(a, "XETRA", at(-25))
    a.price_feed, a.backup_feed, a.price_source = "MANUAL", "", "MANUAL"
    assert not any(price_choice.may_set(a, s, at(99)) for s in ("XETRA", "LS", "KRAKEN", "BITPANDA"))


def test_a_trade_does_not_replace_a_price_set_by_hand(people):
    hold(people[0], ETF)
    change(people[0], ETF, price_feed="MANUAL", price_source="MANUAL", price_eur=7.0)
    with user_session(people[0], prices.SessionLocal) as s:
        ingest.store(s, [ParsedTx("B", date(2027, 1, 1), "BUY", "x", symbol=ETF, asset_class="STOCKS", quantity=1, amount_eur=-99.0)])
    assert asset(people[0], ETF).price_eur == 7


# ---- The dialog's requests ----
@pytest.fixture
def web(client, ls, site, monkeypatch):
    monkeypatch.setenv("LIVE_PRICES", "true")
    monkeypatch.setattr(price_offers, "lang_schwarz", ls)
    csv = ("Date,Asset,Platform,Type,Quantity,Fee,Fee Currency,Price,Price Currency,FX Rate,Value EUR,Comment\n"
           f"2026-12-01,{ETF},Manual,BUY,1,0,EUR,140,EUR,1,-140,\n")
    client.post("/api/import", files={"file": ("t.csv", csv)})
    client.put(f"/api/assets/{ETF}/price", json={"price_eur": 140})
    return client


def test_offers(web):
    r = web.get(f"/api/assets/{ETF}/feeds").json()
    assert [o["feed"] for o in r["offers"]] == ["LS", "XETRA", "MANUAL"]
    assert [m["feed"] for m in r["missing"]] == ["KRAKEN", "BITPANDA"]
    found = r["offers"][0]
    assert (found["instrument"]["id"], found["price_eur"], found["days"], found["since"]) == (INSTRUMENT, 151, 2, "2026-12-21")
    assert r["offers"][1]["price_eur"] is None


def test_choose_lang_schwarz_then_by_hand(web, site):
    r = web.put(f"/api/assets/{ETF}/feed", json={"feed": "LS", "backup": "XETRA", "instrument": INSTRUMENT})
    assert r.status_code == 200, r.text
    row = next(h for h in web.get("/api/holdings").json() if h["symbol"] == ETF)
    assert (row["price_eur"], row["price_source"]) == (151, "LS")
    assert ["2026-12-21", 149.0] in web.get(f"/api/prices/{ETF}").json()["points"]
    r = web.get(f"/api/assets/{ETF}/feeds").json()
    assert (r["feed"], r["backup"]) == ("LS", "XETRA")

    site.charts["5"] = ("DE0000000005", 9000.0, {date(2026, 12, 21): 8900.0, date(2026, 12, 22): 9000.0, date(2026, 12, 20): 9000.0})
    web.put(f"/api/assets/{ETF}/feed", json={"feed": "LS", "instrument": "5", "force": True})
    points = dict(web.get(f"/api/prices/{ETF}").json()["points"])
    assert points["2026-12-21"] == 8900  # none of the instrument before are left
    r = web.put(f"/api/assets/{ETF}/feed", json={"feed": "LS", "instrument": INSTRUMENT})
    assert r.status_code == 200, r.text  # back from a wrong one without being asked


def test_wrong_instrument_is_questioned(web, site):
    web.put(f"/api/assets/{ETF}/feed", json={"feed": "MANUAL", "price_eur": 140})
    csv = "Date,Close\n2026-12-21,149\n"
    web.post(f"/api/prices/import?symbol={ETF}", files={"file": ("p.csv", csv)})
    site.charts["5"] = ("DE0000000005", 9000.0, {date(2026, 12, 21): 8900.0})
    site.charts["6"] = ("DE0000000006", 9000.0, {})
    r = web.put(f"/api/assets/{ETF}/feed", json={"feed": "LS", "instrument": "5"})
    assert r.status_code == 409 and "Lang & Schwarz has a price of €8,900.00" in r.json()["detail"]
    r = web.put(f"/api/assets/{ETF}/feed", json={"feed": "LS", "instrument": "6"})  # no days to compare
    assert r.status_code == 409 and "was last at €140" in r.json()["detail"]
    assert web.get(f"/api/assets/{ETF}/feeds").json()["feed"] == "MANUAL"  # nothing changed
    web.delete(f"/api/prices/{ETF}/imported")


@pytest.mark.parametrize("body, status", [
    ({"feed": "KRAKEN"}, 422), ({"feed": "BITPANDA"}, 422), ({"feed": "LS"}, 422), ({"feed": "LS", "instrument": "404"}, 422),
    ({"feed": "LS", "instrument": "../x"}, 422), ({"feed": "XETRA", "backup": "XETRA"}, 422), ({"feed": "MANUAL"}, 422),
    ({"feed": "MANUAL", "price_eur": -1}, 422), ({"feed": "NOPE"}, 422), ({"feed": "XETRA"}, 200)])
def test_what_can_be_chosen(web, body, status):
    assert web.put(f"/api/assets/{ETF}/feed", json=body).status_code == status


def test_when_the_site_is_down(web, site):
    site.fail = httpx.Response(503)
    r = web.get(f"/api/assets/{ETF}/feeds").json()
    assert "error 503" in r["offers"][0]["problem"]
    assert web.put(f"/api/assets/{ETF}/feed", json={"feed": "LS", "instrument": INSTRUMENT}).status_code == 502
    assert web.get("/api/feeds/ls/search?q=abc").status_code == 502


def test_search(web):
    assert web.get(f"/api/feeds/ls/search?q={ETF}").json() == [
        {"id": INSTRUMENT, "name": "ISHSV-S+P500 EUR", "isin": ETF, "wkn": "593396", "kind": "ETF"}]
    assert web.get("/api/feeds/ls/404").status_code == 404


def test_turned_off(web, site, monkeypatch):
    monkeypatch.setenv("LIVE_PRICES", "false")
    site.calls.clear()
    assert [o["feed"] for o in web.get(f"/api/assets/{ETF}/feeds").json()["offers"]] == ["MANUAL"]
    assert web.get("/api/feeds/ls/search?q=abc").status_code == 409
    assert site.calls == []
