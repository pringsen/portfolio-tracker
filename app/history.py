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

import math
from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import performance, portfolio
from app.models import Asset, AssetClass, Broker, Transaction, TxType

MONTH = 31
NEAR = 7  # a price at most this many days away is good enough for the risk figures
RELIABLE_SHARE = 0.9  # of the value must have such a price
RISK_MONTHS = 12  # fewer monthly returns say too little about risk
MIN_BASE = 1.0  # EUR; a return on less than this means nothing


@dataclass
class Rebuilt(performance.Line):
    """A line that has a price for every day, estimated where none is stored."""
    from_trades: set[date] = field(default_factory=set)

    def add(self, day: date, price: float) -> None:
        i = bisect_left(self.days, day)
        if i < len(self.days) and self.days[i] == day:
            return  # the stored price is better than that of a single trade
        self.days.insert(i, day)
        self.prices.insert(i, price)
        self.from_trades.add(day)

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


    def is_known(self, day: date) -> bool:
        """Whether a stored price is near, so that the price of that day is no guess."""
        if day >= self.today:
            return bool(self.asset.price_eur)
        i = bisect_left(self.days, day - timedelta(days=NEAR))
        while i < len(self.days) and self.days[i] <= day + timedelta(days=NEAR):
            if self.days[i] not in self.from_trades:
                return True
            i += 1
        return False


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
        self._at: dict[date, tuple[float, float]] = {}
        assets = list(session.scalars(select(Asset)))
        self.lines = [line for line in performance._lines(session, assets, today, Rebuilt).values() if line.moves]
        self.units = {line.asset.id: Flow.of([(m.day, m.units) for m in line.moves]) for line in self.lines}
        self.paid = {line.asset.id: Flow.of([(m.day, m.paid - m.distribution) for m in line.moves]) for line in self.lines}
        self.accounts, self.costs = self._accounts(session)
        self.cash = {b.id: Flow.of(events) for b in session.scalars(select(Broker)) if (events := portfolio.cash_events(session, b))}
        self.payment_days = sorted({d for flow in (*self.paid.values(), *self.cash.values(), self.accounts) for d in flow.days})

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
        for b in session.scalars(select(Broker)):
            for day, cost in portfolio.cash_costs(session, b):
                by_kind["fees"] += cost
                events.append((day, cost))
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
        if day not in self._at:
            value = self.value(day)
            gain = value - sum(flow.until(day) for flow in self.paid.values()) + self.accounts.until(day)
            net = value + sum(flow.until(day) for flow in self.cash.values())
            self._at[day] = net, net - gain
        return self._at[day]

    def known_share(self, day: date) -> float:
        """Share of the value of a day that rests on stored prices. Assets without a market, like a flat, are left out."""
        known = total = 0.0
        for line in self.lines:
            if line.asset.shown_class == AssetClass.FIXED.value:
                continue
            value = abs(self.units[line.asset.id].until(day)) * (line.price(day) or 0.0)
            total += value
            if value and line.is_known(day):
                known += value
        return known / total if total else 0.0

    def rate(self, start: date, end: date) -> float | None:
        """Money-weighted growth between two days, as a factor."""
        first, put_in = self.at(start)
        payments = [((end - start).days, first)] if first > 0 else []
        for day in self.payment_days:
            if start < day <= end:
                now = self.at(day)[1]
                if abs(now - put_in) > 0.005:
                    payments.append(((end - day).days, now - put_in))
                put_in = now
        return performance.growth(payments, self.at(end)[0], (end - start).days)


class Index:
    """Time-weighted growth: what one euro became that was there from the first day, whatever was paid in or out later.

    The time is cut at every payment. Money paid in counts from the start of its day, money taken out until the end of it.
    """

    def __init__(self, past: Past, first: date, today: date):
        self.first = first
        day_before = first - timedelta(days=1)
        self.days, self.levels = [day_before], [1.0]
        level, (net, put_in) = 1.0, past.at(day_before)
        for day in sorted({d for d in past.payment_days if first <= d <= today} | set(_month_ends(first, today)[1:])):
            eve = day - timedelta(days=1)
            if eve > self.days[-1]:  # nothing was paid in between
                before = past.at(eve)[0]
                level *= self._factor(net, before)
                net = before
                self._add(eve, level)
            now, put_now = past.at(day)
            paid = put_now - put_in
            level *= self._factor(net + max(paid, 0.0), now + max(-paid, 0.0))
            net, put_in = now, put_now
            self._add(day, level)

    @staticmethod
    def _factor(start: float, end: float) -> float:
        return max(end, 0.0) / start if start >= MIN_BASE else 1.0

    def _add(self, day: date, level: float) -> None:
        self.days.append(day)
        self.levels.append(level)

    def growth(self, start: date, end: date) -> float | None:
        """Return between two days, for which there is a level: ends of months, or days on or before a payment."""
        a, b = self.level(start), self.level(end)
        return b / a - 1 if a > 0 else None

    def between(self, past: Past, start: date, end: date) -> float | None:
        """The same from any day: between two levels nothing was paid, so the value alone tells how far it had come."""
        i = max(bisect_right(self.days, start) - 1, 0)
        level = self.levels[i] * self._factor(past.at(self.days[i])[0], past.at(start)[0])
        return self.level(end) / level - 1 if level > 0 else None

    def level(self, day: date) -> float:
        return self.levels[max(bisect_right(self.days, day) - 1, 0)]


def _pa(growth: float | None, days: int) -> float | None:
    """Per year if it took more than a year. Shorter returns must not be annualised (GIPS 2.A.12)."""
    if growth is None or days <= performance.DAYS_PER_YEAR + 1:
        return growth
    return (1 + growth) ** (performance.DAYS_PER_YEAR / days) - 1


def _risk(past: Past, index: Index, ends: list[date], risk_free: float) -> dict:
    """Volatility, maximum drawdown and Sharpe ratio, from month ends with stored prices only: a line between two trades looks too calm."""
    full = [d for d in ends if (d + timedelta(days=1)).day == 1 and d >= index.first]  # without the month that isn't over
    known: list[date] = []
    for day in reversed(full):
        if past.known_share(day) < RELIABLE_SHARE:
            break
        known.insert(0, day)
    returns = [r for a, b in zip(known, known[1:]) if (r := index.growth(a, b)) is not None]
    out = {"months": len(returns), "months_needed": RISK_MONTHS, "since": known[0].isoformat() if known else None}
    if len(returns) < RISK_MONTHS:
        return out
    mean = sum(returns) / len(returns)
    volatility = math.sqrt(sum((r - mean) ** 2 for r in returns) / (len(returns) - 1) * 12)
    worst, peak, fell = 0.0, known[0], (known[0], known[0])
    for day in [*known[1:], past.today]:
        if index.level(day) > index.level(peak):
            peak = day
        elif (fall := index.level(day) / index.level(peak) - 1) < worst:
            worst, fell = fall, (peak, day)
    return {**out, "volatility": volatility, "max_drawdown": worst, "drawdown_from": fell[0].isoformat(), "drawdown_to": fell[1].isoformat(),
            "risk_free_rate": risk_free, "sharpe": (mean * 12 - risk_free) / volatility if volatility > 1e-9 else None}


def _periods(past: Past, index: Index, first: date, today: date, reliable: str | None) -> list[dict]:
    """Both returns over the usual periods, as far as the history goes back."""
    three = date(today.year - 3, today.month, min(today.day, 28))
    starts = {**{p: performance.start_of(p, today) for p in ("1m", "3m", "ytd", "1y")}, "3y": three, "all": first - timedelta(days=1)}
    out = []
    for period, start in starts.items():
        if start < first and period != "all":
            continue
        days = (today - start).days
        factor = past.rate(start, today)
        out.append({"period": period, "from": start.isoformat(), "annualised": days > performance.DAYS_PER_YEAR + 1,
                    "time_weighted": _pa(index.between(past, start, today), days), "money_weighted": _pa(factor - 1 if factor else None, days),
                    "estimated": reliable is None or start < date.fromisoformat(reliable)})
    return out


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
    ends = _month_ends(first, today)
    points = [(day, *past.at(day)) for day in ends]
    index = Index(past, first, today)
    years, before = [], first - timedelta(days=1)
    for year in range(first.year, today.year + 1):
        end = min(date(year, 12, 31), today)
        (v0, p0), (v1, p1) = past.at(before), past.at(end)
        factor = past.rate(before, end)
        years.append({"year": year, "gain_eur": round((v1 - p1) - (v0 - p0), 2), "put_in_eur": round(p1 - p0, 2),
                      "return": factor - 1 if factor else None, "time_weighted": index.growth(before, end), "end_value_eur": round(v1, 2)})
        before = end
    factor, days = past.rate(first - timedelta(days=1), today), (today - first).days + 1
    everything = {a.symbol: a for a in session.scalars(select(Asset))}
    groups: dict[str, dict] = {}
    year_start = date(today.year - 1, 12, 31)
    for line in past.lines:
        lead = performance.lead(line.asset, everything)
        g = groups.setdefault(lead.symbol, {"symbol": lead.symbol, "name": lead.name or lead.symbol, "gain_eur": 0.0, "held": False})
        g["gain_eur"] += past.gain_of(line, today)
        g["ytd_eur"] = g.get("ytd_eur", 0.0) + past.gain_of(line, today) - past.gain_of(line, year_start)
        g["held"] |= abs(past.units[line.asset.id].until(today)) > 1e-9
    risk = _risk(past, index, ends, float(portfolio.settings(session)["risk_free_rate"]))
    monthly: dict[str, list[float | None]] = {}
    for a, b in zip(ends, ends[1:]):
        monthly.setdefault(str(b.year), [None] * 12)[b.month - 1] = index.growth(a, b)
    return {
        "since": first.isoformat(),
        "net_worth_eur": round(net, 2),
        "put_in_eur": round(put_in, 2),
        "gain_eur": round(net - put_in, 2),
        "periods": _periods(past, index, first, today, risk["since"]),
        "risk": risk,
        "monthly": monthly,
        "return_pa": factor ** (performance.DAYS_PER_YEAR / days) - 1 if factor and days > performance.DAYS_PER_YEAR else None,
        "unlinked_eur": round(sum(abs(m.unlinked) for line in past.lines for m in line.moves), 2),
        "points": [[day.isoformat(), round(v, 2), round(p, 2)] for day, v, p in points],
        "years": years,
        "assets": sorted(({**g, "gain_eur": round(g["gain_eur"], 2), "ytd_eur": round(g["ytd_eur"], 2)} for g in groups.values()), key=lambda g: -g["gain_eur"]),
        "accounts": {k: round(v, 2) for k, v in past.costs.items()},
        "accounts_ytd_eur": round(past.accounts.until(today) - past.accounts.until(year_start), 2),
    }
