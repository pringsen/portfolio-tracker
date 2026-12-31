"""Candles and drawings for the Charts page.

A candle has the first, highest, lowest and last price of an hour, a day or a week, and what was traded, if known:
- Coins: Kraken's candles. Days and weeks once a day, hours every 15 minutes. It has the last 720 of each, the app keeps them.
- Assets mapped to Lang & Schwarz: built from its prices per minute. It only has those of the latest trading day, so candles
  begin on the day the app starts to collect them. They are quotes, not trades, so there is no volume.
- Kraken's price files that the user uploads.

Days without a candle still have the closing price of app.price_history. The chart shows those as a line.
"""
from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from app import price_choice, price_history
from app.models import Asset, Candle, Drawing, PriceDay

HOUR, DAY, WEEK, MONTH = "H", "D", "W", "M"  # the last one is never stored
MAX_DRAWINGS = 50  # per asset
WEEK_LENGTH = timedelta(days=7)


class TooMany(ValueError):
    pass


@dataclass(frozen=True)
class Bar:
    close: float
    open: float | None = None  # like high and low empty if only the closing price is known
    high: float | None = None
    low: float | None = None
    volume: float | None = None

    @classmethod
    def candle(cls, open_: float, high: float, low: float, close: float, volume: float | None = None) -> Bar:
        """With a high and low that fit the other prices, whatever the source says."""
        prices = (open_, high, low, close)
        if not all(0 < p < float("inf") for p in prices):
            raise ValueError("not a price")
        return cls(close, open_, max(prices), min(prices), volume)

    def times(self, factor: float) -> Bar:
        return Bar(self.close * factor, *(None if p is None else p * factor for p in (self.open, self.high, self.low)), self.volume)


def merge(bars: Iterable[Bar]) -> Bar:
    """One bar for several in a row. It is only a candle if all of them are."""
    bars = list(bars)
    if any(b.open is None for b in bars):
        return Bar(bars[-1].close)
    volumes = [b.volume for b in bars]
    return Bar(bars[-1].close, bars[0].open, max(b.high for b in bars), min(b.low for b in bars),
               None if None in volumes else sum(volumes))


def group(bars: dict[datetime, Bar], start_of) -> dict[datetime, Bar]:
    """Merge bars into longer ones; `start_of` says where the longer bar of a time begins."""
    parts: dict[datetime, list[Bar]] = {}
    for at in sorted(bars):
        parts.setdefault(start_of(at), []).append(bars[at])
    return {at: merge(p) for at, p in parts.items()}


def day_of(at: datetime) -> datetime:
    return datetime.combine(at.date(), time.min)


def hour_of(at: datetime) -> datetime:
    return at.replace(minute=0, second=0, microsecond=0)


def _monday(at: datetime) -> datetime:
    return day_of(at) - timedelta(days=at.weekday())


def _first(at: datetime) -> datetime:
    return day_of(at).replace(day=1)


# ---- Storing ----
def save(session: Session, asset: Asset, step: str, bars: dict[datetime, Bar], source: str) -> None:
    """Keep candles, in place of those of the same time. Those of a file don't replace any. Doesn't commit."""
    if not bars:
        return
    session.flush()
    new = insert(Candle.__table__)
    if source == price_history.IMPORT:
        new = new.on_conflict_do_nothing()
    else:
        new = new.on_conflict_do_update(index_elements=["asset_id", "step", "start"],
                                        set_={c: new.excluded[c] for c in ("open", "high", "low", "close", "volume", "source")})
    session.execute(new, [{"asset_id": asset.id, "user_id": asset.user_id, "step": step, "start": at, "open": b.open, "high": b.high,
                           "low": b.low, "close": b.close, "volume": b.volume, "source": source} for at, b in bars.items()])


def _stored(session: Session, asset: Asset, step: str) -> dict[datetime, Bar]:
    q = select(Candle.start, Candle.close, Candle.open, Candle.high, Candle.low, Candle.volume)
    return {at: Bar(*b) for at, *b in session.execute(q.where(Candle.asset_id == asset.id, Candle.step == step).order_by(Candle.start))}


# ---- Reading ----
def _live(asset: Asset, bars: dict[datetime, Bar], start_of) -> None:
    """Let the bar of now end at the current price, which is newer than the last candle."""
    if asset.price_source not in (price_choice.KRAKEN, price_choice.LS) or not asset.price_at:
        return
    at, price = start_of(asset.price_at), asset.price_eur
    if at in bars and at == max(bars) and bars[at].open is not None:
        b = bars[at]
        bars[at] = Bar(price, b.open, max(b.high, price), min(b.low, price), b.volume)


def _days(session: Session, asset: Asset) -> dict[datetime, Bar]:
    """All days with a price, candles where there are any."""
    closes = session.execute(select(PriceDay.date, PriceDay.price_eur).where(PriceDay.asset_id == asset.id))
    days = {datetime.combine(d, time.min): Bar(p) for d, p in closes}
    candles = _stored(session, asset, DAY)
    days |= candles
    # The candle of a day comes when it is over. Until then its hours make up for it.
    last = max(candles, default=datetime.min)
    days |= group({at: b for at, b in _stored(session, asset, HOUR).items() if day_of(at) > last}, day_of)
    _live(asset, days, day_of)
    return dict(sorted(days.items()))


def bars(session: Session, asset: Asset, step: str) -> dict[datetime, Bar]:
    if step == HOUR:
        out = _stored(session, asset, HOUR)
        _live(asset, out, hour_of)
        return out
    days = _days(session, asset)
    # For coins the days of long ago have one price a week, and there are weekly candles for that time.
    dense = price_history.daily_from([at.date() for at in days])
    dense = datetime.combine(dense, time.min) if dense else None
    if step == DAY:
        return {at: b for at, b in days.items() if not dense or at >= dense}
    weeks = {at: b for at, b in _stored(session, asset, WEEK).items() if not dense or at < dense}
    if weeks:
        days = {at: b for at, b in days.items() if at >= max(weeks) + WEEK_LENGTH}
    if step == MONTH:
        return group(weeks | days, _first)
    if weeks:  # Kraken's weeks begin on Thursdays, so the first one after them is shorter
        return weeks | group(days, lambda at: max(_monday(at), max(weeks) + WEEK_LENGTH))
    return group(days, _monday)


def _seconds(at: datetime) -> int:
    return int(at.replace(tzinfo=timezone.utc).timestamp())


def chart(session: Session, asset: Asset, step: str) -> dict:
    """Bars as [time, close] or [time, open, high, low, close, volume], times in seconds since 1970."""
    drawings = session.scalars(select(Drawing).where(Drawing.asset_id == asset.id).order_by(Drawing.id))
    return {
        "symbol": asset.symbol, "name": asset.name or asset.symbol, "step": step,
        "bars": [[_seconds(at), b.close] if b.open is None else [_seconds(at), b.open, b.high, b.low, b.close, b.volume]
                 for at, b in bars(session, asset, step).items()],
        "drawings": [as_json(d) for d in drawings],
        **price_history.position(session, asset),
    }


def with_hours(session: Session) -> set[int]:
    """Ids of the assets that have candles per hour."""
    return set(session.scalars(select(Candle.asset_id).where(Candle.step == HOUR).distinct()))


# ---- Drawings ----
def as_json(d: Drawing) -> dict:
    return {"id": d.id, "kind": d.kind, "a": [d.from_time, d.from_price], "b": None if d.to_time is None else [d.to_time, d.to_price]}


def draw(session: Session, asset: Asset, kind: str, a: tuple[int, float], b: tuple[int, float] | None) -> Drawing:
    """Doesn't commit."""
    if len(session.scalars(select(Drawing.id).where(Drawing.asset_id == asset.id)).all()) >= MAX_DRAWINGS:
        raise TooMany(f"There are already {MAX_DRAWINGS} drawings on this asset. Remove one first.")
    d = Drawing(asset_id=asset.id, kind=kind, from_time=a[0], from_price=a[1], to_time=b and b[0], to_price=b and b[1])
    session.add(d)
    session.flush()
    return d


# ---- What sources send ----
def from_kraken(rows: Iterable) -> Iterator[tuple[datetime, Bar]]:
    """Kraken's rows: time, open, high, low, close, average, volume, trades. Raises ValueError, TypeError or IndexError."""
    for r in rows:
        if float(r[4]) > 0:
            yield datetime.fromtimestamp(int(r[0]), timezone.utc).replace(tzinfo=None), Bar.candle(*map(float, r[1:5]), None if r[6] is None else float(r[6]))


def from_prices(points: Iterable[tuple[datetime, float]]) -> dict[datetime, Bar]:
    """Bars of one price each, to be grouped."""
    return {at: Bar(p, p, p, p) for at, p in points}


def from_days(days: dict[date, Bar]) -> dict[datetime, Bar]:
    return {datetime.combine(d, time.min): b for d, b in days.items()}
