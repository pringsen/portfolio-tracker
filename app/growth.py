"""How much an asset grew a year (CAGR) over fixed periods, and the return the user expects from it in the projection.

    growth a year = (price today / price then) ^ (1 / years) x (1 + payouts a year) - 1

An asset's payouts (distributions of a fund, dividends) aren't in its price, so they are added: each one as a share of the price
of that day, as an average per year in which the asset was held. The app only knows the payouts the user received.

The user chooses a period per asset, so that the expected return moves with new prices, or enters a number. Assets that are shown
under another one (Asset.part_of, for example a Bitcoin ETP under Bitcoin) share its history and its choice.
"""
from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from datetime import date, timedelta
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import performance, portfolio, price_choice
from app.db import once
from app.models import Asset, Broker, PriceDay, Transaction, TxType

PERIODS = {1: 365, 3: 1096, 5: 1826, 10: 3652}  # years: days
LOWEST, HIGHEST = -0.5, 1.0  # what can be expected a year; the past can be outside of it
SETTLE = timedelta(days=31)  # a payout belongs to the units of some days before, which may be sold by then
SMALL_EUR = 1.0  # assets worth less don't matter for the projection


class Invalid(ValueError):
    """A choice that can't be saved."""


class History(NamedTuple):
    days: list[date]
    prices: list[float]
    units: list[tuple[date, float]]  # held from this day on
    payouts: list[tuple[date, float]]  # before tax

    def price(self, day: date) -> float | None:
        i = bisect_right(self.days, day) - 1
        return self.prices[i] if i >= 0 and day - self.days[i] <= performance.MAX_PRICE_AGE else None

    def held(self, day: date) -> float:
        i = bisect_right(self.units, day, key=lambda u: u[0]) - 1
        return self.units[i][1] if i >= 0 else 0.0

    def payout_rate(self, start: date, today: date) -> float:
        """What was paid out a year, as a share of the price. A first year that isn't over counts as a whole one."""
        paid = 0.0
        for day, amount in self.payouts:
            price = self.price(day)
            units = max([self.held(day), self.held(day - SETTLE)] + [u for d, u in self.units if day - SETTLE < d <= day])
            if day > start and price and units > 1e-9:
                paid += amount / units / price
        steps = [start, *(d for d, _ in self.units if start < d < today), today]
        days = sum((b - a).days for a, b in zip(steps, steps[1:]) if self.held(a) > 1e-9)
        return paid / max(days / performance.DAYS_PER_YEAR, 1.0)


def _histories(session: Session, assets: list[Asset]) -> dict[int, History]:
    out = {a.id: History([], [], [], []) for a in assets}
    for asset_id, day, price in session.execute(
            select(PriceDay.asset_id, PriceDay.date, PriceDay.price_eur).where(PriceDay.asset_id.in_(out)).order_by(PriceDay.date)):
        out[asset_id].days.append(day)
        out[asset_id].prices.append(price)
    total: dict[int, float] = defaultdict(float)
    for t in portfolio._position_changes(session):
        if t.asset_id in out and t.type != TxType.REBOOKING.value:
            total[t.asset_id] += t.quantity if t.type == TxType.BUY.value else -t.quantity
            out[t.asset_id].units.append((t.date, total[t.asset_id]))
    # A broker that withholds tax but doesn't say how much has booked the amount after tax.
    rate = float(portfolio.settings(session)["kest_rate"])
    income = select(Transaction, Broker.withholds_kest).join(Broker, Broker.id == Transaction.broker_id).where(
        Transaction.asset_id.in_(out), Transaction.type.in_([TxType.DIVIDEND.value, TxType.INTEREST.value])).order_by(Transaction.date)
    for t, withholds in session.execute(income):
        out[t.asset_id].payouts.append((t.date, t.amount_eur / (1 - rate) if withholds and not t.tax_withheld_eur else t.amount_eur))
    return out


def _growth(asset: Asset, history: History, today: date) -> dict[int, dict]:
    """By period, as far as the prices go back: the growth a year, and how much of it are payouts."""
    out = {}
    if asset.price_source == price_choice.PLAN or not asset.price_eur > 0:
        return out  # its value follows a schedule
    for years, days in PERIODS.items():
        start = today - timedelta(days=days)
        before = history.price(start)
        if before:
            paid = history.payout_rate(start, today)
            out[years] = {"rate": round((asset.price_eur / before) ** (1 / years) * (1 + paid) - 1, 6), "payouts": round(paid, 6)}
    return out


def _find(session: Session) -> list[dict]:
    """Each asset of the plan that is held, with what is shown under it, the most valuable first."""
    today = date.today()
    cfg = portfolio.settings(session)
    skip = portfolio._left_out(session)
    value: dict[str, float] = defaultdict(float)
    for r in portfolio.holdings(session):
        if r["symbol"] not in skip:
            value[r["symbol"]] += r["value_eur"]
    everything = {a.symbol: a for a in session.scalars(select(Asset))}
    groups: dict[str, list[Asset]] = defaultdict(list)
    for symbol in value:
        a = everything[symbol]
        groups[performance.lead(a, everything).symbol].append(a)
    leads = {s: everything[s] for s in groups}
    histories = _histories(session, list({a.id: a for a in [*leads.values(), *(m for g in groups.values() for m in g)]}.values()))
    out = []
    for symbol, members in groups.items():
        first = leads[symbol]
        past: dict[int, dict] = {}
        for a in [first, *sorted((m for m in members if m is not first), key=lambda m: -value[m.symbol])]:
            past = {**_growth(a, histories[a.id], today), **past}  # the one it is shown under counts first
        used = {}
        for a in members:
            found = past.get(a.return_years)
            used[a.symbol] = min(max(found["rate"], LOWEST), HIGHEST) if found else portfolio.general_return(cfg, a) if a.own_return is None else a.own_return
        worth = sum(value[a.symbol] for a in members)
        chosen = {(a.return_years if a.return_years in past else None, a.own_return) for a in members}
        years, own = chosen.pop() if len(chosen) == 1 else (None, None)
        out.append({
            "symbol": symbol, "name": first.name or symbol, "value_eur": round(worth, 2), "members": [a.symbol for a in members],
            "used": used, "years": years, "own": own if years is None else None, "mixed": len(set(used.values())) > 1,
            "rate": round(sum(value[a.symbol] * used[a.symbol] for a in members) / worth, 6) if worth > 0 else portfolio.general_return(cfg, first),
            "general": portfolio.general_return(cfg, first),
            "past": past, "market": any(a.price_source != price_choice.PLAN for a in [first, *members]),
        })
    return sorted(out, key=lambda a: (-a["value_eur"], a["symbol"]))


def _all(session: Session) -> list[dict]:
    return once(session, "growth", lambda: _find(session))


def expected(session: Session) -> dict[str, float]:
    """What each asset of the plan is expected to return a year, by symbol."""
    assets = list(session.scalars(select(Asset)))
    if all(a.return_years is None for a in assets):  # no need to look at the past
        cfg, skip = portfolio.settings(session), portfolio._left_out(session)
        return {a.symbol: portfolio.general_return(cfg, a) if a.own_return is None else a.own_return for a in assets if a.symbol not in skip}
    return {symbol: rate for a in _all(session) for symbol, rate in a["used"].items()}


def overview(session: Session) -> dict:
    """For the page: what each asset brought a year, what is chosen, and what that makes for all of them."""
    cfg = portfolio.settings(session)
    return {
        "general": float(cfg["expected_return"]), "average": portfolio.average_expected_return(session), "periods": list(PERIODS),
        "cash": {"value_eur": round(portfolio.cash_total(session), 2), "rate": float(cfg["cash_return"])},
        "assets": [{k: v for k, v in a.items() if k not in ("used", "members")} for a in _all(session) if a["value_eur"] >= SMALL_EUR],
    }


def choose(session: Session, choices: dict[str, tuple[int | None, float | None]]) -> None:
    """Set a period, or a return a year, or neither (then the one in the settings counts), by symbol. Checks all first. Doesn't commit."""
    there = {a["symbol"]: a for a in _all(session)}
    for symbol, (years, rate) in choices.items():
        if symbol not in there:
            raise Invalid(f"{symbol} is not part of the projection.")
        if years is not None and years not in there[symbol]["past"]:
            raise Invalid(f"There are no prices of {there[symbol]['name']} from {years} years ago.")
        if rate is not None and not LOWEST <= rate <= HIGHEST:
            raise Invalid("The expected return must be between -50% and 100%.")
    members = {m: choices[s] for s in choices for m in there[s]["members"]}
    for a in session.scalars(select(Asset).where(Asset.symbol.in_(members))):
        a.return_years, rate = members[a.symbol]
        a.own_return = rate if a.return_years is None else None
