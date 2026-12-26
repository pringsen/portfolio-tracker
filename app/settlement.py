"""Order fees, KESt and realised gains for brokers that report trades and cash separately (flatex).

The securities file has the value of a trade, the account file what the order moved in cash. For a purchase the
difference is the order fee. For a sale it is fee and KESt in one amount, which also can be negative: Austrian brokers
offset losses within the calendar year and pay back KESt. Fee and KESt are never listed on their own, so for sales the
split is estimated and marked with Transaction.tax_estimated.

Files can arrive in any order and overlap, so everything is worked out again after each import.
"""
import json
from collections import defaultdict
from statistics import median

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app import portfolio
from app.models import Asset, Broker, OrderSettlement, Transaction, TxType

MAX_FEE = 30.0  # EUR; more than this for one execution isn't just a fee
DEFAULT_FEE = 5.90  # used only if there is no purchase to learn the usual fee from


def _orders(session: Session, broker_id: int | None = None) -> dict[tuple[int, str], tuple[list, list]]:
    """(broker, order number) -> its executions and its cash bookings, each in booking order."""
    orders: dict[tuple[int, str], tuple[list, list]] = defaultdict(lambda: ([], []))
    for side, model in enumerate((Transaction, OrderSettlement)):
        rows = select(model).where(model.order_ref.is_not(None))
        if broker_id is not None:
            rows = rows.where(model.broker_id == broker_id)
        for r in session.scalars(rows):
            orders[r.broker_id, r.order_ref][side].append(r)
    for sides in orders.values():
        for rows in sides:
            rows.sort(key=lambda r: (len(r.external_id), r.external_id))  # numbers of growing length
    return orders


def split(deducted: float, gain: float | None, paid_this_year: float, kest_rate: float, usual_fee: float) -> tuple[float, float]:
    """Split what a sale's cash is short of its value into (fee, tax). Negative tax is KESt paid back."""
    candidates = [0.0]
    if gain is not None:
        expected = gain * kest_rate
        candidates = [expected, 0.0] if gain > 0 else [max(expected, -paid_this_year), 0.0]  # no more back than was paid
    for tax in candidates:
        if 0 <= round(deducted - tax, 2) <= MAX_FEE:
            return round(deducted - tax, 2), round(tax, 2)
    return usual_fee, round(deducted - usual_fee, 2)


def _by_hand(t: Transaction) -> bool:
    """Whether the user corrected the money of a trade. Then its fee and tax are what they said, not what the files add up to."""
    return bool({"amount_eur", "fee_eur", "tax_withheld_eur"} & set(json.loads(t.imported or "{}")))


def booking_of(session: Session, t: Transaction) -> OrderSettlement | None:
    """What a trade moved on the cash account, if that is known."""
    executions, bookings = _orders(session, t.broker_id).get((t.broker_id, t.order_ref), ([], []))
    return bookings[executions.index(t)] if len(executions) == len(bookings) and t in executions else None


def reconcile(session: Session, commit: bool = True) -> None:
    """Set fee, tax and realised gain of every trade that belongs to an order, except what the user corrected."""
    cash_of: dict[int, float] = {}
    buy_fees: dict[int, list[float]] = defaultdict(list)
    trades: list[Transaction] = []
    for (broker_id, _), (executions, bookings) in _orders(session).items():
        trades += executions
        if len(executions) != len(bookings):
            continue  # one of the files doesn't cover the whole order yet
        for t, b in zip(executions, bookings):
            cash_of[t.id] = b.amount_eur
            if t.type == TxType.BUY.value and not _by_hand(t):
                buy_fees[broker_id].append(round(t.amount_eur - b.amount_eur, 2))
    if not trades:
        return
    _, _, sold = portfolio.replay(session)
    kest_rate = float(portfolio.settings(session)["kest_rate"])
    paid: dict[tuple[int, int], float] = defaultdict(float)  # KESt per broker and year so far
    brokers = {t.broker_id for t in trades}
    taxes = [t for t in session.scalars(select(Transaction).where(Transaction.type == TxType.TAX.value)) if t.broker_id in brokers]
    for t in sorted(trades + taxes, key=lambda t: (t.date, t.type != TxType.TAX.value, len(t.external_id), t.external_id)):
        if t.type != TxType.TAX.value:
            by_hand = _by_hand(t)
            if not by_hand:
                t.fee_eur, t.tax_withheld_eur, t.tax_estimated = 0.0, 0.0, False
            if t.type == TxType.SELL.value:
                t.realized_pnl_eur = round(t.amount_eur - sold[t.id], 2) if t.id in sold else None
            if t.id in cash_of and not by_hand:
                deducted = round(t.amount_eur - cash_of[t.id], 2)
                if t.type == TxType.BUY.value:
                    t.fee_eur = deducted
                else:
                    fees = buy_fees[t.broker_id]
                    t.fee_eur, t.tax_withheld_eur = split(deducted, t.realized_pnl_eur, paid[t.broker_id, t.date.year], kest_rate,
                                                          round(median(fees), 2) if fees else DEFAULT_FEE)
                    t.tax_estimated = True
        paid[t.broker_id, t.date.year] += t.tax_withheld_eur
    if commit:
        session.commit()


def warnings(session: Session, broker_id: int | None = None) -> list[str]:
    """What is missing in the imported files, in words. Empty if they fit together."""
    out = []
    rebookings = select(Transaction).where(Transaction.type == TxType.REBOOKING.value)
    if broker_id is not None:
        rebookings = rebookings.where(Transaction.broker_id == broker_id)
    names = {a.id: a.name or a.symbol for a in session.scalars(select(Asset))}
    for lots in portfolio.incomplete_rebookings(list(session.scalars(rebookings))):
        out.append(f"The Depotumsätze end in the middle of a fund rebooking ({names[lots[0].asset_id]}, {lots[0].date:%d.%m.%Y}). "
                   "It is ignored until you upload an export that includes that whole day")
    no_trade, no_cash = [], []
    for executions, bookings in _orders(session, broker_id).values():
        if len(executions) < len(bookings):
            no_trade.append(bookings[0].date)
        elif len(executions) > len(bookings):
            no_cash.append(executions[0].date)
    if no_trade:
        out.append(f"{_orders_text(no_trade)} in the Kontoumsätze but missing or incomplete in the Depotumsätze, so your holdings are wrong. "
                   "Upload the Depotumsätze for that period too (one export can stop at 100 rows)")
    if no_cash:
        out.append(f"{_orders_text(no_cash)} in the Depotumsätze but missing or incomplete in the Kontoumsätze, so fees and KESt are missing. "
                   "Upload the Kontoumsätze for that period too")
    return out


def _orders_text(dates: list) -> str:
    first, last = min(dates), max(dates)
    when = f"on {first:%d.%m.%Y}" if first == last else f"from {first:%d.%m.%Y} to {last:%d.%m.%Y}"
    return f"{len(dates)} order{'s' if len(dates) > 1 else ''} {when} {'are' if len(dates) > 1 else 'is'}"


def forget(session: Session, broker: Broker) -> None:
    """Drop the settlements of a broker that is about to be deleted."""
    session.execute(delete(OrderSettlement).where(OrderSettlement.broker_id == broker.id))
