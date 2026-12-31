"""Read a file of historical prices: Lang & Schwarz' chart data (JSON), Kraken's OHLCVT download, or a CSV with dates and prices."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone

from app.charts import Bar, day_of, from_kraken, group
from app.importers.base import ISIN_RE, ImportError_, parse_date, read_rows

FIRST_DAY = date(1970, 1, 2)
DATE_NAMES = ("date", "datum", "day", "tag", "time", "timestamp", "zeit", "zeitpunkt")
PRICE_NAMES = ("close", "schluss", "schlusskurs", "schlußkurs", "close eur", "price eur", "price (eur)", "price", "kurs", "preis", "letzter", "last")
ASSET_NAMES = ("isin", "symbol", "ticker", "asset")
CURRENCY_NAMES = ("currency", "währung", "price currency")


@dataclass
class PriceFile:
    format: str
    # symbol, or None if the file doesn't say which asset it is -> day -> price in EUR
    prices: dict[str | None, dict[date, float]] = field(default_factory=dict)
    candles: dict[date, Bar] = field(default_factory=dict)  # only Kraken's files have them, and those are for one asset


def parse_price_file(text: str, today: date) -> PriceFile:
    """Prices of `today` and later are left out: the day isn't over, so they aren't final."""
    text = text.lstrip("\ufeff").strip()
    if not text:
        raise ImportError_("The file is empty.")
    out = _lang_schwarz(text) if text[0] in "{[" else _csv(text)
    for symbol, days in out.prices.items():
        out.prices[symbol] = {d: p for d, p in sorted(days.items()) if FIRST_DAY <= d < today and 0 < p < float("inf")}
    out.prices = {s: days for s, days in out.prices.items() if days}
    out.candles = {d: b for d, b in out.candles.items() if FIRST_DAY <= d < today}
    if not out.prices:
        raise ImportError_("The file has no prices of past days.")
    return out


def _lang_schwarz(text: str) -> PriceFile:
    try:
        body = json.loads(text)
        series = body["series"]
        isin = str((body.get("info") or {}).get("isin") or "").upper()
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ImportError_("This JSON file is not a price history from Lang & Schwarz.") from None
    try:
        # Times are local ones labelled as UTC, so the UTC day is the trading day.
        days = {datetime.fromtimestamp(ms / 1000, timezone.utc).date(): float(price)
                for ms, price in series["history"]["data"] if price is not None}
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        raise ImportError_("This Lang & Schwarz file has no daily history. It needs the one with series=history.") from None
    return PriceFile("lang-schwarz", {isin if ISIN_RE.match(isin) else None: days})


def _csv(text: str) -> PriceFile:
    rows = [[c.strip() for c in r] for r in read_rows(text)]
    if re.fullmatch(r"\d{9,11}", rows[0][0]) and len(rows[0]) >= 5:
        candles = _kraken(rows)
        return PriceFile("kraken-ohlc", {None: {d: b.close for d, b in candles.items()}}, candles)
    header = [c.lower() for c in rows[0]]

    def column(names: tuple[str, ...]) -> int | None:
        return next((header.index(n) for n in names if n in header), None)

    when, price, asset, currency = map(column, (DATE_NAMES, PRICE_NAMES, ASSET_NAMES, CURRENCY_NAMES))
    if when is None or price is None:
        raise ImportError_("The file needs a header with a date column (Date, Datum) and a price column (Close, Price, Schlusskurs, "
                           "Kurs). Header was: " + ", ".join(rows[0][:8]))
    rows = [r for r in rows[1:] if len(r) > max(when, price) and r[when] and r[price]]
    foreign = {r[currency].upper() for r in rows if currency is not None and len(r) > currency and r[currency]} - {"EUR", "€"}
    if foreign or re.search(r"\b(usd|chf|gbp)\b|[$£]", header[price]):
        raise ImportError_("The prices must be in EUR" + (f", but the file has {', '.join(sorted(foreign))}." if foreign else "."))
    number = _number_reader([r[price] for r in rows])
    out = PriceFile("csv")
    for r in rows:
        symbol = (r[asset].upper() or None) if asset is not None and len(r) > asset else None
        out.prices.setdefault(symbol, {})[_day(r[when])] = number(r[price])
    return out


def _kraken(rows: list[list[str]]) -> dict[date, Bar]:
    """Time, open, high, low, close, volume, trades; without a header. Shorter candles are merged into days."""
    try:
        # Its interface has the average price before the volume, its files don't.
        found = dict(from_kraken([*r[:5], None, r[5] if len(r) > 5 else None] for r in rows))
    except (ValueError, TypeError, IndexError, OverflowError, OSError):
        raise ImportError_("This looks like a Kraken price file, but not every row has a time and a price.") from None
    ordered = sorted(found)
    if len(ordered) > 1 and min(b - a for a, b in zip(ordered, ordered[1:])).total_seconds() > 86400:
        raise ImportError_("This Kraken file has periods longer than a day. Use the daily one (…_1440.csv).")
    return {at.date(): b for at, b in group(found, day_of).items()}


def _day(value: str) -> date:
    if re.fullmatch(r"\d{9,10}|\d{12,13}", value):  # seconds or milliseconds since 1970
        return datetime.fromtimestamp(int(value) / (1000 if len(value) > 10 else 1), timezone.utc).date()
    return parse_date(value)


def _number_reader(values: list[str]):
    """How numbers are written is decided for the file as a whole: 1,234 alone can be a thousand or 1.234."""
    cleaned = [re.sub(r"[^\d.,\-]", "", v) for v in values]
    decimal = "."
    if any("," in v for v in cleaned):
        both = next((v for v in cleaned if "," in v and "." in v), None)
        if both:
            decimal = max(",.", key=both.rfind)
        elif not any(v.count(",") > 1 for v in cleaned) and not any("." in v for v in cleaned):
            decimal = ","
    elif any(v.count(".") > 1 for v in cleaned):
        decimal = ","
    thousands = "." if decimal == "," else ","

    def read(value: str) -> float:
        try:
            return float(re.sub(r"[^\d.,\-]", "", value).replace(thousands, "").replace(decimal, "."))
        except ValueError:
            raise ImportError_(f"Not a price: {value[:40]!r}") from None

    return read

