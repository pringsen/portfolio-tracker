"""Positions, valuation and yearly report built from transactions."""
from collections import defaultdict
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import current_user_id
from app.freedom import Scenario, simulate
from app.models import Asset, Broker, Expense, Setting, Snapshot, Transaction, TxType, Wallet, DEFAULT_SETTINGS


def settings(session: Session) -> dict[str, str]:
    values = dict(DEFAULT_SETTINGS)
    values.update({s.key: s.value for s in session.scalars(select(Setting))})
    return values


def set_setting(session: Session, key: str, value: str) -> None:
    session.merge(Setting(user_id=current_user_id(session), key=key, value=str(value)))


def _position_changes(session: Session) -> list[Transaction]:
    """Transactions that change a position, oldest first (brokers deliver them in any order).

    Only the day is known, so within a day buys come before sells and fees. Moving coins into or out of staking can
    show up as a sell and a buy of the same quantity at no value on one day: that is no trade and must not touch the
    cost, so such pairs are left out. Not in wallets: there each booking is a real movement of coins.
    """
    wallets = set(session.scalars(select(Wallet.broker_id)))
    txs = [t for t in session.scalars(select(Transaction).where(Transaction.asset_id.is_not(None)))
           if t.type in (TxType.BUY.value, TxType.SELL.value, TxType.FEE.value, TxType.REBOOKING.value)]
    open_rebookings = {t.id for lots in incomplete_rebookings(txs) for t in lots}
    moves: dict[tuple, dict[str, list[Transaction]]] = defaultdict(lambda: defaultdict(list))
    for t in txs:
        if t.type in (TxType.BUY.value, TxType.SELL.value) and not t.amount_eur and t.broker_id not in wallets:
            moves[t.broker_id, t.asset_id, t.date, t.quantity][t.type].append(t)
    paired = {t.id for m in moves.values() for pair in zip(m[TxType.BUY.value], m[TxType.SELL.value]) for t in pair}
    return sorted((t for t in txs if t.id not in paired | open_rebookings), key=_booking_order)


def _booking_order(t: Transaction) -> tuple:
    prefix, _, number = t.external_id.partition("-")
    if prefix == "depot" and number.isdigit():  # flatex numbers its bookings, so the order within a day is known
        return t.date, 0, int(number)
    return t.date, 1 if t.type == TxType.BUY.value else 2, t.id


def incomplete_rebookings(txs: list[Transaction]) -> list[list[Transaction]]:
    """Rebookings of a day that don't add up to zero units, because the export ends in the middle of them.

    Their effect on the cost is unknown until a later import brings the rest, so they are left out until then.
    """
    groups: dict[tuple, list[Transaction]] = defaultdict(list)
    for t in txs:
        if t.type == TxType.REBOOKING.value:
            groups[t.broker_id, t.asset_id, t.date].append(t)
    return [lots for lots in groups.values() if abs(sum(t.quantity for t in lots)) > 1e-6]


TRANSFER_DAYS = (-1, 5)  # when coins may arrive, counted from the day they left (time zones, slow Bitcoin transactions)
TRANSFER_SHORT = 0.01  # share of the coins that may be missing on arrival, if the sender's quantity includes the fee


def _transfers(session: Session, txs: list[Transaction]) -> dict[int, Transaction]:
    """Coins moved between a wallet and another of the user's accounts: id of the BUY -> the SELL it came from.

    Both sides are booked without an EUR amount and say nothing about each other, so they are matched by coin, quantity
    and day. The closest quantities are matched first, each booking at most once.
    """
    wallets = set(session.scalars(select(Wallet.broker_id)))
    if not wallets:
        return {}
    outs: dict[int, list[Transaction]] = defaultdict(list)
    for t in txs:
        if t.type == TxType.SELL.value and not t.amount_eur and t.quantity > 0:
            outs[t.asset_id].append(t)
    candidates = []
    for t in txs:
        if t.type != TxType.BUY.value or t.amount_eur or t.quantity <= 0:
            continue
        for o in outs[t.asset_id]:
            short, days = o.quantity - t.quantity, (t.date - o.date).days
            if (o.broker_id != t.broker_id and (o.broker_id in wallets or t.broker_id in wallets)
                    and -1e-8 <= short <= max(1e-8, o.quantity * TRANSFER_SHORT) and TRANSFER_DAYS[0] <= days <= TRANSFER_DAYS[1]):
                candidates.append((round(abs(short), 8), abs(days), o.id, t.id, o))
    matched: dict[int, Transaction] = {}
    used: set[int] = set()
    for _, _, out_id, in_id, o in sorted(candidates, key=lambda c: c[:4]):
        if out_id not in used and in_id not in matched:
            matched[in_id] = o
            used.add(out_id)
    return matched


def _in_transfer_order(txs: list[Transaction], came_from: dict[int, Transaction]) -> list[Transaction]:
    """Move both sides of a transfer so that coins leave before they arrive, and arrive before they are spent.

    `txs` is oldest first, with buys before sells within a day. Transfers go in between; other positions keep their order.
    """
    if not came_from:
        return txs
    leaves = {o.id for o in came_from.values()}
    involved = {(t.broker_id, t.asset_id) for t in txs if t.id in leaves or t.id in came_from}
    days: dict[date, tuple[list, list, list]] = defaultdict(lambda: ([], [], []))
    for t in txs:
        if t.id in leaves:
            days[t.date][1].append(t)
        elif t.id in came_from:
            days[max(t.date, came_from[t.id].date)][1].append(t)
        else:
            after = t.type != TxType.BUY.value and (t.broker_id, t.asset_id) in involved
            days[t.date][2 if after else 0].append(t)
    out: list[Transaction] = []
    held: dict[tuple[int, int], float] = defaultdict(float)

    def book(t: Transaction) -> None:
        out.append(t)
        if t.type != TxType.REBOOKING.value:
            held[t.broker_id, t.asset_id] += t.quantity if t.type == TxType.BUY.value else -t.quantity

    def ready(t: Transaction, waiting: list[Transaction]) -> bool:
        if t.id in came_from:
            return came_from[t.id] not in waiting
        return held[t.broker_id, t.asset_id] >= t.quantity - 1e-8

    for day in sorted(days):
        first, waiting, last = days[day]
        for t in first:
            book(t)
        while waiting:  # there can be a chain on one day (exchange -> wallet -> wallet): follow the coins
            t = next((t for t in waiting if ready(t, waiting)), None) or next(t for t in waiting if t.id not in came_from)
            waiting.remove(t)
            book(t)
        for t in last:
            book(t)
    return out


def replay(session: Session) -> tuple[dict, dict, dict[int, float]]:
    """Quantity and average cost per (broker, asset), and per sale (by transaction id) what the units sold had cost.

    A sale of more units than were held is missing from the latter: its cost is not known.
    """
    qty: dict[tuple[int, int], float] = defaultdict(float)
    cost: dict[tuple[int, int], float] = defaultdict(float)
    sold: dict[int, float] = {}
    changes = _position_changes(session)
    came_from = _transfers(session, changes)
    leaves = {o.id for o in came_from.values()}
    in_transit: dict[int, float] = {}  # transfer (id of the SELL) -> what its coins had cost
    for tx in _in_transfer_order(changes, came_from):
        key = (tx.broker_id, tx.asset_id)
        if tx.type == TxType.BUY.value:
            qty[key] += tx.quantity
            # Coins that a wallet received count at their value on that day, unless they came from another account.
            cost[key] += in_transit.pop(came_from[tx.id].id, 0.0) if tx.id in came_from else tx.cost_eur - tx.amount_eur
        elif tx.type == TxType.REBOOKING.value:
            cost[key] += tx.cost_eur
        else:  # sold, or paid as a fee in the asset itself
            if qty[key] > 0:
                before = cost[key]
                cost[key] *= max(qty[key] - tx.quantity, 0) / qty[key]
                if tx.id in leaves:
                    in_transit[tx.id] = before - cost[key]
                elif tx.type == TxType.SELL.value and tx.quantity <= qty[key] + 1e-6:
                    sold[tx.id] = before - cost[key]
            qty[key] -= tx.quantity
    return qty, cost, sold


def holdings(session: Session) -> list[dict]:
    qty, cost, _ = replay(session)
    brokers = {b.id: b for b in session.scalars(select(Broker))}
    assets = {a.id: a for a in session.scalars(select(Asset))}
    rows = []
    for (broker_id, asset_id), q in qty.items():
        if abs(q) < 1e-9:
            continue
        a = assets[asset_id]
        value = q * a.price_eur
        rows.append(
            {
                "broker": brokers[broker_id].name,
                "symbol": a.symbol,
                "name": a.name or a.symbol,
                "asset_class": a.shown_class,
                "quantity": q,
                "price_eur": a.price_eur,
                "price_date": a.price_date.isoformat() if a.price_date else None,
                "price_at": a.price_at.isoformat(timespec="seconds") + "Z" if a.price_at else None,
                "price_source": a.price_source,
                "value_eur": round(value, 2),
                "cost_eur": round(cost[(broker_id, asset_id)], 2),
                "unrealized_eur": round(value - cost[(broker_id, asset_id)], 2),
            }
        )
    total = sum(r["value_eur"] for r in rows) or 1
    for r in rows:
        r["weight"] = r["value_eur"] / total
    return sorted(rows, key=lambda r: -r["value_eur"])


def monthly_cost(session: Session) -> float:
    return sum(e.monthly_share_eur for e in session.scalars(select(Expense)))


def expenses(session: Session) -> list[dict]:
    return [
        {**{c: getattr(e, c) for c in ("id", "position", "category", "cost_eur", "frequency", "share", "stage")},
         "monthly_share_eur": round(e.monthly_share_eur, 2)}
        for e in session.scalars(select(Expense).order_by(Expense.category))
    ]


def average_expected_return(session: Session) -> float:
    """Expected yearly return of the portfolio: that of each asset by its value, or the one in the settings where it has none."""
    general = float(settings(session)["expected_return"])
    own = {a.symbol: a.own_return for a in session.scalars(select(Asset)) if a.own_return is not None}
    rows = holdings(session)
    total = sum(r["value_eur"] for r in rows)
    if not own or total <= 0:
        return general
    return round(sum(r["value_eur"] * own.get(r["symbol"], general) for r in rows) / total, 6)


def freedom(
    session: Session,
    expected_return: float | None = None,
    inflation: float | None = None,
    monthly_savings: float | None = None,
    monthly_spend: float | None = None,
    shock: float = 0.0,
) -> dict:
    """Simulate with today's portfolio; whatever is None comes from the user's settings and expenses."""
    cfg = settings(session)
    scenario = Scenario(
        start_assets=summary(session)["net_worth_eur"],
        monthly_spend=monthly_spend if monthly_spend is not None else monthly_cost(session),
        expected_return=expected_return if expected_return is not None else average_expected_return(session),
        inflation=inflation if inflation is not None else float(cfg["inflation"]),
        tax_on_yield=float(cfg["tax_on_yield"]),
        monthly_savings=monthly_savings if monthly_savings is not None else float(cfg["monthly_savings"]),
        start_year=date.today().year,
        birth_year=int(cfg["birth_year"]),
        pension_start_year=int(cfg["pension_start_year"]) if cfg["pension_start_year"] else None,
        pension_monthly_net=float(cfg["pension_monthly_net"]),
        shock=shock,
    )
    return {"scenario": scenario.__dict__, **simulate(scenario).to_dict()}


def summary(session: Session) -> dict:
    h = holdings(session)
    total = sum(r["value_eur"] for r in h)
    by_class: dict[str, float] = defaultdict(float)
    by_broker: dict[str, float] = defaultdict(float)
    for r in h:
        by_class[r["asset_class"]] += r["value_eur"]
        by_broker[r["broker"]] += r["value_eur"]
    brokers = [
        {
            "name": b.name,
            "source": b.source,
            "withholds_kest": b.withholds_kest,
            "last_import": b.last_import.isoformat() if b.last_import else None,
            "value_eur": round(by_broker.get(b.name, 0.0), 2),
        }
        for b in session.scalars(select(Broker).order_by(Broker.name))
    ]
    return {
        "net_worth_eur": round(total, 2),
        "by_class": {k: round(v, 2) for k, v in by_class.items()},
        "brokers": brokers,
        "monthly_cost_eur": round(monthly_cost(session), 2),
        "expected_return": average_expected_return(session),
        "history": [
            {"date": s.date.isoformat(), "value": s.value_eur, "invested": s.net_invested_eur}
            for s in session.scalars(select(Snapshot).order_by(Snapshot.date))
        ],
    }


def year_report(session: Session, year: int) -> dict:
    start, end = date(year, 1, 1), date(year, 12, 31)
    txs = list(session.scalars(select(Transaction).where(Transaction.date >= start, Transaction.date <= end)))
    sum_type = lambda *types: sum(t.amount_eur for t in txs if t.type in {x.value for x in types})  # noqa: E731

    gains = sum(t.realized_pnl_eur for t in txs if t.type == TxType.SELL.value and (t.realized_pnl_eur or 0) > 0)
    losses = sum(t.realized_pnl_eur for t in txs if t.type == TxType.SELL.value and (t.realized_pnl_eur or 0) < 0)
    dividends = sum_type(TxType.DIVIDEND, TxType.INTEREST)
    withheld = sum(t.tax_withheld_eur for t in txs)
    foreign = sum(t.foreign_tax_eur for t in txs)
    kest = float(settings(session)["kest_rate"])

    # Income from brokers that do not withhold Austrian KESt must be declared (E1kv).
    non_withholding = {b.id for b in session.scalars(select(Broker).where(Broker.withholds_kest.is_(False)))}
    to_declare = sum(
        (t.realized_pnl_eur or 0) if t.type == TxType.SELL.value else t.amount_eur
        for t in txs
        if t.broker_id in non_withholding and t.type in (TxType.SELL.value, TxType.DIVIDEND.value, TxType.INTEREST.value)
    )

    snaps = list(session.scalars(select(Snapshot).order_by(Snapshot.date)))
    monthly = monthly_returns(snaps)

    def snap_at(d: date) -> float | None:
        before = [s for s in snaps if s.date <= d]
        return before[-1].value_eur if before else None

    return {
        "year": year,
        "start_value_eur": snap_at(date(year - 1, 12, 31)),
        "end_value_eur": snap_at(end),
        "net_deposits_eur": round(sum_type(TxType.DEPOSIT, TxType.WITHDRAWAL), 2),
        "income_eur": round(dividends, 2),
        "fees_eur": round(sum(t.fee_eur for t in txs), 2),
        "tax": {
            "realized_gains_eur": round(gains, 2),
            "realized_losses_eur": round(losses, 2),
            "dividends_eur": round(dividends, 2),
            "foreign_withholding_eur": round(foreign, 2),
            "kest_withheld_eur": round(withheld, 2),
            "to_declare_eur": round(to_declare, 2),
            "estimated_split_sales": sum(1 for t in txs if t.tax_estimated),
            "estimated_kest_due_eur": round(max(to_declare, 0) * kest, 2),
        },
        "monthly_returns": monthly,
    }


def monthly_returns(snaps: list[Snapshot]) -> dict[str, list[float | None]]:
    """Month-end to month-end returns, adjusted for net deposits (simple Modified-Dietz-free approximation)."""
    month_end: dict[tuple[int, int], Snapshot] = {}
    for s in snaps:
        month_end[(s.date.year, s.date.month)] = s
    keys = sorted(month_end)
    out: dict[str, list[float | None]] = {}
    for prev, cur in zip(keys, keys[1:]):
        p, c = month_end[prev], month_end[cur]
        flow = c.net_invested_eur - p.net_invested_eur
        r = (c.value_eur - flow) / p.value_eur - 1 if p.value_eur else None
        out.setdefault(str(cur[0]), [None] * 12)[cur[1] - 1] = None if r is None else round(r * 100, 2)
    return out
