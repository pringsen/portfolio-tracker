"""Candles for the Charts page: collecting them from Kraken and Lang & Schwarz, longer bars, and drawings."""
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select
from test_price_feeds import INSTRUMENT, Site, change, ms
from test_price_history import CSV, Candles, etf, ts, upload  # noqa: F401
from test_prices import ETF, NOW, Clock, asset, hold, name, people  # noqa: F401

from app import charts, price_history, prices
from app.charts import Bar
from app.db import user_session
from app.models import Asset, Candle, utcnow

TODAY = datetime(NOW.year, NOW.month, NOW.day)
DAY, HOUR, WEEK = timedelta(days=1), timedelta(hours=1), timedelta(days=7)


@pytest.fixture
def clock():
    return Clock()


class Hours(Candles):
    """Also has candles per hour: the last 5, or those after `since`."""

    def __call__(self, request):
        q = request.url.params
        if q.get("interval") != "60" or self.fail:
            return super().__call__(request)
        self.calls.append("60 since " + q["since"] if "since" in q else "60")
        now = self.clock.now.replace(minute=0, tzinfo=timezone.utc)
        rows = [[int((now - HOUR * n).timestamp()), "10", "12", "9", str(10 + self.clock.now.minute / 60), "0", "2", 1] for n in reversed(range(5))]
        return httpx.Response(200, json={"error": [], "result": {q["pair"]: [r for r in rows if r[0] > int(q.get("since", 0))], "last": 0}})


@pytest.fixture
def net(clock, monkeypatch):
    monkeypatch.setattr(prices.KrakenDays, "PAUSE_S", 0)
    return Hours(clock)


def of(uid, symbol, step):
    a = asset(uid, symbol)
    with user_session(uid, prices.SessionLocal) as s:
        return {c.start: (c.open, c.high, c.low, c.close, c.volume) for c in s.scalars(select(Candle).where(Candle.asset_id == a.id, Candle.step == step))}


def bars(uid, symbol, step):
    with user_session(uid, prices.SessionLocal) as s:
        return charts.bars(s, s.scalars(select(Asset).where(Asset.symbol == symbol)).one(), step)


# ---- Kraken ----
def test_days_and_weeks_are_kept_as_candles(people, net, clock):
    a, _ = people
    hold(a, "BTC", "CRYPTO")
    feed = prices.KrakenDays(httpx.MockTransport(net), clock)
    feed.tick()
    days = of(a, "BTC", "D")
    assert set(days) == {TODAY - DAY * n for n in (1, 2, 3)}  # not the one that is running
    assert days[TODAY - DAY] == (1, 102, 1, 102, 1)  # the high is at least the close
    assert set(of(a, "BTC", "W")) == {TODAY - WEEK, TODAY - WEEK * 2}


def test_weeks_are_fetched_for_a_history_from_before_there_were_candles(people, net, clock):
    a, _ = people
    hold(a, "BTC", "CRYPTO")
    with user_session(a, prices.SessionLocal) as s:
        price_history.fill(s, s.merge(asset(a, "BTC")), {(TODAY - DAY).date(): 70.0}, price_history.KRAKEN_DAY)
        s.commit()
    prices.KrakenDays(httpx.MockTransport(net), clock).tick()
    assert "XXBTZEUR 10080" in net.calls and of(a, "BTC", "W")


def test_hours(people, net, clock):
    a, b = people
    hold(a, "BTC", "CRYPTO"), hold(a, "BEST", "CRYPTO")
    feed = prices.KrakenHours(httpx.MockTransport(net), clock)
    assert feed.tick() == 0 and len(of(a, "BTC", "H")) == 5
    clock.now += timedelta(minutes=30)
    feed.tick()
    assert net.calls[-1] == f"60 since {int((NOW - 2 * HOUR).replace(tzinfo=timezone.utc).timestamp())}"
    assert len(of(a, "BTC", "H")) == 5 and of(a, "BTC", "H")[NOW] == (10, 12, 9, 10.5, 2)  # the running one goes on
    assert asset(a, "BTC").price_eur == 10  # current prices are not its business
    hold(b, "BTC", "CRYPTO")  # needs all of them
    clock.now += timedelta(minutes=15)
    feed.tick()
    assert net.calls[-1] == "60" and len(of(b, "BTC", "H")) == 5


def test_hours_make_up_for_the_day_that_is_not_over(people, net, clock):
    a, _ = people
    hold(a, "BTC", "CRYPTO")
    prices.KrakenDays(httpx.MockTransport(net), clock).tick()
    prices.KrakenHours(httpx.MockTransport(net), clock).tick()
    change(a, "BTC", price_eur=13.0, price_at=NOW + timedelta(minutes=5), price_date=NOW.date(), price_source="KRAKEN")
    assert bars(a, "BTC", "D")[TODAY] == Bar(13, 10, 13, 9, 10)  # up to the current price
    assert bars(a, "BTC", "H")[NOW] == Bar(13, 10, 13, 9, 2)
    assert bars(a, "BTC", "H")[NOW - HOUR] == Bar(10, 10, 12, 9, 2)


# ---- Lang & Schwarz ----
def test_minutes_become_candles(people, clock):
    a, b = people
    hold(a, ETF), hold(b, ETF)
    change(a, ETF, price_feed="LS", price_ticker=INSTRUMENT)
    change(b, ETF, price_feed="XETRA", backup_feed="LS", price_ticker=INSTRUMENT, price_at=NOW - 3 * DAY)
    noon = datetime(2026, 12, 23, 12)  # in Vienna
    minutes = [[ms(noon), 5], [ms(noon + timedelta(minutes=20)), 8], [ms(noon + timedelta(minutes=59)), 4], [ms(noon + HOUR), 6], [ms(noon + 2 * HOUR), None]]
    feed = prices.LangSchwarz(httpx.MockTransport(lambda _: httpx.Response(200, json={"info": {}, "series": {"intraday": {"data": minutes}}})), clock)
    feed.tick()
    assert of(a, ETF, "D") == {TODAY: (5, 8, 4, 6, None)}
    assert of(a, ETF, "H") == {noon - HOUR: (5, 8, 4, 4, None), noon: (6, 6, 6, 6, None)}  # UTC
    assert of(b, ETF, "D") == {}  # there it is only the backup
    with user_session(a, prices.SessionLocal) as s:
        price_history.remove_lang_schwarz(s, s.merge(asset(a, ETF)))
        s.commit()
    assert of(a, ETF, "D") == {}


# ---- Longer bars ----
def test_one_day_without_a_candle_makes_the_longer_bar_a_closing_price():
    assert charts.merge([Bar(2, 1, 3, 1, 5), Bar(4, 2, 6, 2, 7)]) == Bar(4, 1, 6, 1, 12)
    assert charts.merge([Bar(2, 1, 3, 1, 5), Bar(4, 2, 6, 2)]) == Bar(4, 1, 6, 1, None)
    assert charts.merge([Bar(2, 1, 3, 1, 5), Bar(4)]) == Bar(4)


def test_weeks_before_the_days_neither_overlap_nor_leave_a_gap(people):
    """Kraken's weeks begin on Thursdays, those made of days on Mondays."""
    a, _ = people
    hold(a, "BTC", "CRYPTO")
    thursday = datetime(2026, 10, 1)
    first_day = datetime(2026, 10, 20)  # a Tuesday
    with user_session(a, prices.SessionLocal) as s:
        x = s.merge(asset(a, "BTC"))
        charts.save(s, x, "W", {thursday + WEEK * n: Bar(1, 1, 1, 1, 7) for n in range(8)}, "KRAKEN")
        charts.save(s, x, "D", {first_day + DAY * n: Bar(1, 1, 1, 1, 1) for n in range(30)}, "KRAKEN")
        s.commit()
    weeks = bars(a, "BTC", "W")
    assert list(weeks)[:5] == [thursday, thursday + WEEK, thursday + 2 * WEEK, datetime(2026, 10, 22), datetime(2026, 10, 26)]
    assert [b.volume for b in weeks.values()][:5] == [7, 7, 7, 4, 7]
    assert min(bars(a, "BTC", "D")) == first_day
    months = bars(a, "BTC", "M")
    assert list(months)[:2] == [datetime(2026, 10, 1), datetime(2026, 11, 1)] and months[datetime(2026, 10, 1)].volume == 21 + 10


# ---- API ----
def test_chart(client, etf):
    d = [utcnow().date() - DAY * n for n in (3, 2, 1)]
    text = "\n".join(f"{ts(x)},40,45,38,{41 + i},100,7" for i, x in enumerate(d))
    assert upload(client, text, symbol=etf).json()["assets"][0]["added"] == 3
    got = client.get(f"/api/charts/{etf}").json()
    assert got["bars"][-3:] == [[ts(x), 40, 45, 38, 41 + i, 100] for i, x in enumerate(d)]
    assert len(got["bars"][0]) == 2  # of the day it was bought only the price is known
    assert got["average_cost_eur"] == 40 and len(got["trades"]) == 1 and got["drawings"] == []
    assert client.get(f"/api/charts/{etf}?step=H").json()["bars"] == []
    assert client.get(f"/api/charts/{etf}?step=X").status_code == 422
    client.delete(f"/api/prices/{etf}/imported")
    assert len(client.get(f"/api/charts/{etf}").json()["bars"]) == 1


def test_shorter_candles_of_a_file_are_merged(client, etf):
    day = ts(utcnow().date() - DAY)
    upload(client, f"{day + 3600},41,50,40,42,2,1\n{day},40,45,38,41,1,1", symbol=etf)
    assert client.get(f"/api/charts/{etf}").json()["bars"][-1] == [day, 40, 50, 38, 42, 3]


def test_drawings(client, google, etf, monkeypatch):
    from conftest import sign_in
    url = f"/api/charts/{etf}/drawings"
    level = client.post(url, json={"kind": "LEVEL", "a": [1700000000, 42.5]}).json()
    trend = client.post(url, json={"kind": "TREND", "a": [1700000000, 42.5], "b": [1710000000, 50]}).json()
    assert client.get(f"/api/charts/{etf}").json()["drawings"] == [level, trend]
    assert (level["b"], trend["b"]) == (None, [1710000000, 50])
    for wrong in ({"kind": "TREND", "a": [1, 1]}, {"kind": "LEVEL", "a": [1, 1], "b": [2, 2]}, {"kind": "LEVEL", "a": [1, 0]}, {"kind": "X", "a": [1, 1]}):
        assert client.post(url, json=wrong).status_code == 422
    monkeypatch.setattr(charts, "MAX_DRAWINGS", 2)
    assert client.post(url, json={"kind": "LEVEL", "a": [1, 1]}).status_code == 409
    sign_in(client, google, "bob@example.com")
    assert client.delete(f"{url}/{level['id']}").status_code == 404
    sign_in(client, google, "tester@example.com")
    assert client.delete(f"{url}/{level['id']}").json() == {"removed": True}
    assert client.delete(f"{url}/{level['id']}").json() == {"removed": False}
    assert client.get(f"/api/charts/{etf}").json()["drawings"] == [trend]
