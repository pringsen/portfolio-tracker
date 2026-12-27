"""What selling before the end of the year would do to this year's tax on income from capital (Austria).

Losses lower the tax on gains and income of the same calendar year, whichever broker they are from, and expire after that
(section 27 (8) EStG). So as long as there is something to tax, taking a loss saves tax. The other way round, if losses are left,
that much gain can be taken without tax.

- The figures of the year are those of the tax return, see app.tax_return, and the cost of each position is its tax basis,
  see app.tax_cost.
- Coins bought until February 2021 leave an account first and don't count. Only what is sold on top of them does.
- Order fees are left out. This is an estimate, not tax advice.
"""
from __future__ import annotations

import math
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import portfolio, tax_cost, tax_return
from app.models import Asset, Broker, Wallet

LOSSES, GAINS = "LOSSES", "GAINS"
SMALLEST = 1.0  # EUR. Anything below isn't worth a sale
SETTLEMENT_DAYS = 2  # trading days until a sale of securities is settled


def settled_by(year: int) -> date:
    """The last weekday on which a sale of securities is still settled in that year, bank holidays aside."""
    day, left = date(year, 12, 31), SETTLEMENT_DAYS
    while day.weekday() > 4:
        day -= timedelta(days=1)
    while left:
        day -= timedelta(days=1)
        left -= day.weekday() < 5
    return day


def tax(result: float, rate: float, foreign: float) -> float:
    """On the result of the year, after the credit for foreign tax. As in app.tax_return, without interest on bank deposits."""
    due = max(result, 0.0) * rate
    return due - min(foreign, due)


def _candidates(session: Session, mode: str, coins: tax_cost.Coins, today: date) -> list[dict]:
    priced = {(h["broker"], h["symbol"]): h["price_date"] for h in portfolio.holdings(session)}
    assets = {a.symbol: a for a in session.scalars(select(Asset))}
    brokers = {b.name: b.id for b in session.scalars(select(Broker))}
    wallets = set(session.scalars(select(Wallet.broker_id)))
    rows = []
    for p in tax_cost.positions(session, coins, today):
        gain, value = p["taxable_gain_eur"], p["value_eur"]
        if (gain > -SMALLEST if mode == LOSSES else gain < SMALLEST) or value <= 0:
            continue
        free = value * min(sum(lot["quantity"] for lot in p["lots"] if lot["tax_free"]) / p["quantity"], 1.0)
        if value - free < 0.01:
            continue
        rows.append({
            "broker": p["broker"], "symbol": p["symbol"], "name": p["name"], "value_eur": value, "gain_eur": gain,
            "tax_free_first_eur": round(free, 2),  # this much of a sale changes nothing
            "gain_per_eur": gain / (value - free),  # of every euro sold after that
            "coin": tax_cost.is_coin(assets[p["symbol"]]), "wallet": brokers[p["broker"]] in wallets,
            "cost_assumed": any(lot["source"] == tax_cost.ASSUMED for lot in p["lots"] if not lot["tax_free"]),
            "price_date": priced[p["broker"], p["symbol"]],
        })
    return sorted(rows, key=lambda r: -abs(r["gain_eur"]))


def overview(session: Session, today: date | None = None) -> dict:
    today = today or date.today()
    coins = tax_cost.replay(session)
    form = tax_return.overview(session, today.year, today, coins)
    rate, result = form["rate"], form["totals"]["result_eur"]
    foreign = sum(f["enter_eur"] or 0.0 for f in form["fields"] if f["field"] in tax_return.FOREIGN_TAX)
    mode = GAINS if result < 0 else LOSSES
    # Loss that still saves tax: foreign tax is credited, not paid back. Or gain that stays free of tax
    useful = max(-result if mode == GAINS else result - (foreign / rate if rate else 0.0), 0.0)
    rows = _candidates(session, mode, coins, today) if useful >= SMALLEST and rate else []
    left = useful
    for r in rows:  # the fewest sales that use all of it
        needed = r["tax_free_first_eur"] + left / abs(r["gain_per_eur"]) if left >= SMALLEST else 0.0
        r["sell_eur"] = min(math.ceil(needed), r["value_eur"])
        left -= min(left, abs(r["gain_eur"])) if needed else 0.0
    used = useful - left if rows else 0.0
    after = result + used * (1 if mode == GAINS else -1)
    return {
        "year": today.year, "mode": mode, "rate": rate, "result_eur": result, "foreign_tax_eur": round(foreign, 2), "useful_eur": round(useful, 2),
        "tax_eur": round(tax(result, rate, foreign), 2),
        # Now, or with gains: what the same sales would cost in a year without losses
        "can_save_eur": round(used * rate if mode == GAINS else tax(result, rate, foreign) - tax(after, rate, foreign), 2),
        "positions": rows,
        "sell_by": date(today.year, 12, 31).isoformat(), "settled_by": settled_by(today.year).isoformat(),
        "open": [o["kind"] for o in form["open"] if o["kind"] != "family"],
        "filed": form["filed_on"] is not None,
    }
