"""What happened so far, over everything that was ever held: value and money put in over time, gain per year and per asset.

    net worth = value of all assets + known cash accounts
    gain      = value - net payments for assets + distributions + what accounts cost or earned (fees, interest, tax)
    put in    = net worth - gain

So for a broker whose cash account is known, "put in" is what was paid into it. Elsewhere it is what was paid for assets.
Coins that left for, or came from, an unknown place count as taken out or put in at their value on that day.

Days without a stored price, and assets that were sold long ago, are valued by a line between the nearest prices known,
those of the user's own trades included. So values of the past are estimates.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import performance, portfolio
from app.models import Asset, Broker, Transaction, TxType

MONTH = 31


@dataclass
class Rebuilt(performance.Line):
    """A line that has a price for every day, estimated where none is stored."""

    def add(self, day: date, price: float) -> None:
        i = bisect_left(self.days, day)
        if i < len(self.days) and self.days[i] == day:
            return  # the stored price is better than that of a single trade
        self.days.insert(i, day)
        self.prices.insert(i, price)

    def price(self, day: date) -> float | None:
        if day >= self.today and self.asset.price_eur:
            return self.asset.price_eur
        if not self.days:
            return self.asset.price_eur or None
        i = bisect_right(self.days, day)
        if i == 0:
            return self.prices[0]
        if i == len(self.days):
            return self.prices[-1]
        d0, d1 = self.days[i - 1], self.days[i]
        return self.prices[i - 1] + (self.prices[i] - self.prices[i - 1]) * (day - d0).days / (d1 - d0).days


@dataclass
class Flow:
    """Running sums, to look up what had happened until a day."""
    days: list[date] = field(default_factory=list)
    sums: list[float] = field(default_factory=list)

    @classmethod
    def of(cls, events: list[tuple[date, float]]) -> Flow:
        out, total = cls(), 0.0
        for day, amount in sorted(events):
            total += amount
            out.days.append(day)
            out.sums.append(total)
        return out

    def until(self, day: date) -> float:
        i = bisect_right(self.days, day)
        return self.sums[i - 1] if i else 0.0


class Past:
    """Everything that was ever held, ready to be asked for any day."""

    def __init__(self, session: Session, today: date):
        self.today = today
        assets = list(session.scalars(select(Asset)))
        self.lines = [line for line in performance._lines(session, assets, today, Rebuilt).values() if line.moves]
        self.units = {line.asset.id: Flow.of([(m.day, m.units) for m in line.moves]) for line in self.lines}
        self.paid = {line.asset.id: Flow.of([(m.day, m.paid - m.distribution) for m in line.moves]) for line in self.lines}
        self.accounts, self.costs = self._accounts(session)
        self.cash = {b.id: Flow.of(events) for b in session.scalars(select(Broker)) if (events := portfolio.cash_events(session, b))}

    def _accounts(self, session: Session) -> tuple[Flow, dict[str, float]]:
        """What accounts earned and cost outside of any asset."""
        events, by_kind = [], defaultdict(float)
        kinds = {TxType.FEE.value: "fees", TxType.TAX.value: "tax", TxType.INTEREST.value: "interest", TxType.DIVIDEND.value: "interest"}
        for t in session.scalars(select(Transaction)):
            withheld = -t.tax_withheld_eur if t.type == TxType.SELL.value else 0.0
            own = t.amount_eur if t.type in kinds and (t.asset_id is None or t.type in (TxType.FEE.value, TxType.TAX.value)) else 0.0
            if own:
                by_kind[kinds[t.type]] += own
            if withheld:
                by_kind["tax"] += withheld
            if own + withheld:
                events.append((t.date, own + withheld))
        return Flow.of(events), dict(by_kind)

    def value(self, day: date) -> float:
        total = 0.0
        for line in self.lines:
            units = self.units[line.asset.id].until(day)
            if abs(units) > 1e-9:
                total += units * (line.price(day) or 0.0)
        return total

    def gain_of(self, line: performance.Line, day: date) -> float:
        units = self.units[line.asset.id].until(day)
        return (units * (line.price(day) or 0.0) if abs(units) > 1e-9 else 0.0) - self.paid[line.asset.id].until(day)

    def at(self, day: date) -> tuple[float, float]:
        """(net worth, money put in)"""
        gain = sum(self.gain_of(line, day) for line in self.lines) + self.accounts.until(day)
        net = self.value(day) + sum(flow.until(day) for flow in self.cash.values())
        return net, net - gain

    def rate(self, start: date, end: date) -> float | None:
        """Money-weighted growth between two days, as a factor."""
        first, put_in = self.at(start)
        days = sorted({d for line in self.lines for d in self.paid[line.asset.id].days} | {d for f in self.cash.values() for d in f.days}
                      | set(self.accounts.days))
        payments = [((end - start).days, first)] if first > 0 else []
        for day in days:
            if start < day <= end:
                now = self.at(day)[1]
                if abs(now - put_in) > 0.005:
                    payments.append(((end - day).days, now - put_in))
                put_in = now
        return performance.growth(payments, self.at(end)[0], (end - start).days)


def _month_ends(first: date, today: date) -> list[date]:
    out, day = [], date(first.year, first.month, 1)
    while True:
        day = (day + timedelta(days=MONTH)).replace(day=1)
        if day > today:
            return [first - timedelta(days=1), *out, today]
        out.append(day - timedelta(days=1))


def overview(session: Session, today: date | None = None) -> dict:
    today = today or date.today()
    past = Past(session, today)
    if not past.lines:
        return {"since": None}
    first = min(line.moves[0].day for line in past.lines)
    net, put_in = past.at(today)
    points = [(day, *past.at(day)) for day in _month_ends(first, today)]
    years, before = [], first - timedelta(days=1)
    for year in range(first.year, today.year + 1):
        end = min(date(year, 12, 31), today)
        (v0, p0), (v1, p1) = past.at(before), past.at(end)
        factor = past.rate(before, end)
        years.append({"year": year, "gain_eur": round((v1 - p1) - (v0 - p0), 2), "put_in_eur": round(p1 - p0, 2),
                      "return": factor - 1 if factor else None, "end_value_eur": round(v1, 2)})
        before = end
    factor, days = past.rate(first - timedelta(days=1), today), (today - first).days + 1
    everything = {a.symbol: a for a in session.scalars(select(Asset))}
    groups: dict[str, dict] = {}
    for line in past.lines:
        lead = performance.lead(line.asset, everything)
        g = groups.setdefault(lead.symbol, {"symbol": lead.symbol, "name": lead.name or lead.symbol, "gain_eur": 0.0, "held": False})
        g["gain_eur"] += past.gain_of(line, today)
        g["held"] |= abs(past.units[line.asset.id].until(today)) > 1e-9
    return {
        "since": first.isoformat(),
        "net_worth_eur": round(net, 2),
        "put_in_eur": round(put_in, 2),
        "gain_eur": round(net - put_in, 2),
        "return_pa": factor ** (performance.DAYS_PER_YEAR / days) - 1 if factor and days > performance.DAYS_PER_YEAR else None,
        "unlinked_eur": round(sum(abs(m.unlinked) for line in past.lines for m in line.moves), 2),
        "points": [[day.isoformat(), round(v, 2), round(p, 2)] for day, v, p in points],
        "years": years,
        "assets": sorted(({**g, "gain_eur": round(g["gain_eur"], 2)} for g in groups.values()), key=lambda g: -g["gain_eur"]),
        "accounts": {k: round(v, 2) for k, v in past.costs.items()},
    }
