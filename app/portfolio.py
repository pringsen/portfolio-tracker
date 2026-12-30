"""Positions, valuation and yearly report built from transactions."""
import math
from collections import defaultdict
from dataclasses import asdict, replace
from datetime import date
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import expenses
from app.db import current_user_id, once
from app.freedom import FUTURES, LAST_AGE, RUNWAY_YEARS, Scenario, can_stop_saving, independent_after, outcomes, path, runway, simulate
from app.importers import flatex
from app.models import (Asset, AssetClass, Broker, CoinNote, CoinOrigin, OrderSettlement, Setting, Snapshot, Thing, Transaction, TxType, Wallet,
                        DEFAULT_SETTINGS)


def settings(session: Session) -> dict[str, str]:
    values = dict(DEFAULT_SETTINGS)
    values.update({s.key: s.value for s in session.scalars(select(Setting))})
    return values


def set_setting(session: Session, key: str, value: str) -> None:
    session.merge(Setting(user_id=current_user_id(session), key=key, value=str(value)))


def _position_changes(session: Session) -> list[Transaction]:
    return once(session, "position changes", lambda: _find_position_changes(session))


def _find_position_changes(session: Session) -> list[Transaction]:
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


class Part(NamedTuple):
    """Coins that arrived: the SELL with which they left, and their share of everything that arrived with that BUY."""
    left: Transaction
    share: float


Links = dict[int, list[Part]]  # id of the BUY -> where its coins came from; the shares add up to less than 1 if some are unknown


def _transfers(session: Session, txs: list[Transaction]) -> Links:
    if txs is _position_changes(session):  # not just some of them
        return once(session, "transfers", lambda: _match_transfers(session, txs))
    return _match_transfers(session, txs)


def _match_transfers(session: Session, txs: list[Transaction]) -> Links:
    """Coins moved between a wallet and another of the user's accounts.

    Both sides are booked without an EUR amount and say nothing about each other, so they are matched by coin, quantity
    and day. The closest quantities are matched first, each booking at most once. Arrivals that match nothing may have
    been collected from several payments, or have rested in a wallet the app doesn't know: then the payments that funded
    them (CoinOrigin) are matched in the same way. What the user linked by hand (CoinNote) goes first; if that is only a
    part of an arrival, the payments still explain the rest.
    """
    wallets = set(session.scalars(select(Wallet.broker_id)))
    outs: dict[int, list[Transaction]] = defaultdict(list)
    for t in txs:
        if t.type == TxType.SELL.value and not t.amount_eur and t.quantity > 0:
            outs[t.asset_id].append(t)
    arrived = {t.id: t for t in txs if t.type == TxType.BUY.value and not t.amount_eur and t.quantity > 0}
    by_hand: dict[int, list[Transaction]] = defaultdict(list)
    sent = {n.transaction_id: n.to_id for n in session.scalars(select(CoinNote).where(CoinNote.kind == "SENT"))}
    for group in outs.values():
        for o in group:
            to = arrived.get(sent.get(o.id))
            if to and to.asset_id == o.asset_id:
                by_hand[to.id].append(o)
    links: Links = {}
    for key, group in by_hand.items():
        total = max(arrived[key].quantity, sum(o.quantity for o in group))
        links[key] = [Part(o, o.quantity / total) for o in group]
    used = left_with(links)

    def fits(o: Transaction, quantity: float) -> bool:
        return -1e-8 <= o.quantity - quantity <= max(1e-8, o.quantity * TRANSFER_SHORT)

    def match(arrivals: list[tuple[int, Transaction, float, date]]) -> dict[int, Transaction]:
        """(key, BUY, quantity, day) -> the SELL per key"""
        candidates = []
        for key, t, quantity, day in arrivals:
            for o in outs[t.asset_id]:
                days = (day - o.date).days
                if (o.id not in used and o.broker_id != t.broker_id and (o.broker_id in wallets or t.broker_id in wallets)
                        and fits(o, quantity) and TRANSFER_DAYS[0] <= days <= TRANSFER_DAYS[1]):
                    candidates.append((round(abs(o.quantity - quantity), 8), abs(days), o.id, key, o))
        matched: dict[int, Transaction] = {}
        for _, _, out_id, key, o in sorted(candidates, key=lambda c: c[:4]):
            if out_id not in used and key not in matched:
                matched[key] = o
                used.add(out_id)
        return matched

    free = [(t.id, t, t.quantity, t.date) for t in arrived.values() if t.id not in links]
    links |= {key: [Part(o, 1.0)] for key, o in match(free).items()}
    origins: dict[int, list[CoinOrigin]] = defaultdict(list)
    for c in session.scalars(select(CoinOrigin).where(CoinOrigin.quantity > 0)):
        if c.transaction_id in arrived and (c.transaction_id in by_hand or c.transaction_id not in links):
            origins[c.transaction_id].append(c)
    totals = {key: sum(c.quantity for c in group) for key, group in origins.items()}
    for key in by_hand.keys() & origins.keys():  # payments that the user already explained
        for p in links[key]:
            same = [c for c in origins[key] if fits(p.left, c.quantity)]
            if same:
                origins[key].remove(min(same, key=lambda c: (round(abs(p.left.quantity - c.quantity), 8), abs((c.date - p.left.date).days))))
    # If much less arrived than was sent, the rest went to someone else, and nothing says whose coins are whose.
    pieces = [c for key, group in origins.items() for c in group if arrived[key].quantity >= totals[key] * (1 - TRANSFER_SHORT)]
    found = match([(c.id, arrived[c.transaction_id], c.quantity, c.date) for c in pieces])
    for c in pieces:
        if c.id in found:
            parts = links.setdefault(c.transaction_id, [])
            share = min(c.quantity / totals[c.transaction_id], 1 - sum(p.share for p in parts))
            if share > 0:
                parts.append(Part(found[c.id], share))
    return links


def _in_transfer_order(txs: list[Transaction], came_from: Links) -> list[Transaction]:
    """Move both sides of a transfer so that coins leave before they arrive, and arrive before they are spent.

    `txs` is oldest first, with buys before sells within a day. Transfers go in between; other positions keep their order.
    """
    if not came_from:
        return txs
    leaves = left_with(came_from)
    involved = {(t.broker_id, t.asset_id) for t in txs if t.id in leaves or t.id in came_from}
    days: dict[date, tuple[list, list, list]] = defaultdict(lambda: ([], [], []))
    for t in txs:
        if t.id in leaves:
            days[t.date][1].append(t)
        elif t.id in came_from:
            days[max(t.date, *(p.left.date for p in came_from[t.id]))][1].append(t)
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
            return not any(p.left in waiting for p in came_from[t.id])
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


def left_with(links: Links) -> set[int]:
    """Ids of the SELLs that are the other side of a link."""
    return {p.left.id for parts in links.values() for p in parts}


def replay(session: Session) -> tuple[dict, dict, dict[int, float]]:
    """Quantity and average cost per (broker, asset), and per sale (by transaction id) what the units sold had cost.

    A sale of more units than were held is missing from the latter: its cost is not known.
    """
    return once(session, "replay", lambda: _replay(session))


def _replay(session: Session) -> tuple[dict, dict, dict[int, float]]:
    qty: dict[tuple[int, int], float] = defaultdict(float)
    cost: dict[tuple[int, int], float] = defaultdict(float)
    sold: dict[int, float] = {}
    changes = _position_changes(session)
    came_from = _transfers(session, changes)
    leaves = left_with(came_from)
    in_transit: dict[int, float] = {}  # transfer (id of the SELL) -> what its coins had cost
    for tx in _in_transfer_order(changes, came_from):
        key = (tx.broker_id, tx.asset_id)
        if tx.type == TxType.BUY.value:
            qty[key] += tx.quantity
            # Coins that a wallet received count at their value on that day, unless they came from another account.
            parts = came_from.get(tx.id, [])
            unknown = max(1 - sum(p.share for p in parts), 0.0)
            cost[key] += sum(in_transit.pop(p.left.id, 0.0) for p in parts) + unknown * (tx.cost_eur - tx.amount_eur)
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
    return once(session, "holdings", lambda: _holdings(session))


def _holdings(session: Session) -> list[dict]:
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


def _operation(t: Transaction) -> str:
    """What the rows of one Bitpanda operation have in common, see bitpanda_api.operation_to_txs."""
    return t.external_id.rsplit(":", 1)[0]


def swap_costs(session: Session) -> dict[int, float]:
    """What each swap of one coin for another cost, by the id of the BUY.

    The coins given away are valued before the fee and those received after it. No cash moved, so the difference is a cost.
    """
    return once(session, "swap costs", lambda: _swap_costs(session))


def _swap_costs(session: Session) -> dict[int, float]:
    wallets = set(session.scalars(select(Wallet.broker_id)))
    synced = set(session.scalars(select(Broker.id).where(Broker.source == "api"))) - wallets
    operations: dict[tuple[int, str], dict[str, list[Transaction]]] = defaultdict(lambda: defaultdict(list))
    for t in session.scalars(select(Transaction).where(Transaction.broker_id.in_(synced), Transaction.asset_id.is_not(None))):
        if t.amount_eur:
            operations[t.broker_id, _operation(t)][t.type].append(t)
    out = {}
    for sides in operations.values():
        buys, sells = sides[TxType.BUY.value], sides[TxType.SELL.value]
        if buys and sells:
            paid = sum(t.amount_eur for t in buys)
            cost = sum(t.amount_eur for t in sells) + paid
            out |= {t.id: cost * t.amount_eur / paid for t in buys}
    return out


COST_SHARE = 0.002  # of everything traded for cash: a difference to the reported balance up to this is costs, more may be a payment


def cash_events(session: Session, broker: Broker) -> list[tuple[date, float]]:
    """Every change of a cash account, or nothing if the app can't know it, see cash()."""
    events, costs = _cash_account(session, broker)
    return events + costs


def cash_costs(session: Session, broker: Broker) -> list[tuple[date, float]]:
    """The part of cash_events() that no booking explains and that counts as costs."""
    return _cash_account(session, broker)[1]


def _cash_account(session: Session, broker: Broker) -> tuple[list[tuple[date, float]], list[tuple[date, float]]]:
    settled = list(session.scalars(select(OrderSettlement).where(OrderSettlement.broker_id == broker.id)))
    if broker.cash_eur is None and not settled:
        return [], []
    # An order's cash is in its settlement, after fee and tax. Its trade must not count as well.
    # Other rows of a securities file move no cash either: they are securities transferred in or out (WP-Einbuchung).
    booked = [t for t in session.scalars(select(Transaction).where(Transaction.broker_id == broker.id))
              if not t.order_ref and not t.external_id.startswith(flatex.DEPOT_ID)] + settled
    synced = broker.source == "api"
    if synced:  # a swap of one coin for another has a value on both sides, but moves no cash
        kinds = defaultdict(set)
        for t in booked:
            kinds[_operation(t)].add(t.type)
        booked = [t for t in booked if not {TxType.BUY.value, TxType.SELL.value} <= kinds[_operation(t)]]
    events = [(t.date, t.amount_eur) for t in booked if t.amount_eur]
    if broker.cash_eur is None:
        return events, []
    missing = broker.cash_eur - sum(amount for day, amount in events if day <= broker.cash_on)
    if not synced:  # a statement: what the bookings until then don't explain was there from the start
        return [*events, (min([broker.cash_on, *(day for day, _ in events)]), missing)], []
    # A synced history is complete, so a small gap is what trades cost on top of their booked amounts.
    traded = sum(abs(t.amount_eur) for t in booked if t.type in (TxType.BUY.value, TxType.SELL.value))
    if -traded * COST_SHARE <= missing < 0:
        return events, _spread([e for e in events if e[0] <= broker.cash_on], missing, broker.cash_on)
    return [*events, (broker.cash_on, missing)], []


def _spread(events: list[tuple[date, float]], missing: float, last: date) -> list[tuple[date, float]]:
    """When an account lost the money that is missing on its last day: as early as it can have been without an overdraft."""
    by_day: dict[date, float] = defaultdict(float, {last: 0.0})
    for day, amount in events:
        by_day[day] += amount
    balances, balance = [], 0.0
    for day in sorted(by_day):
        balance += by_day[day]
        balances.append((day, balance))
    lost = [(last, -missing)]  # until a day, newest first
    for day, balance in reversed(balances[:-1]):
        lost.append((day, max(min(lost[-1][1], balance), 0.0)))
    lost.reverse()
    before = [0.0, *(amount for _, amount in lost)]
    return [(day, old - new) for (day, new), old in zip(lost, before) if new - old > 1e-9]


def cash(session: Session) -> list[dict]:
    """The cash account of each broker, where the app can know it. Negative: a loan (Lombard credit).

    With a balance from a statement or a sync, it is that plus the bookings after it. Without one it is the sum of all bookings, but
    only for brokers whose account file was imported (flatex): others don't report every booking.
    """
    rows = []
    for b in session.scalars(select(Broker).order_by(Broker.name)):
        events = cash_events(session, b)
        if not events:
            continue
        since = b.cash_on if b.cash_eur is not None else None
        balance = sum(amount for _, amount in events)
        rows.append({"broker_id": b.id, "broker": b.name, "balance_eur": round(balance, 2), "from_statement": b.cash_eur is not None, "synced": b.source == "api",
                     "statement_date": since.isoformat() if since else None})
    return rows


def monthly_cost(session: Session) -> float:
    return expenses.monthly_total(session)


def _left_out(session: Session) -> set[str]:
    """Symbols of what the freedom plan must not count on, for example the flat one lives in."""
    return set(session.scalars(select(Asset.symbol).join(Thing, Thing.asset_id == Asset.id).where(Thing.in_plan.is_(False))))


def general_return(cfg: dict[str, str], asset: Asset) -> float:
    """What an asset is expected to return a year unless the user chose something for it. Stablecoins and the like count as cash."""
    return float(cfg["cash_return" if asset.shown_class == AssetClass.CASH.value else "expected_return"])


def cash_total(session: Session) -> float:
    """All cash accounts with money in them. Loans are liabilities and are not set off against it."""
    return sum(max(c["balance_eur"], 0.0) for c in cash(session))


def average_expected_return(session: Session) -> float:
    """Expected yearly return of what is in the plan: that of each asset (see app.growth) and of the cash accounts, by value."""
    from app import growth  # it builds on this module

    general = float(settings(session)["expected_return"])
    own = growth.expected(session)
    rows = [r for r in holdings(session) if r["symbol"] in own]
    money = cash_total(session)
    total = sum(r["value_eur"] for r in rows) + money
    earned = sum(r["value_eur"] * own[r["symbol"]] for r in rows) + money * float(settings(session)["cash_return"])
    return round(earned / total, 6) if total > 0 else general


# How strongly the value of each kind of asset varies in a year, and how much they move together. Shares and gold: J.P. Morgan's
# long-term assumptions for 2026 (both 16.7 to 16.8 %, correlation 0.11). Coins: Bitcoin varied 3.6 times as much as gold
# until the end of 2024 (iShares), but less over time. Their correlations are assumptions.
VOLATILITY = {"STOCKS": 0.17, "METALS": 0.17, "CRYPTO": 0.55, "FIXED ASSET": 0.0, "CASH": 0.0}
CORRELATION = {frozenset(("STOCKS", "METALS")): 0.1, frozenset(("STOCKS", "CRYPTO")): 0.3, frozenset(("METALS", "CRYPTO")): 0.1}


def expected_volatility(session: Session) -> float:
    """Of the net worth in the plan, from today's mix. A loan makes it larger: the ups and downs stay, the net worth is smaller."""
    skip = _left_out(session)
    risk: dict[str, float] = defaultdict(float)  # EUR by class
    value = sum(c["balance_eur"] for c in cash(session))
    for h in holdings(session):
        if h["symbol"] not in skip:
            value += h["value_eur"]
            risk[h["asset_class"]] += h["value_eur"] * VOLATILITY.get(h["asset_class"], VOLATILITY["STOCKS"])
    if value <= 0:
        return 0.0
    variance = sum(x * y * (1.0 if a == b else CORRELATION.get(frozenset((a, b)), 0.0)) for a, x in risk.items() for b, y in risk.items())
    return round(min(math.sqrt(variance) / value, 1.0), 2)


def freedom(
    session: Session,
    expected_return: float | None = None,
    inflation: float | None = None,
    monthly_savings: float | None = None,
    monthly_spend: float | None = None,
    shock: float = 0.0,
    tax_yearly: bool = False,
    volatility: float | None = None,
    with_range: bool = True,
) -> dict:
    """Simulate with today's portfolio, without things that are left out of the plan; whatever is None comes from the user's settings and expenses."""
    scenario, left_out = _scenario(session, expected_return, inflation, monthly_savings, monthly_spend, shock, tax_yearly)
    result = {"scenario": scenario.__dict__, "left_out_eur": round(left_out, 2), **simulate(scenario).to_dict()}
    if with_range:
        result["range"] = asdict(outcomes(scenario, expected_volatility(session) if volatility is None else volatility))
    return result


def _scenario(session: Session, expected_return=None, inflation=None, monthly_savings=None, monthly_spend=None, shock=0.0, tax_yearly=False) -> tuple[Scenario, float]:
    cfg = settings(session)
    skip = _left_out(session)
    left_out = sum(h["value_eur"] for h in holdings(session) if h["symbol"] in skip) if skip else 0.0
    return Scenario(
        start_assets=round(net_worth(session) - left_out, 2),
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
        tax_yearly=tax_yearly,
    ), left_out


def stress_test(session: Session, cuts: dict[str, float], shock: float = 0.0, invest: bool = True) -> dict:
    """Life as today against a life with some costs cut (stage -> fraction) and a portfolio that falls once.

    Each has two answers: how long the money lasts without any income, and when one is independent while the income goes on.
    invest: what is no longer spent is saved on top. Without income there is nothing to save."""
    now = expenses.monthly_by_stage(session)
    kept = {stage: cost * (1 - cuts.get(stage, 0.0)) for stage, cost in now.items()}
    today, _ = _scenario(session, monthly_spend=sum(now.values()))
    freed = sum(now.values()) - sum(kept.values())
    test = replace(today, monthly_spend=sum(kept.values()), shock=shock, monthly_savings=today.monthly_savings + (freed if invest else 0.0))

    def answers(s: Scenario, by_stage: dict[str, float]) -> dict:
        r, run = simulate(s), runway(s)
        return {"by_stage": {k: round(v, 2) for k, v in by_stage.items()}, "monthly_eur": round(s.monthly_spend, 2),
                "capital_eur": round(s.start_assets * (1 - s.shock), 2), "capital_needed_eur": r.capital_needed_today,
                "freedom_year": r.freedom_year, "last_year": r.rows[-1].year, "lasts_months": run.months, "left": run.left}

    return {"today": answers(today, now), "test": answers(test, kept), "horizon_years": RUNWAY_YEARS, "monthly_savings_eur": today.monthly_savings}


CRASH = 0.3
NO_EXPENSES = 3000  # a month; the projection's placeholder until there are expenses, as in static/past.js


def scenario(session: Session, cuts: dict[str, float], goal_year: int | None = None, invest: bool = True, until_independent: bool = False,
             volatility: float | None = None, monthly_savings: float | None = None, **assumptions) -> dict:
    """The way to independence with some costs cut (stage -> fraction), next to life as today with the same assumptions.

    invest: what is no longer spent is saved on top. until_independent: the cuts end then, so the capital has to pay today's costs.
    Without expenses there is a placeholder, as in the dashboard."""
    now = expenses.monthly_by_stage(session)
    placeholder = not round(sum(now.values()))
    if placeholder:
        now = {**now, "Need": float(NO_EXPENSES)}
    kept = {stage: cost * (1 - cuts.get(stage, 0.0)) for stage, cost in now.items()}
    today, left_out = _scenario(session, monthly_spend=sum(now.values()), **assumptions)
    saved = today.monthly_savings if monthly_savings is None else monthly_savings
    freed = sum(now.values()) - sum(kept.values())
    test = replace(today, monthly_spend=sum((now if until_independent else kept).values()), monthly_savings=saved + (freed if invest else 0.0))
    if volatility is None:
        volatility = expected_volatility(session)
    plans = {"test": (test, now if until_independent else kept), "today": (today, now)}
    paths = {}
    for name, (s, life) in plans.items():
        steps = {}  # only those that differ from the next one
        if now["Need"] and (now["Want"] or now["Fun"]):
            steps["need"] = life["Need"]
        if now["Want"] and now["Fun"]:
            steps["want"] = life["Need"] + life["Want"]
        steps["all"] = s.monthly_spend
        paths[name] = path(s, volatility, steps)
    last = today.start_year + today.horizon_years
    goal_year = min(max(goal_year or paths["today"].steps["all"]["years"]["50"] or last, today.start_year + 1), last)

    def later(a: Scenario, b: Scenario) -> int | None:
        """Months from b's independence to a's"""
        x, y = independent_after(a), independent_after(b)
        return None if x is None or y is None else round((x - y) * 12)

    def answers(name: str) -> dict:
        s, r, p, t = plans[name][0], simulate(plans[name][0]).to_dict(), paths[name], goal_year - today.start_year
        less = replace(s, monthly_spend=s.monthly_spend if until_independent and name == "test" else max(s.monthly_spend - 100, 0.0), monthly_savings=s.monthly_savings + 100)
        return {**{k: r[k] for k in ("funded_ratio_today", "expense_coverage_today", "monthly_gap_today", "capital_needed_today", "real_net_return")},
                "available_eur": r["rows"][0]["available"], "monthly_savings": round(s.monthly_savings, 2), **asdict(p),
                "lasts_at_goal": p.lasts[t], "stop_saving": can_stop_saving(s, goal_year) if s.monthly_savings else None,
                "hundred_months": later(s, less), "crash_months": later(replace(s, shock=CRASH), replace(s, shock=0.0))}

    return {"scenario": asdict(today), "left_out_eur": round(left_out, 2), "volatility": volatility, "futures": FUTURES, "goal_year": goal_year, "last_year": last,
            "last_age": LAST_AGE, "placeholder": placeholder, "by_stage": {k: {"today": round(v, 2), "test": round(kept[k], 2)} for k, v in now.items()},
            "test": answers("test"), "today": answers("today")}


def net_worth(session: Session) -> float:
    """Everything held, plus cash, minus loans."""
    return sum(r["value_eur"] for r in holdings(session)) + sum(c["balance_eur"] for c in cash(session))


def summary(session: Session) -> dict:
    h = holdings(session)
    total = sum(r["value_eur"] for r in h)
    accounts = cash(session)
    by_class: dict[str, float] = defaultdict(float)
    by_broker: dict[str, float] = defaultdict(float)
    for r in h:
        by_class[r["asset_class"]] += r["value_eur"]
        by_broker[r["broker"]] += r["value_eur"]
    for c in accounts:
        if c["balance_eur"] > 0:  # a loan is a liability, not negative cash
            by_class[AssetClass.CASH.value] += c["balance_eur"]
            by_broker[c["broker"]] += c["balance_eur"]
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
    by_asset: dict[str, float] = defaultdict(float)
    for r in h:
        by_asset[r["name"]] += r["value_eur"]
    name, value = max(by_asset.items(), key=lambda x: x[1], default=("", 0.0))
    everything = total + cash_total(session)  # total assets, before loans
    largest = {"name": name, "weight": round(value / everything, 6)} if value > 0 else None
    return {
        "net_worth_eur": round(total + sum(c["balance_eur"] for c in accounts), 2),
        "assets_eur": round(total, 2),
        "loans_eur": round(-sum(min(c["balance_eur"], 0) for c in accounts), 2),
        "cash_eur": round(cash_total(session), 2),
        "cash_accounts": accounts,
        "by_class": {k: round(v, 2) for k, v in by_class.items()},
        "brokers": brokers,
        "monthly_cost_eur": round(monthly_cost(session), 2),
        "expected_return": average_expected_return(session),
        "largest": largest,
        "history": [
            {"date": s.date.isoformat(), "value": s.value_eur, "invested": s.net_invested_eur}
            for s in session.scalars(select(Snapshot).order_by(Snapshot.date))
        ],
    }


def year_report(session: Session, year: int) -> dict:
    start, end = date(year, 1, 1), date(year, 12, 31)
    txs = list(session.scalars(select(Transaction).where(Transaction.date >= start, Transaction.date <= end)))
    sum_type = lambda *types: sum(t.amount_eur for t in txs if t.type in {x.value for x in types})  # noqa: E731

    from app import tax_cost  # it builds on this module

    realised = tax_cost.realised(session)
    pnl = {t.id: realised[t.id] for t in txs if t.id in realised}
    gains = sum(g for g in pnl.values() if g > 0)
    losses = sum(g for g in pnl.values() if g < 0)
    dividends = sum_type(TxType.DIVIDEND, TxType.INTEREST)
    bank_interest = sum(t.amount_eur for t in txs if tax_cost.is_bank_interest(t))
    withheld = sum(t.tax_withheld_eur for t in txs)
    foreign = sum(t.foreign_tax_eur for t in txs)
    kest = float(settings(session)["kest_rate"])

    # Income from brokers that do not withhold Austrian KESt must be declared (E1kv).
    non_withholding = {b.id for b in session.scalars(select(Broker).where(Broker.withholds_kest.is_(False)))}
    declared = [t for t in txs if t.broker_id in non_withholding and t.type in (TxType.SELL.value, TxType.DIVIDEND.value, TxType.INTEREST.value)]
    # Interest on bank deposits has its own rate, and losses can't be offset against it.
    bank_to_declare = sum(t.amount_eur for t in declared if tax_cost.is_bank_interest(t))
    to_declare = sum(pnl.get(t.id, 0.0) if t.type == TxType.SELL.value else t.amount_eur for t in declared if not tax_cost.is_bank_interest(t))

    snaps = list(session.scalars(select(Snapshot).order_by(Snapshot.date)))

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
            "dividends_eur": round(dividends - bank_interest, 2),
            "bank_interest_eur": round(bank_interest, 2),
            "foreign_withholding_eur": round(foreign, 2),
            "kest_withheld_eur": round(withheld, 2),
            "to_declare_eur": round(to_declare, 2),
            "bank_interest_to_declare_eur": round(bank_to_declare, 2),
            "estimated_split_sales": sum(1 for t in txs if t.tax_estimated),
            "estimated_kest_due_eur": round(max(to_declare, 0) * kest + max(bank_to_declare, 0) * tax_cost.BANK_RATE, 2),
        },
    }
