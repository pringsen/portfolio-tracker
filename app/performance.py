"""How each asset did over a period, wherever it is held, with purchases and sales taken out of the gain.

    gain = value at the end - value at the start - net purchases + distributions

The return is money-weighted: the constant rate at which the value at the start and each payment would have grown to today's
value. Only days on which the asset was held count, so a pause between a sale and a new purchase doesn't distort it.
Everything is before tax. Prices are the daily ones of app.price_history, and the current price for today.
"""
from __future__ import annotations

from bisect import bisect_right
from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import portfolio, price_choice, price_history
from app.models import Asset, CoinNote, PriceDay, Thing, Transaction, TxType, Wallet

PERIODS = ("1m", "3m", "ytd", "1y", "all")
MAX_PRICE_AGE = timedelta(days=31)  # an older price says too little about the value on a day
REWARD_SHARE = 0.1  # coins that arrive at a broker without a price are a reward, unless they are more than this share of what was there
UNLINKED_EUR = 100.0  # coins of less than this that left or arrived aren't worth a warning
DAYS_PER_YEAR = 365


def start_of(period: str, today: date) -> date | None:
    """The day whose closing value a period starts from. None: from the first transaction."""
    if period == "all":
        return None
    if period == "ytd":
        return date(today.year - 1, 12, 31)
    back = {"1m": 1, "3m": 3, "1y": 12}[period]
    year, month = divmod(today.year * 12 + today.month - 1 - back, 12)
    return date(year, month + 1, min(today.day, monthrange(year, month + 1)[1]))


@dataclass
class Move:
    """What changed on a day: units, and the money that went in (positive) or came out."""
    day: date
    units: float = 0.0
    paid: float = 0.0
    distribution: float = 0.0
    unlinked: float = 0.0  # value of coins that left for, or arrived from, somewhere the app doesn't know
    unpriced: bool = False  # `unlinked` can't be valued


@dataclass
class Line:
    """One asset: its moves, oldest first, and its prices."""
    asset: Asset
    today: date
    moves: list[Move] = field(default_factory=list)
    days: list[date] = field(default_factory=list)
    prices: list[float] = field(default_factory=list)

    def add(self, day: date, price: float) -> None:
        """The price of a trade. Not used here: a single trade says little about the price at the end of the day."""

    def price(self, day: date) -> float | None:
        if day >= self.today:
            return self.asset.price_eur
        i = bisect_right(self.days, day) - 1
        by_hand = price_choice.MANUAL in (self.asset.price_feed, self.asset.price_source)  # stays valid until it is changed
        if i < 0 or (not by_hand and day - self.days[i] > MAX_PRICE_AGE):
            return None
        return self.prices[i]


def _lines(session: Session, assets: list[Asset], today: date, kind: type[Line] = Line) -> dict[int, Line]:
    lines = {a.id: kind(a, today) for a in assets}
    q = select(PriceDay.asset_id, PriceDay.date, PriceDay.price_eur).where(PriceDay.asset_id.in_(lines)).order_by(PriceDay.date)
    for asset_id, day, price in session.execute(q):
        lines[asset_id].days.append(day)
        lines[asset_id].prices.append(price)

    changes = portfolio._position_changes(session)
    for t in changes:
        if t.asset_id in lines and t.quantity and abs(t.amount_eur) >= 1:
            lines[t.asset_id].add(t.date, abs(t.amount_eur) / t.quantity)
    came_from = portfolio._transfers(session, changes)
    leaves = portfolio.left_with(came_from)
    swap_costs = portfolio.swap_costs(session)
    lost = set(session.scalars(select(CoinNote.transaction_id).where(CoinNote.kind == "LOST")))
    wallets = set(session.scalars(select(Wallet.broker_id)))
    held: dict[tuple[int, int], float] = defaultdict(float)  # units per broker, to tell rewards from deposits
    for t in changes:
        line = lines.get(t.asset_id)
        if line is None or t.type == TxType.REBOOKING.value:
            continue
        sign = 1 if t.type == TxType.BUY.value else -1
        before = held[t.broker_id, t.asset_id]
        held[t.broker_id, t.asset_id] += sign * t.quantity
        # Both sides of a transfer count on the day the coins left, so that they are never missing in between.
        parts = came_from.get(t.id, [])
        line.moves += [Move(p.left.date, p.share * t.quantity) for p in parts]
        quantity = t.quantity * (1 - sum(p.share for p in parts))
        if parts and quantity < 1e-9:
            continue
        move = Move(t.date, sign * quantity)
        fee = t.fee_eur if t.order_ref else 0.0  # flatex: the amount of a trade is without the order fee, see app.settlement
        moved = t.type != TxType.FEE.value and not t.amount_eur and t.id not in leaves and t.id not in lost
        if moved and (sign < 0 or t.broker_id in wallets or quantity > REWARD_SHARE * before):
            price = line.price(t.date)
            value = t.cost_eur * quantity / t.quantity if price is None else price * quantity
            move.paid, move.unlinked, move.unpriced = sign * value, value, not value
        else:
            move.paid = fee - t.amount_eur + swap_costs.get(t.id, 0.0)
        line.moves.append(move)
    income = select(Transaction).where(Transaction.asset_id.in_(lines), Transaction.type.in_([TxType.DIVIDEND.value, TxType.INTEREST.value]))
    for t in session.scalars(income):
        lines[t.asset_id].moves.append(Move(t.date, distribution=t.amount_eur))
    for line in lines.values():
        line.moves.sort(key=lambda m: m.day)
    return lines


def growth(payments: list[tuple[int, float]], end_value: float, span: int) -> float | None:
    """By what factor money grew over `span` days, so that `payments` (days before the end, amount) end up at `end_value`.

    None if no single rate explains it.
    """
    if span <= 0 or not payments:
        return None

    def gap(factor: float) -> float:
        return sum(amount * factor ** (days / span) for days, amount in payments) - end_value

    lo, hi = 1e-9, 1e6
    if gap(lo) > 0 or gap(hi) < 0:
        return None
    for _ in range(200):
        mid = (lo * hi) ** 0.5
        if hi / lo - 1 < 1e-14:  # as exact as it gets
            break
        if gap(mid) > 0:
            hi = mid
        else:
            lo = mid
    return (lo * hi) ** 0.5


def _result(lines: list[Line], start: date | None, today: date) -> dict | None:
    """The figures of one or more assets together. None if a price or everything else is missing."""
    if not lines:
        return None
    moves = sorted((m for line in lines for m in line.moves if start is None or m.day > start), key=lambda m: m.day)
    if start is None:
        if not moves:
            return None
        start = moves[0].day - timedelta(days=1)
    units, start_value = {}, 0.0
    for line in lines:
        units[id(line)] = sum(m.units for m in line.moves if m.day <= start)
        if abs(units[id(line)]) > 1e-9:
            price = line.price(start)
            if price is None:
                return None
            start_value += units[id(line)] * price
    end_value = sum(sum(m.units for m in line.moves) * line.asset.price_eur for line in lines)

    # Days on which anything was held. Time stands still in between, or a loss before a pause would fade away during it.
    of_day: dict[date, list[tuple[int, float]]] = defaultdict(list)
    for line in lines:
        for m in line.moves:
            if m.day > start and m.units:
                of_day[m.day].append((id(line), m.units))
    held_days, last = 0, start
    clock: list[tuple[date, int]] = [(start, 0)]  # held days until then
    for day in [*sorted(d for d in of_day if d <= today), today]:
        if any(u > 1e-9 for u in units.values()):
            held_days += (day - last).days
        last = day
        clock.append((day, held_days))
        for key, change in of_day.pop(day, ()):
            units[key] += change

    net, income = sum(m.paid for m in moves), sum(m.distribution for m in moves)
    payments = [(held_days, start_value)] if start_value else []
    payments += [(held_days - clock[bisect_right(clock, m.day, key=lambda c: c[0]) - 1][1], m.paid - m.distribution)
                 for m in moves if m.paid or m.distribution]
    factor = growth(payments, end_value, held_days)
    return {
        "from": start.isoformat(),
        "start_value_eur": round(start_value, 2),
        "net_purchases_eur": round(net, 2),
        "distributions_eur": round(income, 2),
        "end_value_eur": round(end_value, 2),
        "gain_eur": round(end_value - start_value - net + income, 2),
        "return": factor - 1 if factor else None,
        "return_pa": factor ** (DAYS_PER_YEAR / held_days) - 1 if factor and held_days > DAYS_PER_YEAR + 1 else None,
        "days_held": held_days,
        "unlinked": any(m.unpriced or m.unlinked >= UNLINKED_EUR for m in moves),
    }


def lead(asset: Asset, by_symbol: dict[str, Asset]) -> Asset:
    """The asset under which this one is shown."""
    return by_symbol.get(asset.part_of, asset) if asset.part_of else asset


def _groups(session: Session, today: date) -> tuple[list[tuple[Asset, list[Line]]], list[dict]]:
    """Held assets by the asset they are shown under, and the holdings."""
    rows = portfolio.holdings(session)
    everything = {a.symbol: a for a in session.scalars(select(Asset))}
    held = [everything[s] for s in dict.fromkeys(r["symbol"] for r in rows)]
    lines = _lines(session, held, today)
    groups: dict[str, list[Line]] = defaultdict(list)
    for a in held:
        groups[lead(a, everything).symbol].append(lines[a.id])
    return [(everything[s], members) for s, members in groups.items()], rows


def overview(session: Session, today: date | None = None) -> dict:
    """Every asset held, the most valuable first, with its result per period, and the same for all of them together.

    The total leaves out assets without a price at the start of a period; `missing` names them. Assets that were sold
    completely are not part of it, and neither are things owned outside of any broker (`thing`), see app.things.
    """
    today = today or date.today()
    groups, rows = _groups(session, today)
    whole = sum(r["value_eur"] for r in rows)
    things = set(session.scalars(select(Thing.asset_id)))
    from app import growth  # it builds on this module

    general = float(portfolio.settings(session)["expected_return"])
    chosen = growth.expected(session)
    out, usable = [], {p: [] for p in PERIODS}
    missing: dict[str, list[str]] = {p: [] for p in PERIODS}
    for asset, lines in groups:
        symbols = {line.asset.symbol for line in lines}
        places = [r for r in rows if r["symbol"] in symbols]
        value = sum(r["value_eur"] for r in places)
        periods = {}
        for p in PERIODS:
            start = start_of(p, today)
            result = periods[p] = _result(lines, start, today)
            if result is not None and asset.id in things:
                continue
            if result is None:
                missing[p].append(asset.name or asset.symbol)
            else:
                usable[p] += lines
                known = [line.price(start) for line in lines if line.asset is asset] if start else []
                was_held = start and sum(m.units for line in lines if line.asset is asset for m in line.moves if m.day <= start) > 1e-9
                result["price_change"] = asset.price_eur / known[0] - 1 if was_held and known and known[0] else None
        own = {line.asset.symbol: chosen.get(line.asset.symbol, general if line.asset.own_return is None else line.asset.own_return) for line in lines}
        yearly = sum(r["value_eur"] * own[r["symbol"]] for r in places)  # expected, before tax
        out.append({"expected_eur": round(yearly, 2), "symbol": asset.symbol, "name": asset.name or asset.symbol, "asset_class": asset.shown_class,
                    "value_eur": round(value, 2), "weight": value / whole if whole else 0.0, "places": places, "periods": periods,
                    "thing": asset.id in things})
    out.sort(key=lambda a: (-a["value_eur"], a["symbol"]))
    total = {p: _result(usable[p], start_of(p, today), today) for p in PERIODS}
    return {"assets": out, "value_eur": round(whole, 2), "total": total, "missing": missing}


def series(session: Session, symbol: str, period: str, today: date | None = None) -> dict | None:
    """Day by day: the value of an asset, and what it would be without any gain (value at the start plus net payments)."""
    today = today or date.today()
    lines = next((lines for a, lines in _groups(session, today)[0] if a.symbol == symbol), None)
    if lines is None:
        return None
    result = _result(lines, start_of(period, today), today)
    if result is None:
        return {"points": []}
    start = date.fromisoformat(result["from"])
    units = [sum(m.units for m in line.moves if m.day <= start) for line in lines]
    todo = [[m for m in line.moves if m.day > start] for line in lines]
    put_in, points = result["start_value_eur"], []
    for n in range((today - start).days + 1):
        day, value = start + timedelta(days=n), 0.0
        for i, line in enumerate(lines):
            while todo[i] and todo[i][0].day <= day:
                m = todo[i].pop(0)
                units[i] += m.units
                put_in += m.paid - m.distribution
            if value is not None and abs(units[i]) > 1e-9:
                price = line.price(day)
                value = None if price is None else value + units[i] * price
        if value is not None:
            points.append([day.isoformat(), round(value, 2), round(put_in, 2)])
    return {"points": price_history.thin(points, price_history.CHART_POINTS)}
