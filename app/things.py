"""Things the user owns outside of any broker: gold coins, and things that lose value on a schedule.

Each is an asset with ordinary transactions, so that every other figure in the app includes it. What is special is where its price
comes from:
- Gold coins of one ounce: Kraken's price of PAXG, a token for one ounce of gold, less what a dealer keeps. See prices.Gold.
- Things that lose value: worked out for each day from the schedule in Thing, and stored in the price history.
"""
from __future__ import annotations

import uuid
from collections import deque
from datetime import date, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app import price_choice, price_history, prices
from app.models import Asset, AssetClass, Broker, Candle, Drawing, PriceDay, Thing, Transaction, TxType

GOLD, WEAR = "GOLD", "WEAR"
LINE, REST, DATE = "LINE", "REST", "DATE"
PLACE = "My things"  # the broker they are booked under
YEAR = 365.25


class Invalid(ValueError):
    """Shown to the user."""


# ---- Schedule ----
def worth(t: Thing, day: date) -> float:
    """What a thing that loses value is worth on a day. A value that the user corrected counts from its day on."""
    corrected = t.fixed_on is not None and day >= t.fixed_on
    value, since = (t.fixed_eur, t.fixed_on) if corrected else (t.start_eur, t.start_on)
    years = max((day - since).days, 0) / YEAR
    if t.method == LINE:
        return max(value - t.start_eur * t.rate * years, 0.0)
    if t.method == REST:
        return value * (1 - t.rate) ** years
    if day >= t.end_on:
        return t.end_eur
    return value + (t.end_eur - value) * max((day - since).days, 0) / (t.end_on - since).days


def refresh(session: Session, only: Thing | None = None) -> None:
    """Bring the prices of things that lose value up to today. With `only`, write that one's whole history again. Doesn't commit."""
    today = date.today()
    for t in [only] if only else session.scalars(select(Thing).where(Thing.kind == WEAR)):
        asset = session.get(Asset, t.asset_id)
        last = None
        if only:
            session.execute(delete(PriceDay).where(PriceDay.asset_id == asset.id))
        else:
            last = session.scalar(select(PriceDay.date).where(PriceDay.asset_id == asset.id).order_by(PriceDay.date.desc()).limit(1))
        first = last + timedelta(days=1) if last else t.start_on
        days = [first + timedelta(days=n) for n in range((today - first).days + 1)]
        price_history.fill(session, asset, {d: worth(t, d) for d in days}, price_choice.PLAN, replace=True)
        asset.price_eur, asset.price_date, asset.price_at, asset.price_source = worth(t, today), today, None, price_choice.PLAN


# ---- Bookings ----
def _place(session: Session) -> Broker:
    broker = session.scalar(select(Broker).join(Transaction).join(Thing, Thing.asset_id == Transaction.asset_id).limit(1))  # may have been renamed
    broker = broker or session.scalar(select(Broker).where(Broker.name == PLACE))
    if not broker:
        broker = Broker(name=PLACE, source="manual", withholds_kest=False)
        session.add(broker)
        session.flush()
    return broker


def bookings(session: Session, asset_id: int) -> list[Transaction]:
    """Purchases and sales, oldest first, purchases before sales on the same day."""
    rows = session.scalars(select(Transaction).where(Transaction.asset_id == asset_id))
    return sorted(rows, key=lambda t: (t.date, t.type != TxType.BUY.value, t.id))


def _check(session: Session, t: Thing) -> None:
    session.flush()
    held = 0.0
    for b in bookings(session, t.asset_id):
        held += b.quantity if b.type == TxType.BUY.value else -b.quantity
        if held < -1e-9:
            raise Invalid(f"You would have sold more coins than you had on {b.date.isoformat()}.")


def _fill_booking(tx: Transaction, kind: str, quantity: float, each_eur: float, day: date) -> Transaction:
    if day > date.today():
        raise Invalid("The day can't be in the future.")
    tx.type, tx.quantity, tx.date = kind, quantity, day
    tx.amount_eur = round(quantity * each_eur * (-1 if kind == TxType.BUY.value else 1), 2)
    return tx


def _new_booking(session: Session, asset: Asset) -> Transaction:
    return Transaction(broker_id=_place(session).id, asset_id=asset.id, external_id=f"thing-{uuid.uuid4().hex}")


def book(session: Session, t: Thing, kind: str, quantity: float, each_eur: float, day: date, booking_id: int | None = None) -> None:
    """Add a purchase or sale of coins, or change one. Raises Invalid. Doesn't commit."""
    if t.kind != GOLD:
        raise Invalid("Only coins can be bought and sold here.")
    tx = _own_booking(session, t, booking_id) if booking_id else _new_booking(session, session.get(Asset, t.asset_id))
    session.add(_fill_booking(tx, kind, quantity, each_eur, day))
    _check(session, t)


def _own_booking(session: Session, t: Thing, booking_id: int) -> Transaction:
    tx = session.scalar(select(Transaction).where(Transaction.id == booking_id, Transaction.asset_id == t.asset_id))
    if t.kind != GOLD or not tx:
        raise Invalid("Unknown purchase or sale.")
    return tx


def unbook(session: Session, t: Thing, booking_id: int) -> None:
    session.delete(_own_booking(session, t, booking_id))
    _check(session, t)
    if not bookings(session, t.asset_id):
        raise Invalid("This is the only purchase. Remove the coins altogether instead.")


# ---- Adding, changing, removing ----
def _name(name: str) -> str:
    name = " ".join(name.split())
    if not 0 < len(name) <= 128:
        raise Invalid("Enter a name of up to 128 characters.")
    return name


def _new_asset(session: Session, prefix: str, **fields) -> Asset:
    taken = set(session.scalars(select(Asset.symbol)))
    symbol = next(s for n in range(1, len(taken) + 2) if (s := f"{prefix}-{n}") not in taken)
    asset = Asset(symbol=symbol, **fields)
    session.add(asset)
    session.flush()
    return asset


def add_gold(session: Session, name: str, quantity: float, each_eur: float, bought: date, cut: float, in_plan: bool, quote: prices.Quote | None) -> Thing:
    """Raises Invalid. Doesn't commit. Without a quote, the coins are worth what they cost until Kraken's price arrives."""
    asset = _new_asset(session, "GOLDCOIN", name=_name(name), asset_class=AssetClass.METALS.value,
                       price_feed=price_choice.KRAKEN, price_ticker=prices.GOLD_TOKEN)
    t = Thing(asset_id=asset.id, kind=GOLD, cut=cut, in_plan=in_plan)
    session.add(t)
    book(session, t, TxType.BUY.value, quantity, each_eur, bought)
    if quote:
        price_choice.set_price(asset, quote.price_eur * (1 - cut), quote.at, price_choice.KRAKEN)
        price_history.note(session, asset)
    else:
        asset.price_eur, asset.price_date, asset.price_source = each_eur, bought, "TRADE"
    return t


def _set_schedule(t: Thing, start_eur: float, start_on: date, method: str, rate: float, end_eur: float | None, end_on: date | None) -> None:
    if start_on > date.today():
        raise Invalid("The start can't be in the future.")
    if method == DATE:
        if end_eur is None or end_on is None:
            raise Invalid("Enter the value at the end and its day.")
        if end_on <= start_on:
            raise Invalid("The end must be after the start.")
        if end_eur > start_eur:
            raise Invalid("The value at the end can't be above the value at the start.")
    t.start_eur, t.start_on, t.method, t.rate = start_eur, start_on, method, 0.0 if method == DATE else rate
    t.end_eur, t.end_on = (end_eur, end_on) if method == DATE else (None, None)
    _check_correction(t)


def _check_correction(t: Thing) -> None:
    if t.fixed_on is None:
        return
    if t.fixed_on <= t.start_on:
        raise Invalid(f"The corrected value of {t.fixed_on.isoformat()} must be after the start.")
    if t.end_on and t.fixed_on >= t.end_on:
        raise Invalid(f"The corrected value of {t.fixed_on.isoformat()} must be before the end.")


def add_wear(session: Session, name: str, in_plan: bool, **schedule) -> Thing:
    t = Thing(kind=WEAR, in_plan=in_plan)
    _set_schedule(t, **schedule)
    asset = _new_asset(session, "THING", name=_name(name), asset_class=AssetClass.FIXED.value, price_feed=price_choice.PLAN)
    t.asset_id = asset.id
    session.add(t)
    session.add(_fill_booking(_new_booking(session, asset), TxType.BUY.value, 1.0, t.start_eur, t.start_on))
    session.flush()
    refresh(session, t)
    return t


def change_gold(session: Session, t: Thing, name: str, cut: float, in_plan: bool) -> None:
    asset = session.get(Asset, t.asset_id)
    asset.name, t.in_plan = _name(name), in_plan
    if cut != t.cut:  # stored prices are after the dealer's cut
        factor = (1 - cut) / (1 - t.cut)
        for row in session.scalars(select(PriceDay).where(PriceDay.asset_id == asset.id, PriceDay.source.in_([price_choice.KRAKEN, price_history.KRAKEN_DAY]))):
            row.price_eur *= factor
        session.execute(update(Candle).where(Candle.asset_id == asset.id).values({c: getattr(Candle, c) * factor for c in ("open", "high", "low", "close")}))
        if asset.price_source == price_choice.KRAKEN:
            asset.price_eur *= factor
        t.cut = cut


def change_wear(session: Session, t: Thing, name: str, in_plan: bool, **schedule) -> None:
    _set_schedule(t, **schedule)
    session.get(Asset, t.asset_id).name, t.in_plan = _name(name), in_plan
    _fill_booking(bookings(session, t.asset_id)[0], TxType.BUY.value, 1.0, t.start_eur, t.start_on)
    refresh(session, t)


def correct(session: Session, t: Thing, value_eur: float | None, day: date | None) -> None:
    """Set what a thing was really worth on a day; the schedule goes on from there. None: forget the correction."""
    if t.kind != WEAR:
        raise Invalid("The value of coins follows the gold price.")
    if value_eur is not None and (day is None or day > date.today()):
        raise Invalid("Enter the day of this value. It can't be in the future.")
    t.fixed_eur, t.fixed_on = (value_eur, day) if value_eur is not None else (None, None)
    _check_correction(t)
    refresh(session, t)


def remove(session: Session, t: Thing) -> None:
    """Forget a thing with everything about it, as if it had never been entered. Doesn't commit."""
    for model in (Transaction, PriceDay, Candle, Drawing):
        session.execute(delete(model).where(model.asset_id == t.asset_id))
    asset = session.get(Asset, t.asset_id)
    session.delete(t)
    session.flush()
    session.delete(asset)


# ---- Reading ----
def _after_a_year(bought: date) -> date:
    """The first day on which a sale is tax-free: more than a year after the purchase (§ 31 EStG)."""
    try:
        same = bought.replace(year=bought.year + 1)
    except ValueError:  # 29 February
        same = date(bought.year + 1, 2, 28)
    return same + timedelta(days=1)


def gold_gain(session: Session, asset: Asset, today: date) -> tuple[float, float]:
    """The gain if all coins were sold today: (tax-free, taxed as income because the coins were bought within a year).

    The coins that were bought first are the ones that were sold first.
    """
    lots: deque[list] = deque()
    for b in bookings(session, asset.id):
        if b.type == TxType.BUY.value:
            lots.append([b.quantity, -b.amount_eur / b.quantity, b.date])
            continue
        left = b.quantity
        while left > 1e-9 and lots:
            used = min(left, lots[0][0])
            lots[0][0] -= used
            left -= used
            if lots[0][0] <= 1e-9:
                lots.popleft()
    free = short = 0.0
    for quantity, each, bought in lots:
        gain = quantity * (asset.price_eur - each)
        if today >= _after_a_year(bought):
            free += gain
        else:
            short += gain
    return round(free, 2), round(short, 2)


def overview(session: Session, today: date | None = None) -> list[dict]:
    """Every thing with what the user entered. Values and gains are in the performance of its asset."""
    today = today or date.today()
    out = []
    for t in session.scalars(select(Thing).order_by(Thing.asset_id)):
        a = session.get(Asset, t.asset_id)
        row = {"symbol": a.symbol, "name": a.name, "kind": t.kind, "in_plan": t.in_plan}
        if t.kind == GOLD:
            free, short = gold_gain(session, a, today)
            row |= {"cut": t.cut, "price_eur": a.price_eur, "tax_free_gain_eur": free, "short_gain_eur": short,
                    "gold_eur": a.price_eur / (1 - t.cut) if a.price_source == price_choice.KRAKEN else None,
                    "bookings": [{"id": b.id, "type": b.type, "date": b.date.isoformat(), "quantity": b.quantity, "each_eur": abs(b.amount_eur) / b.quantity}
                                 for b in bookings(session, a.id)]}
        else:
            ahead = [date(today.year + n, today.month, min(today.day, 28)) for n in range(1, 21)]
            row |= {"start_eur": t.start_eur, "start_on": t.start_on.isoformat(), "method": t.method, "rate": t.rate,
                    "end_eur": t.end_eur, "end_on": t.end_on.isoformat() if t.end_on else None,
                    "fixed_eur": t.fixed_eur, "fixed_on": t.fixed_on.isoformat() if t.fixed_on else None,
                    "next_year_eur": round(worth(t, today) - worth(t, today + timedelta(days=365)), 2),
                    "ahead": [[d.isoformat(), round(worth(t, d), 2)] for d in ahead]}
        out.append(row)
    return out
