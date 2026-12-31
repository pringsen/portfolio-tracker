"""Near-real-time prices for what the users hold, from free public sources that need no key.

- Coins: Kraken's ticker, every minute, and its candles for the price history and the charts (days once a day, hours every 15 minutes). Kraken learns which coins are asked for, but not how many or for whom.
- Stocks and ETFs, by ISIN: the trades that Deutsche Börse publishes for Xetra 15 minutes after they happened, as one small
  file per minute (https://mfs.deutsche-boerse.com/DETR-posttrade). Free as long as the data isn't commercialised. The files
  hold every trade on Xetra, so Deutsche Börse doesn't learn what is held.
- Gold coins that the user entered (see app.things): PAXG at Kraken, a token for one ounce of gold, less what a dealer keeps.
- Lang & Schwarz, only for assets that the user mapped to one of its instruments: the price every 5 minutes and the daily prices
  once a day. It is the undocumented interface behind www.ls-tc.de, so it can change or disappear. Its site terms ask for consent
  before the data is stored in a database.

Which of them may set the price of an asset is decided in app.price_choice.

An asset that neither source has, or that didn't trade, keeps its last price with the time it is from. The same goes for
failures: a source that fails is left alone for a while, longer each time, see Feed.
"""
from __future__ import annotations

import gzip
import json
import logging
import re
import threading
import zlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import func, select

from app import charts, portfolio, price_choice, price_history
from app.db import SessionLocal, user_session
from app.importers import ImportError_
from app.importers.price_file import parse_price_file
from app.models import Asset, Candle, Thing, User, utcnow

log = logging.getLogger("portfolio")

KRAKEN_URL = "https://api.kraken.com/0/public"
XETRA_URL = "https://mfs.deutsche-boerse.com/api"
LS_URL = "https://www.ls-tc.de/_rpc/json"
GOLD_TOKEN = "PAXG"
ISIN = re.compile(r"[A-Z]{2}[A-Z0-9]{9}[0-9]")


class FeedError(RuntimeError):
    def __init__(self, message: str, retry_after_s: float = 0):
        super().__init__(message)
        self.retry_after_s = retry_after_s


@dataclass(frozen=True)
class Quote:
    price_eur: float
    at: datetime  # UTC without a time zone, like every time in the database


def _get(http: httpx.Client, url: str, **params) -> httpx.Response:
    host = httpx.URL(url).host
    try:
        r = http.get(url, params=params or None)
    except httpx.HTTPError as exc:
        raise FeedError(f"Could not reach {host} ({type(exc).__name__})") from exc
    if r.status_code >= 400 and r.status_code != 404:
        wait = r.headers.get("Retry-After", "")
        raise FeedError(f"{host} answered with error {r.status_code}", float(wait) if wait.isdigit() else 0)
    return r


def _json(r: httpx.Response) -> dict:
    try:
        body = r.json()
    except ValueError:
        body = None
    if r.status_code != 200 or not isinstance(body, dict):
        raise FeedError(f"{r.url.host} sent an unexpected answer (status {r.status_code})")
    return body


class Feed:
    """A price source with its own schedule. Failures never lose a price; they only make the next attempt come later."""

    source = ""
    interval = timedelta(minutes=1)
    max_wait = timedelta(hours=1)
    key = "symbol"  # the column of Asset that has the source's name for it

    def __init__(self, transport: httpx.BaseTransport | None = None, now: Callable[[], datetime] = utcnow):
        self.http = httpx.Client(timeout=20, transport=transport, follow_redirects=True)
        self.now = now
        self.stop = threading.Event()  # set when the app shuts down
        self.failures = 0
        self.next_try = datetime.min

    def covers(self, asset: Asset) -> bool:
        """Whether the source can have a price for it."""
        raise NotImplementedError

    def wants(self, asset: Asset) -> bool:
        return self.covers(asset) and price_choice.must_be_after(asset, self.source) is not None

    def fetch(self, held: dict[str, datetime]) -> dict[str, Quote]:
        """Quotes for some or all of `held` (the source's name for it -> how new a quote must be)."""
        raise NotImplementedError

    def price(self, session, asset: Asset, price_eur: float) -> float:
        """The asset's price if the source has this one."""
        return price_eur

    def held(self) -> dict[str, datetime]:
        """What any user holds of this source's assets -> how new a quote must be to matter, the oldest if users' prices differ."""
        out: dict[str, datetime] = {}
        with SessionLocal() as s:
            user_ids = list(s.scalars(select(User.id)))
        for uid in user_ids:
            with user_session(uid, SessionLocal) as s:
                symbols = {h["symbol"] for h in portfolio.holdings(s)}
                for a in s.scalars(select(Asset).where(Asset.symbol.in_(symbols))):
                    if self.wants(a):
                        name = getattr(a, self.key)
                        out[name] = min(price_choice.must_be_after(a, self.source), out.get(name, datetime.max))
        return out

    def store(self, quotes: dict[str, Quote]) -> int:
        """Save quotes for every user who has the asset, unless a newer price is there. Returns the number of changed assets."""
        if not quotes:
            return 0
        changed = 0
        with SessionLocal() as s:
            for a in s.scalars(select(Asset).where(getattr(Asset, self.key).in_(quotes))):
                q = quotes[getattr(a, self.key)]
                if self.covers(a) and price_choice.may_set(a, self.source, q.at):
                    price_choice.set_price(a, self.price(s, a, q.price_eur), q.at, self.source)
                    price_history.note(s, a)
                    changed += 1
            s.commit()
        return changed

    def tick(self) -> int:
        """Update prices if it is time to. Returns the number of changed assets."""
        if self.stop.is_set() or self.now() < self.next_try:
            return 0
        self.next_try = self.now() + self.interval
        held = self.held()
        if not held:
            return 0
        try:
            quotes = self.fetch(held)
        except FeedError as exc:
            self._back_off(exc)
            return 0
        except Exception as exc:
            if self.stop.is_set():  # the connection was closed under it
                return 0
            log.exception("%s prices could not be read", self.source)
            self._back_off(FeedError(f"Unexpected {type(exc).__name__}"))
            return 0
        if self.failures:
            log.info("%s prices work again", self.source)
        self.failures = 0
        return self.store(quotes)

    def _back_off(self, exc: FeedError) -> None:
        self.failures += 1
        wait = min(self.interval * 2 ** min(self.failures, 10), self.max_wait)
        wait = max(wait, timedelta(seconds=min(exc.retry_after_s, 24 * 3600)))
        self.next_try = self.now() + wait
        log.warning("%s prices: %s. Keeping the last ones, next attempt in %d min", self.source, exc, wait.total_seconds() // 60)

    def close(self) -> None:
        self.stop.set()
        self.http.close()


class Kraken(Feed):
    source = "KRAKEN"
    # Kraken's names for coins that others call differently. LUNA at Kraken is what others call LUNC, not today's LUNA.
    NAMES = {"BTC": "XBT", "DOGE": "XDG", "LUNC": "LUNA", "LUNA": "LUNA2"}
    PAIRS_AGE = timedelta(days=1)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.pairs: dict[str, str] = {}  # Kraken's coin name -> its EUR pair
        self.pairs_until = datetime.min

    def covers(self, asset: Asset) -> bool:
        return asset.asset_class in ("CRYPTO", "CASH")  # CASH: stablecoins. Never by name alone: anything can be called like a coin

    def _call(self, method: str, **params) -> dict:
        body = _json(_get(self.http, f"{KRAKEN_URL}/{method}", **params))
        if body.get("error") or not isinstance(body.get("result"), dict):
            self.pairs_until = datetime.min  # a pair may be gone: read the list again next time
            raise FeedError(f"Kraken answered: {str(body.get('error'))[:150]}")
        return body["result"]

    def _pairs(self, symbols: Iterable[str]) -> dict[str, str]:
        """Kraken's EUR pair -> symbol, for the symbols that it trades."""
        if self.now() >= self.pairs_until:
            names = {key: str(p.get("wsname") or "").partition("/") for key, p in self._call("AssetPairs").items()}
            self.pairs = {base: key for key, (base, _, quote) in names.items() if quote == "EUR"}
            self.pairs_until = self.now() + self.PAIRS_AGE
        return {pair: s for s in symbols if (pair := self.pairs.get(self.NAMES.get(s, s)))}

    def fetch(self, held: dict[str, datetime]) -> dict[str, Quote]:
        wanted = self._pairs(held)
        if not wanted:
            return {}
        at, quotes = self.now(), {}
        for pair, t in self._call("Ticker", pair=",".join(sorted(wanted))).items():
            try:
                # The last trade can be old for a coin that is rarely traded in EUR; then the current bid or ask is closer.
                price = sorted(float(t[k][0]) for k in "abc")[1]
            except (KeyError, IndexError, TypeError, ValueError):
                continue
            if pair in wanted and price > 0:
                quotes[wanted[pair]] = Quote(price, at)
        return quotes


class KrakenDays(Kraken):
    """Candles of coins per day, once a day after midnight UTC, for the price history and the charts. Doesn't touch current prices."""

    interval = timedelta(minutes=10)  # how often to look whether a coin still needs its prices of yesterday
    PAUSE_S = 1.5
    DAY, WEEK = 1440, 10080  # Kraken's candle lengths, in minutes. It has the last 720 of each.

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.done: dict[str, date] = {}  # symbol -> the day on which it was fetched

    def wants(self, asset: Asset) -> bool:
        return self.covers(asset) and asset.price_feed in ("", self.source)  # not as a backup

    def fetch(self, held: dict[str, datetime]) -> dict[str, Quote]:
        today = self.now().date()
        due = [s for s in held if self._due(s, today)]
        if not due:
            return {}
        for pair, symbol in self._pairs(due).items():
            if self.stop.is_set():
                return {}
            days, weeks = self._candles(pair, self.DAY), {}
            closes = {at.date(): b.close for at, b in days.items()}
            if days and self._is_new(symbol):
                weeks = self._candles(pair, self.WEEK)
                closes |= {d: b.close for at, b in weeks.items() if (d := at.date() + timedelta(days=6)) < min(days).date()}
            with SessionLocal() as s:
                for a in s.scalars(select(Asset).where(getattr(Asset, self.key) == symbol)):
                    if self.wants(a):
                        price_history.fill(s, a, {d: self.price(s, a, p) for d, p in closes.items()}, price_history.KRAKEN_DAY, replace=True)
                        self._save(s, a, charts.DAY, days)
                        self._save(s, a, charts.WEEK, weeks)
                s.commit()
            self.done[symbol] = today
        self.done |= dict.fromkeys(due, today)  # also those that Kraken doesn't trade
        return {}

    def _due(self, symbol: str, today: date) -> bool:
        return self.done.get(symbol) != today

    def _is_new(self, symbol: str) -> bool:
        """Whether a user has the coin without its candles per week yet."""
        with SessionLocal() as s:
            has = select(Candle.asset_id).where(Candle.step == charts.WEEK, Candle.source == self.source)
            return any(self.wants(a) for a in s.scalars(select(Asset).where(getattr(Asset, self.key) == symbol, Asset.id.not_in(has))))

    def _save(self, session, asset: Asset, step: str, candles: dict[datetime, charts.Bar]) -> None:
        charts.save(session, asset, step, {at: b.times(self.price(session, asset, 1.0)) for at, b in candles.items()}, self.source)

    def _candles(self, pair: str, minutes: int, running: bool = False, **params) -> dict[datetime, charts.Bar]:
        """Candles by their start, without the one that is still running unless asked for."""
        self.stop.wait(self.PAUSE_S)
        rows = self._call("OHLC", pair=pair, interval=minutes, **params).get(pair)
        length, now = timedelta(minutes=minutes), self.now()
        try:
            return {at: b for at, b in charts.from_kraken(rows) if running or at + length <= now}
        except (TypeError, ValueError, IndexError):
            raise FeedError("Kraken's price history has an unknown format") from None


class KrakenHours(KrakenDays):
    """Candles of coins per hour, with the running one, for the charts."""

    interval = timedelta(minutes=15)
    HOUR = 60

    def fetch(self, held: dict[str, datetime]) -> dict[str, Quote]:
        for pair, symbol in self._pairs(held).items():
            if self.stop.is_set():
                return {}
            known = self._known_until(symbol)
            since = {"since": int((known - timedelta(hours=2)).replace(tzinfo=timezone.utc).timestamp())} if known else {}
            hours = self._candles(pair, self.HOUR, running=True, **since)
            with SessionLocal() as s:
                for a in s.scalars(select(Asset).where(getattr(Asset, self.key) == symbol)):
                    if self.wants(a):
                        self._save(s, a, charts.HOUR, hours)
                s.commit()
        return {}

    def _known_until(self, symbol: str) -> datetime | None:
        """The last hour that every user who has the coin has a candle of. None if one has none."""
        with SessionLocal() as s:
            ids = [a.id for a in s.scalars(select(Asset).where(getattr(Asset, self.key) == symbol)) if self.wants(a)]
            q = select(func.max(Candle.start)).where(Candle.step == charts.HOUR, Candle.source == self.source, Candle.asset_id.in_(ids))
            last = list(s.scalars(q.group_by(Candle.asset_id)))
        return min(last) if last and len(last) == len(ids) else None


class _GoldCoins:
    """For feeds of Kraken: gold coins of one ounce instead of cryptocurrencies."""

    key = "price_ticker"

    def covers(self, asset: Asset) -> bool:
        return asset.price_ticker == GOLD_TOKEN and asset.price_feed == self.source

    def price(self, session, asset: Asset, price_eur: float) -> float:
        return price_eur * (1 - (session.scalar(select(Thing.cut).where(Thing.asset_id == asset.id)) or 0.0))


class Gold(_GoldCoins, Kraken):
    """The current price of gold coins."""


class GoldDays(_GoldCoins, KrakenDays):
    """Their daily prices. Kraken has them since October 2019."""

    def _due(self, symbol: str, today: date) -> bool:
        return super()._due(symbol, today) or self._is_new(symbol)  # coins may be added at any time of the day


class GoldHours(_GoldCoins, KrakenHours):
    """Their hourly prices."""


class Xetra(Feed):
    source = "XETRA"
    interval = timedelta(minutes=5)
    max_wait = timedelta(hours=6)
    PREFIX = "DETR-posttrade"
    ZONE = ZoneInfo("Europe/Berlin")
    OPEN, CLOSE = time(7, 58), time(22, 2)  # includes the extended hours, 8:00 to 22:00
    DELAY = timedelta(minutes=25)  # files come 15 minutes late; keep looking a bit longer than that
    PAUSE_S = 1.5  # between two files; the server blocks bursts
    MAX_FILES = 100  # per run; what is left comes with the next one
    NOT_A_PRICE = {"CANC", "BENC", "NPFT", "TNCP"}  # cancelled, or agreed at something other than the market price

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.scanned: set[str] = set()  # files that need no second look
        self.last_held: dict[str, datetime] = {}
        self.backlog = True  # there may be older files to look at, even while the exchange is closed

    def covers(self, asset: Asset) -> bool:
        return bool(ISIN.fullmatch(asset.symbol))

    def _local(self, utc: datetime) -> datetime:
        return utc.replace(tzinfo=timezone.utc).astimezone(self.ZONE)

    def _trading(self, utc: datetime) -> bool:
        local = self._local(utc)
        return local.weekday() < 5 and self.OPEN <= local.time() <= self.CLOSE

    def _minute(self, name: str) -> datetime | None:
        """When the trades in a file happened, e.g. DETR-posttrade-2026-12-23T16_36.json.gz (UTC)."""
        try:
            return datetime.strptime(name, f"{self.PREFIX}-%Y-%m-%dT%H_%M.json.gz")
        except (TypeError, ValueError):
            return None

    def fetch(self, held: dict[str, datetime]) -> dict[str, Quote]:
        if any(at < self.last_held.get(i, datetime.max) for i, at in held.items()):
            # Something new, or another user has it with an older price: files searched before may have it.
            self.scanned.clear()
            self.backlog = True
        self.last_held = held
        if not self.backlog and not self._trading(self.now()) and not self._trading(self.now() - self.DELAY):
            return {}
        self.backlog = True  # until this run gets to its end
        names = _json(_get(self.http, f"{XETRA_URL}/{self.PREFIX}")).get("CurrentFiles")
        if not isinstance(names, list):
            raise FeedError("Deutsche Börse's list of files has an unknown format")
        self.scanned &= set(names)
        files = sorted(((m, n) for n in names if (m := self._minute(n)) and self._trading(m)), reverse=True)
        quotes: dict[str, Quote] = {}
        read = 0
        # Newest first, so an ISIN is done with the first file that has it, or once the files are older than its price.
        for minute, name in files:
            missing = {i for i, at in held.items() if i not in quotes and at < minute + timedelta(minutes=1)}
            if not missing:
                break
            if name in self.scanned:
                continue
            if read >= self.MAX_FILES or self.stop.wait(self.PAUSE_S if read else 0):
                return quotes
            read += 1
            try:
                quotes.update(self._read(name, missing))
            except FeedError:
                self.store(quotes)  # what was found so far
                raise
            self.scanned.add(name)
        self.backlog = False
        return quotes

    def _read(self, name: str, isins: set[str]) -> dict[str, Quote]:
        """The last trade in EUR of each ISIN in a file."""
        r = _get(self.http, f"{XETRA_URL}/download/{name}")
        if r.status_code == 404:  # deleted since the list was made
            return {}
        try:
            lines = gzip.decompress(r.content).decode("utf-8", "replace").splitlines()
        except (OSError, EOFError, zlib.error):
            raise FeedError("Deutsche Börse sent a file that can't be unpacked") from None
        found: dict[str, Quote] = {}
        for line in lines:
            if not any(i in line for i in isins):
                continue
            try:
                t = json.loads(line)
                isin, price = t["instrumentIdentificationCode"], float(t["price"])
                at = datetime.fromisoformat(t["tradingDateAndTime"][:19])
                usable = (isin in isins and price > 0 and t["priceCurrency"] == "EUR" and t["priceNotation"] == "MONE"
                          and not self.NOT_A_PRICE & set((t.get("flags") or "").split(",")))
            except (KeyError, TypeError, ValueError):
                continue
            if usable and (isin not in found or at >= found[isin].at):
                found[isin] = Quote(price, at)
        return found


@dataclass(frozen=True)
class Instrument:
    id: str
    name: str
    isin: str
    wkn: str = ""
    kind: str = ""


@dataclass(frozen=True)
class Chart:
    instrument: Instrument
    quote: Quote
    days: dict[date, float]  # without today


class LangSchwarz(Feed):
    """Prices at which Lang & Schwarz trades, for assets that are mapped to an instrument of theirs (Asset.price_ticker)."""

    source = price_choice.LS
    key = "price_ticker"
    interval = timedelta(minutes=5)
    max_wait = timedelta(hours=6)
    ZONE = ZoneInfo("Europe/Vienna")
    OPEN, CLOSE = time(7, 20), time(23, 10)
    CLOSED_INTERVAL = timedelta(hours=1)  # also catches what they quote on weekends
    PAUSE_S = 1.0

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.last_run = datetime.min
        self.last_held: dict[str, datetime] = {}

    def covers(self, asset: Asset) -> bool:
        return bool(asset.price_ticker) and self.source in (asset.price_feed, asset.backup_feed)

    def _trading(self) -> bool:
        local = self.now().replace(tzinfo=timezone.utc).astimezone(self.ZONE)
        return local.weekday() < 5 and self.OPEN <= local.time() <= self.CLOSE

    def fetch(self, held: dict[str, datetime]) -> dict[str, Quote]:
        if not self._trading() and held.keys() <= self.last_held.keys() and self.now() - self.last_run < self.CLOSED_INTERVAL:
            return {}
        quotes: dict[str, Quote] = {}
        for i, instrument in enumerate(sorted(held)):
            if self.stop.wait(self.PAUSE_S if i else 0):
                return quotes
            try:
                points = self._minutes(self._chart(instrument, marketId=1, quotetype="mid", series="intraday"))
            except FeedError:
                self.store(quotes)  # what was found so far
                raise
            if points:
                quotes[instrument] = self._last(points)
                self._save_candles(instrument, points)
        self.last_run, self.last_held = self.now(), held
        return quotes

    def _chart(self, instrument: str, **params) -> dict:
        body = _json(_get(self.http, f"{LS_URL}/instrument/chart/dataForInstrument", instrumentId=instrument, **params))
        if not isinstance(body.get("info"), dict) or not isinstance(body.get("series"), dict):
            raise FeedError("Lang & Schwarz sent a chart in an unknown format")
        return body

    def _minutes(self, body: dict) -> list[tuple[datetime, float]]:
        """The prices during the latest trading day, by their local time. None for an instrument that doesn't exist."""
        try:
            # Their clock shows Vienna's time but calls it UTC.
            return sorted((datetime.fromtimestamp(ms / 1000, timezone.utc).replace(tzinfo=self.ZONE), float(p))
                          for ms, p in body["series"]["intraday"]["data"] if ms and p is not None and 0 < float(p) < float("inf"))
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            raise FeedError("Lang & Schwarz sent prices in an unknown format") from None

    def _last(self, points: list[tuple[datetime, float]]) -> Quote:
        local, price = points[-1]
        return Quote(price, min(local.astimezone(timezone.utc).replace(tzinfo=None), self.now()))

    def _quote(self, body: dict) -> Quote | None:
        """The latest price during the day, or None if there is none, as for an instrument that doesn't exist."""
        points = self._minutes(body)
        return self._last(points) if points else None

    def _save_candles(self, instrument: str, points: list[tuple[datetime, float]]) -> None:
        """Candles of the day so far. Each time all of them, because a price may have been missing before."""
        days = charts.group(charts.from_prices((at.replace(tzinfo=None), p) for at, p in points), charts.day_of)
        hours = charts.group(charts.from_prices((at.astimezone(timezone.utc).replace(tzinfo=None), p) for at, p in points), charts.hour_of)
        with SessionLocal() as s:
            for a in s.scalars(select(Asset).where(Asset.price_ticker == instrument)):
                if self.covers(a) and a.price_feed == self.source:  # not as a backup
                    charts.save(s, a, charts.DAY, days, self.source)
                    charts.save(s, a, charts.HOUR, hours, self.source)
            s.commit()

    def search(self, text: str) -> list[Instrument]:
        """Instruments by name, ISIN or WKN."""
        r = _get(self.http, f"{LS_URL}/.lstc/instrument/search/main", q=text)
        try:
            return [Instrument(str(int(x["instrumentId"])), " ".join(str(x["displayname"]).split()), str(x.get("isin") or ""),
                               str(x.get("wkn") or ""), str(x.get("categoryName") or "")) for x in r.json()]
        except (KeyError, TypeError, ValueError, AttributeError):
            raise FeedError("Lang & Schwarz answered the search in an unknown format") from None

    def chart(self, instrument: str) -> Chart | None:
        """An instrument with its latest price and all daily prices. None if it doesn't exist or has no price."""
        body = self._chart(instrument)
        quote = self._quote(body)
        if not quote:
            return None
        history = body["series"].get("history")
        name = history.get("name") if isinstance(history, dict) else None
        return Chart(Instrument(instrument, " ".join(str(name or "").split()), str(body["info"].get("isin") or "")), quote, self._days(body))

    def _days(self, body: dict) -> dict[date, float]:
        try:
            parsed = parse_price_file(json.dumps(body), self.now().date())
        except ImportError_:  # nothing before today
            return {}
        return next(iter(parsed.prices.values()))


class LangSchwarzDays(LangSchwarz):
    """Its daily prices, once a day, for the price history. Doesn't touch current prices."""

    interval = timedelta(minutes=10)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.done: dict[str, date] = {}  # instrument -> the day on which it was fetched

    def wants(self, asset: Asset) -> bool:
        return self.covers(asset) and asset.price_feed == self.source  # not as a backup

    def fetch(self, held: dict[str, datetime]) -> dict[str, Quote]:
        today = self.now().date()
        for i, instrument in enumerate(sorted(n for n in held if self.done.get(n) != today)):
            if self.stop.wait(self.PAUSE_S if i else 0):
                return {}
            days = self._days(self._chart(instrument, marketId=1, quotetype="mid", series="history"))
            with SessionLocal() as s:
                for a in s.scalars(select(Asset).where(Asset.price_ticker == instrument)):
                    if self.wants(a):
                        price_history.fill(s, a, days, price_history.LS_DAY, replace=True)
                s.commit()
            self.done[instrument] = today
        return {}
