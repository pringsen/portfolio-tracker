"""One price per asset and day, kept in the app's own database.

Where the prices come from:
- Every price that a feed, a broker or a trade sets is also noted for its day, so a day ends up with its last price.
- Coins: Kraken's daily closing prices, fetched once a day. That also fills days on which the app was off, and the first
  time everything Kraken has: about two years of days, and weeks before that. See prices.KrakenDays.
- ETFs and stocks for which the user chose Lang & Schwarz: its daily prices, all it has, then once a day. See prices.LangSchwarzDays.
- Files that the user uploads, see app.importers.price_file. They only fill days without a price.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from statistics import median

from sqlalchemy import delete, func, or_, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from app import portfolio, price_choice
from app.models import Asset, Candle, PriceDay, Transaction, TxType, utcnow

KRAKEN_DAY, LS_DAY, IMPORT = "KRAKEN_DAY", "LS_DAY", "IMPORT"
# A price replaces one of the same day unless that is from a better source: a closing price beats one from during the day.
RANK = {"TRADE": 0, "MANUAL": 1, "BITPANDA": 1, "KRAKEN": 2, "XETRA": 2, "LS": 2, KRAKEN_DAY: 3, LS_DAY: 3, IMPORT: 3, price_choice.PLAN: 3}
CHART_POINTS = 500  # of the performance of an asset
PERIODS = {"1m": 30, "6m": 182, "1y": 365, "3y": 1096, "5y": 1826}  # days


class WrongAsset(ValueError):
    """The prices in a file are far from those the app has for the same days."""


def _write(session: Session, asset: Asset, days: dict[date, float], source: str, beats: list[str]) -> None:
    """Set prices, unless the day has one from a source that isn't in `beats`. Doesn't commit.

    One statement decides and writes, because feeds, syncs and uploads run at the same time and may write the same day.
    """
    if not days:
        return
    new = insert(PriceDay.__table__)
    if beats:
        there = PriceDay.__table__.c.source
        new = new.on_conflict_do_update(index_elements=["asset_id", "date"], where=or_(*(there == s for s in beats)),
                                        set_={"price_eur": new.excluded.price_eur, "source": new.excluded.source})
    else:
        new = new.on_conflict_do_nothing()
    session.execute(
        new,
        [{"asset_id": asset.id, "user_id": asset.user_id, "date": d, "price_eur": p, "source": source} for d, p in days.items()])


def note(session: Session, asset: Asset) -> None:
    """Keep the asset's current price for the day it is from. Doesn't commit."""
    if asset.price_date and asset.price_eur and asset.price_eur > 0:
        session.flush()  # the asset may be new
        rank = RANK.get(asset.price_source, 0)
        _write(session, asset, {asset.price_date: asset.price_eur}, asset.price_source, [s for s, r in RANK.items() if r <= rank])


def note_all(session: Session) -> None:
    for a in session.scalars(select(Asset)):
        note(session, a)


def fill(session: Session, asset: Asset, days: dict[date, float], source: str, replace: bool = False) -> int:
    """Add prices for days that have none; with `replace` also for days whose price is from a lesser source.

    Returns the number of changed days. Doesn't commit.
    """
    beats = [s for s, rank in RANK.items() if rank < RANK[source]] if replace else []
    there = dict(session.execute(select(PriceDay.date, PriceDay.source).where(PriceDay.asset_id == asset.id)).all())
    new = {d: p for d, p in days.items() if d not in there or there[d] in beats}
    _write(session, asset, new, source, beats)
    return len(new)


def check_same_asset(session: Session, asset: Asset, days: dict[date, float], where: str = "the file") -> None:
    """Raise if the prices are less than half or more than double of those the app has for the same days.

    Prices of trades are left out: those of a few cents can be far off.
    """
    known = session.scalars(select(PriceDay).where(PriceDay.asset_id == asset.id, PriceDay.source != "TRADE"))
    ratios = {r.date: days[r.date] / r.price_eur for r in known if r.date in days and r.price_eur > 0}
    if ratios and not 0.5 <= median(ratios.values()) <= 2:
        day = max(ratios)

        def eur(v: float) -> str:
            return f"€{v:,.2f}" if v >= 1 else f"€{v:.4g}"
        raise WrongAsset(f"On {day.isoformat()} {where} has a price of {eur(days[day])}, but {asset.name or asset.symbol} "
                         f"was at {eur(days[day] / ratios[day])}. Is this the right asset?")


def remove_imported(session: Session, asset: Asset) -> int:
    """Take back what files added. Returns the number of days with a price from one. Doesn't commit."""
    session.execute(delete(Candle).where(Candle.asset_id == asset.id, Candle.source == IMPORT))
    return session.execute(delete(PriceDay).where(PriceDay.asset_id == asset.id, PriceDay.source == IMPORT)).rowcount


def remove_lang_schwarz(session: Session, asset: Asset) -> None:
    """Forget the prices of an instrument that the asset is no longer mapped to. Doesn't commit."""
    session.execute(delete(PriceDay).where(PriceDay.asset_id == asset.id, PriceDay.source.in_([price_choice.LS, LS_DAY])))
    session.execute(delete(Candle).where(Candle.asset_id == asset.id, Candle.source == price_choice.LS))


def thin(points: list, most: int) -> list:
    """Evenly pick at most `most` points, always with the first and the last."""
    if len(points) <= most:
        return points
    step = (len(points) - 1) / (most - 1)
    return [points[round(i * step)] for i in range(most)]


def _held(session: Session) -> list[tuple[Asset, list[tuple[date, float]]]]:
    """Each asset held, the most valuable first, with all its prices."""
    value: dict[str, float] = defaultdict(float)
    for h in portfolio.holdings(session):
        value[h["symbol"]] += h["value_eur"]
    rows: dict[int, list[tuple[date, float]]] = defaultdict(list)
    q = select(PriceDay.asset_id, PriceDay.date, PriceDay.price_eur).order_by(PriceDay.date)
    for asset_id, day, price in session.execute(q):
        rows[asset_id].append((day, price))
    assets = session.scalars(select(Asset).where(Asset.symbol.in_(value)))
    return [(a, rows[a.id]) for a in sorted(assets, key=lambda a: (-value[a.symbol], a.symbol))]


def _last(points: list[tuple[date, float]], days: int | None) -> tuple[list[tuple[date, float]], bool]:
    """The last `days` days of prices, starting with the one known at that time, and whether there is one."""
    if not days:
        return points, True
    start = utcnow().date() - timedelta(days=days)
    before = [p for p in points if p[0] <= start]
    return [(start, p) for _, p in before[-1:]] + [p for p in points if p[0] > start], bool(before)


def _change(points: list[tuple[date, float]], days: int | None) -> float | None:
    """Price change over the last `days` days (or all), or None if the history doesn't go back that far."""
    points, complete = _last(points, days)
    return points[-1][1] / points[0][1] - 1 if complete and len(points) > 1 else None


def _day_change(points: list[tuple[date, float]]) -> float | None:
    """From the price of the trading day before to the last one, also if that wasn't today."""
    if len(points) < 2 or (points[-1][0] - points[-2][0]).days > 7:
        return None
    return points[-1][1] / points[-2][1] - 1


def daily_from(days: list[date]) -> date | None:
    """Since when there is a price for most days, not just one a week. None if there are too few to tell."""
    return next((d for i, d in enumerate(days) if i + 4 < len(days) and (days[i + 4] - d).days <= 13), None)


def overview(session: Session) -> list[dict]:
    """For each asset held that has a market price: the price, changes over fixed periods, and what is stored."""
    out = []
    for a, points in _held(session):
        if a.price_source == price_choice.PLAN:
            continue
        first = daily_from([d for d, _ in points])
        out.append({
            "id": a.id, "symbol": a.symbol, "name": a.name or a.symbol, "price_eur": a.price_eur,
            "changes": {"1d": _day_change(points)} | {name: _change(points, n) for name, n in PERIODS.items()},
            "first": points[0][0].isoformat() if points else None,
            "daily_from": first.isoformat() if first else None,
        })
    return out


def position(session: Session, asset: Asset) -> dict:
    """What an asset cost on average, and the trades to mark in a chart."""
    qty, cost, _ = portfolio.replay(session)
    units = sum(q for (_, a), q in qty.items() if a == asset.id)
    spent = sum(c for (b, a), c in cost.items() if a == asset.id and abs(qty[b, a]) > 1e-9)
    trades = session.scalars(select(Transaction).where(
        Transaction.asset_id == asset.id, Transaction.type.in_([TxType.BUY.value, TxType.SELL.value]),
        Transaction.quantity > 0, func.abs(Transaction.amount_eur) >= 1).order_by(Transaction.date))
    return {
        "average_cost_eur": spent / units if units > 1e-9 and spent > 0 else None,
        "trades": [{"date": t.date.isoformat(), "type": t.type, "quantity": t.quantity, "amount_eur": abs(t.amount_eur),
                    "price_eur": abs(t.amount_eur) / t.quantity} for t in trades],
    }


def detail(session: Session, asset: Asset) -> dict:
    """Every stored price of an asset, what it cost on average, and its trades."""
    rows = list(session.scalars(select(PriceDay).where(PriceDay.asset_id == asset.id).order_by(PriceDay.date)))
    return {
        "symbol": asset.symbol,
        "name": asset.name or asset.symbol,
        "points": [[r.date.isoformat(), r.price_eur] for r in rows],
        "imported": sum(r.source == IMPORT for r in rows),
        **position(session, asset),
    }
