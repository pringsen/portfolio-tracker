"""The numbers for the Austrian tax return on income from capital (form E 1kv), per year, field and broker.

Every sale, payment and tax booking goes to the field of the form it belongs to. Most fields exist twice: for income of
which a bank in Austria withheld the tax (KESt), and for income without it. What the user enters from a broker's tax report
(Steuerreporting) replaces what the app worked out for that broker.

- KESt booked on a fund without a payment is tax on deemed distributions (ausschuettungsgleiche Ertraege). The files only have
  the tax, so the income is worked back from it. Brokers offset losses of the same year first, those are added back.
- Payments of a broker that withholds KESt without saying how much are net. Their taxed part is reported as missing. The KESt
  the broker withheld in the whole year, which it shows on its tax page, is enough to work it out.
- Losses lower gains and distributions of the same year at the 27.5 % rate, but not interest on bank deposits (25 %).

The field numbers are those of the forms for 2024 and 2025. This is an estimate to prepare the return, not tax advice.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import portfolio, tax_cost
from app.models import Asset, AssetClass, Broker, TaxReport, TaxYear, Thing, Transaction, TxType

# (field if KESt was withheld, field if not)
DEPOSITS, DIVIDENDS, GAINS, LOSSES = ("860", "861"), ("862", "863"), ("981", "994"), ("891", "892")
DERIVATIVE_GAINS, DERIVATIVE_LOSSES = ("982", "995"), ("895", "896")
DISTRIBUTIONS, DEEMED = ("897", "898"), ("936", "937")
COIN_INCOME, COIN_GAINS, COIN_LOSSES = ("171", "172"), ("173", "174"), ("175", "176")
FOREIGN_TAX = ("984", "998")
KEST = "899"
_NAMES = [  # in the order of the form
    (DEPOSITS, "Interest on bank deposits"), (DIVIDENDS, "Dividends and bond interest"), (GAINS, "Gains on shares and funds"),
    (LOSSES, "Losses on shares and funds"), (DERIVATIVE_GAINS, "Gains on derivatives"), (DERIVATIVE_LOSSES, "Losses on derivatives"),
    (DISTRIBUTIONS, "Fund distributions"), (DEEMED, "Deemed distributions"), (COIN_INCOME, "Income from crypto"),
    (COIN_GAINS, "Gains on crypto"), (COIN_LOSSES, "Losses on crypto"), ((KEST,), "KESt withheld"), (FOREIGN_TAX, "Creditable foreign tax"),
]
FIELDS = {number: name + (", no KESt withheld" if len(pair) == 2 and number == pair[1] else "") for pair, name in _NAMES for number in pair}
LOSS_FIELDS = {*LOSSES, *DERIVATIVE_LOSSES, *COIN_LOSSES}
NOT_INCOME = {KEST, *FOREIGN_TAX}
WITHOUT_KEST = {pair[1] for pair, _ in _NAMES if len(pair) == 2} - set(FOREIGN_TAX)
MUST_DECLARE = 22.0  # EUR a year: income without KESt above this has to be declared
FOREIGN_TAX_LIMIT = 0.15  # what tax treaties usually let the other country keep of a dividend
FIRST_YEAR = 2022  # gains on coins have been taxed this way since then
FIRST_REPORTS = 2025  # brokers have to provide the tax report on request for income from this year on
YEARS_TO_FILE = 5  # a voluntary return

SHARE, FUND, DERIVATIVE = "SHARE", "FUND", "DERIVATIVE"  # Asset.tax_kind
KINDS = (SHARE, FUND, DERIVATIVE)
_DERIVATIVE = re.compile(r"\b(ET[CPN]|ZERT\w*|CERT\w*|WIKIFOLIO|WARRANTS?|TURBO|OPTIONSSCHEIN\w*)\b|\bO\.?E\.?Z\b", re.IGNORECASE)
_FUND = re.compile(r"\b(UCITS|ETF|FUNDS?|FONDS|SICAV|ISHARES|IS|VANGUARD|VANG\w*|XTRACKERS|XTR|AMUNDI|LYXOR|SPDR|INVESCO|WISDOMTREE|HSBC ETFS?|UBS ETF|VANECK)\b", re.IGNORECASE)


class Invalid(ValueError):
    """Shown to the user."""


def kind(asset: Asset) -> str:
    """How a security is taxed: what the user chose, or a guess from its name and ISIN."""
    if asset.tax_kind:
        return asset.tax_kind
    # A security filed under crypto or metals is a certificate on them
    if (asset.shown_class in (AssetClass.CRYPTO.value, AssetClass.METALS.value) or _DERIVATIVE.search(asset.name or "")
            or asset.symbol.startswith("DE000LS9")):  # wikifolio
        return DERIVATIVE
    return FUND if _FUND.search(asset.name or "") or re.match(r"(IE|LU)[0-9A-Z]{10}$", asset.symbol) else SHARE


def _items(session: Session, year: int, coins: tax_cost.Coins) -> tuple[dict[int, dict[str, list[dict]]], int]:
    """What belongs in each field, by broker, and how many sales have no known gain. `amount_eur` is None if it isn't known."""
    out: dict[int, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    rate = float(portfolio.settings(session)["kest_rate"])
    gains = tax_cost.realised(session, coins)
    own_things = set(session.scalars(select(Thing.asset_id)))
    pots: dict[int, float] = defaultdict(float)  # securities of a broker: gains and income less losses so far. Coins have a pot of their own
    unknown = 0
    txs = session.scalars(select(Transaction).where(Transaction.date >= date(year, 1, 1), Transaction.date <= date(year, 12, 31)))
    # Tax first: within a day, a sale can't have been offset yet. As in app.settlement
    for t in sorted(txs, key=lambda t: (t.date, t.type != TxType.TAX.value, t.id)):
        if t.asset_id in own_things:
            continue
        a, withheld = t.asset, t.tax_withheld_eur
        side = 0 if t.broker.withholds_kest or withheld else 1
        coin = a is not None and tax_cost.is_coin(a)

        def add(field: str, amount: float | None, what: str, **more) -> None:
            out[t.broker_id][field].append({
                "date": t.date.isoformat(), "what": what, "amount_eur": None if amount is None else round(amount, 2),
                "symbol": a.symbol if a else None, "name": (a.name or a.symbol) if a else t.broker.name, **more})

        if t.type == TxType.SELL.value and t.amount_eur:
            if t.id not in gains or coin and t.id not in coins.sales:
                unknown += not coin and a is not None and a.asset_class not in tax_cost.UNTAXED
                continue  # a swap of coins, or nobody knows
            gain = gains[t.id]
            up, down = (COIN_GAINS, COIN_LOSSES) if coin else (DERIVATIVE_GAINS, DERIVATIVE_LOSSES) if kind(a) == DERIVATIVE else (GAINS, LOSSES)
            # Coins: after the order fee, and without Altbestand
            taxed = gain + coins.sales[t.id].tax_cost if coin else t.amount_eur
            if round(gain, 2):
                add((up if gain > 0 else down)[side], abs(gain), "sale", taxed=bool(withheld or t.tax_estimated), quantity=t.quantity, received_eur=round(taxed, 2), cost_eur=round(taxed - gain, 2))
            if not coin:
                pots[t.broker_id] += gain
        elif t.type in (TxType.DIVIDEND.value, TxType.INTEREST.value) and t.amount_eur > 0:
            bank = tax_cost.is_bank_interest(t)
            fields = DEPOSITS if bank else COIN_INCOME if coin else DISTRIBUTIONS if a is not None and kind(a) == FUND else DIVIDENDS
            if side == 0 and not withheld:  # booked after tax
                if not bank:  # that is settled: its tax is final and losses can't be offset against it
                    add(fields[0], None, "payment", net_eur=round(t.amount_eur, 2))
            else:
                add(fields[side], t.amount_eur, "payment")
                if not coin and not bank:
                    pots[t.broker_id] += t.amount_eur
            if t.foreign_tax_eur > 0:
                add(FOREIGN_TAX[side], min(t.foreign_tax_eur, t.amount_eur * FOREIGN_TAX_LIMIT), "foreign tax", paid_eur=round(t.foreign_tax_eur, 2))
        elif t.type == TxType.TAX.value and a is not None and not coin and withheld > 0:
            offset = max(-pots[t.broker_id], 0.0)
            income = withheld / rate + offset
            add(DEEMED[0], income, "tax booking", tax_eur=round(withheld, 2), offset_eur=round(offset, 2))
            pots[t.broker_id] += income
        if withheld:
            add(KEST, withheld, t.type.lower())
    return out, unknown


def _sum(items: list[dict]) -> float | None:
    """None if nothing of it is known."""
    known = [i["amount_eur"] for i in items if i["amount_eur"] is not None]
    return round(sum(known), 2) if known else None


def _by_hand(figures: dict[str, float], items: dict[str, list[dict]], rate: float) -> tuple[dict[str, float], set[str]]:
    """What the user entered for single fields, and the fields that follow from it.

    Only part of a fund's payment may be taxed, so its amount before tax is not enough. But tax and taxed part tell each other:
    a broker withholds the rate on gains and income less losses of the year, and the bookings the app knows explain the rest.
    """
    out, derived = dict(figures), set()
    waiting = [f for f in (DIVIDENDS[0], DISTRIBUTIONS[0]) if any(i["amount_eur"] is None for i in items.get(f, []))]
    if not waiting:
        return out, derived
    known = lambda f: _sum(items.get(f, [])) or 0.0  # noqa: E731
    # Income less losses in the broker's pot for securities, without the payments. Losses that are left there come first
    pot = sum((-1 if f in LOSS_FIELDS else 1) * known(f) for f in (DIVIDENDS[0], GAINS[0], LOSSES[0], DERIVATIVE_GAINS[0], DERIVATIVE_LOSSES[0], DISTRIBUTIONS[0], DEEMED[0]))
    left = max(-pot, 0.0)
    entered = [f for f in waiting if f in figures]
    if KEST not in figures and entered:
        income = sum(figures[f] - known(f) for f in entered)
        out[KEST] = round(known(KEST) + max(income - left, 0.0) * rate, 2)
        derived.add(KEST)
    elif KEST in figures and len(waiting) == 1 and not entered:
        tax = figures[KEST] - known(KEST)
        if tax > 0:
            out[waiting[0]] = round(known(waiting[0]) + tax / rate + left, 2)
            derived.add(waiting[0])
    return out, derived


def _totals(values: dict[str, float], rate: float) -> dict:
    """Tax on the figures of the form. `balance_eur` is what is left to pay, or comes back if it is negative."""
    get = lambda pair: sum(values.get(f, 0.0) for f in pair)  # noqa: E731
    bank = get(DEPOSITS)
    base = sum(-v if f in LOSS_FIELDS else v for f, v in values.items() if f not in NOT_INCOME and f not in DEPOSITS)
    tax = max(base, 0.0) * rate
    foreign = min(get(FOREIGN_TAX), tax)
    withheld = values.get(KEST, 0.0)
    return {
        "gains_eur": round(get(GAINS) + get(DERIVATIVE_GAINS) + get(COIN_GAINS), 2),
        "losses_eur": round(-get(LOSSES) - get(DERIVATIVE_LOSSES) - get(COIN_LOSSES), 2),
        "income_eur": round(get(DIVIDENDS) + get(DISTRIBUTIONS) + get(COIN_INCOME), 2),
        "deemed_eur": round(get(DEEMED), 2),
        "bank_interest_eur": round(bank, 2),
        "result_eur": round(base, 2),  # at the 27.5 % rate, before the floor at zero
        "taxable_eur": round(max(base, 0.0) + bank, 2),
        "tax_eur": round(tax + bank * tax_cost.BANK_RATE, 2),
        "foreign_credit_eur": round(foreign, 2),
        "withheld_eur": round(withheld, 2),
        "balance_eur": round(tax + bank * tax_cost.BANK_RATE - foreign - withheld, 2),
    }


def _year(session: Session, year: int) -> TaxYear | None:
    return session.scalar(select(TaxYear).where(TaxYear.year == year))


def _report(session: Session, year: int, broker_id: int) -> TaxReport | None:
    return session.scalar(select(TaxReport).where(TaxReport.year == year, TaxReport.broker_id == broker_id))


def years(session: Session, today: date) -> list[int]:
    """Years that can still be filed, newest first."""
    first = session.scalar(select(func.min(Transaction.date)))
    start = max(first.year if first else today.year, today.year - YEARS_TO_FILE, FIRST_YEAR)
    return list(range(today.year, min(start, today.year) - 1, -1))


def overview(session: Session, year: int, today: date | None = None, coins: tax_cost.Coins | None = None) -> dict:
    today = today or date.today()
    coins = coins or tax_cost.replay(session)
    rate = float(portfolio.settings(session)["kest_rate"])
    items, unknown_gains = _items(session, year, coins)
    reports = {r.broker_id: r for r in session.scalars(select(TaxReport).where(TaxReport.year == year))}
    answers = _year(session, year)
    brokers, still_open, cells = [], [], defaultdict(list)
    for b in session.scalars(select(Broker).order_by(Broker.id)):
        own, report = items.get(b.id, {}), reports.get(b.id)
        if not own and not report:
            continue
        entered = json.loads(report.figures) if report else {}
        complete = bool(report and report.complete)
        single, derived = ({}, set()) if complete else _by_hand(entered, own, rate)
        final = entered if complete else {**{f: _sum(rows) for f, rows in own.items()}, **single}
        brokers.append({"id": b.id, "name": b.name, "withholds_kest": b.withholds_kest,
                        "report": {"complete": complete, "figures": entered, "on": report.updated_on.isoformat()} if report else None})
        missing = {f: [i for i in rows if i["amount_eur"] is None] for f, rows in own.items() if f not in entered and f not in derived}
        # Gains at a broker that withholds KESt, but nothing says how much
        no_tax = (not complete and KEST not in final and any(not i["taxed"] for pair in (GAINS, DERIVATIVE_GAINS, COIN_GAINS) for i in own.get(pair[0], [])))
        for field in FIELDS:
            absent = not complete and bool(missing.get(field)) or (field == KEST and no_tax)
            if field in own or field in final or absent:
                cells[field].append({"broker_id": b.id, "app_eur": _sum(own.get(field, [])), "by_hand": not complete and field in entered, "derived": field in derived,
                                     "report_eur": final.get(field, 0.0) if complete else None, "missing": absent, "final_eur": final.get(field, 0.0 if complete else None)})
            if field != KEST and not complete and missing.get(field):
                still_open.append({"kind": "payment", "broker_id": b.id, "broker": b.name, "field": field, "count": len(missing[field]),
                                   "net_eur": round(sum(i["net_eur"] for i in missing[field]), 2)})
        if no_tax:
            still_open.append({"kind": "kest", "broker_id": b.id, "broker": b.name, "field": KEST})
    names = {b["id"]: b["name"] for b in brokers}
    fields, values = [], {}
    for field, name in FIELDS.items():
        rows = cells.get(field, [])
        known = [c["final_eur"] for c in rows if c["final_eur"] is not None]
        if not any(known) and not any(c["missing"] or c["app_eur"] for c in rows):
            continue
        values[field] = round(sum(known), 2)
        fields.append({
            "field": field, "name": name, "enter_eur": values[field] if known else None, "open": any(c["missing"] for c in rows), "brokers": rows,
            "items": sorted(({"broker": names[b_id], **i} for b_id in names for i in items.get(b_id, {}).get(field, [])), key=lambda i: i["date"])})
    if unknown_gains:
        still_open.append({"kind": "gain", "count": unknown_gains})
    worth = [t for t in session.scalars(select(Transaction).where(Transaction.id.in_(coins.unknown))) if coins.unknown[t.id] * t.asset.price_eur >= 50]
    noted = {n["id"] for n in tax_cost._open(session, coins)["arrived"] if n["note"]} if worth else set()
    if n := sum(t.id not in noted for t in worth):
        still_open.append({"kind": "coins", "count": n})
    if answers and answers.sold_elsewhere:
        still_open.append({"kind": "elsewhere"})
    if answers and answers.family_allowance:
        still_open.append({"kind": "family"})
    without = sum(v for f, v in values.items() if f in WITHOUT_KEST and f not in LOSS_FIELDS)
    must_file = without > MUST_DECLARE
    kinds = {a.symbol: kind(a) for a in session.scalars(select(Asset).where(Asset.symbol.in_({i["symbol"] for f in fields for i in f["items"] if i["symbol"]})))
             if not tax_cost.is_coin(a)}
    return {
        "year": year, "years": years(session, today), "rate": rate, "over": today.year > year,
        "fields": fields, "brokers": brokers, "kinds": kinds, "open": still_open, "totals": _totals(values, rate),
        "must_file": must_file,  # income without KESt has to be declared
        "file_by": (date(year + 1, 6, 30) if must_file else date(year + YEARS_TO_FILE, 12, 31)).isoformat(),
        "reports_by": date(year + 1, 3, 31).isoformat() if year >= FIRST_REPORTS else None,
        "answers": {"sold_elsewhere": answers.sold_elsewhere if answers else None, "family_allowance": answers.family_allowance if answers else None},
        "filed_on": answers.filed_on.isoformat() if answers and answers.filed_on else None,
        "names": FIELDS, "loss_fields": sorted(LOSS_FIELDS),
    }


# ---- What the user enters. None of these commit. ----

def set_answers(session: Session, year: int, values: dict) -> None:
    """`values` may have sold_elsewhere, family_allowance and filed_on."""
    row = _year(session, year)
    if row is None:
        row = TaxYear(year=year)
        session.add(row)
    for key, value in values.items():
        setattr(row, key, value)


def set_report(session: Session, year: int, broker: Broker, figures: dict[str, float], complete: bool, today: date | None = None) -> None:
    """A broker's tax report (`complete`: fields that are left out are zero), or single figures that only replace those of the app."""
    if unknown := set(figures) - set(FIELDS):
        raise Invalid(f"The form has no field {', '.join(sorted(unknown))}.")
    if not figures:
        raise Invalid("Enter at least one amount.")
    clean = {f: round(abs(v) if f in LOSS_FIELDS else v, 2) for f, v in figures.items()}  # the form wants losses without a minus
    row = _report(session, year, broker.id)
    if row is None:
        row = TaxReport(year=year, broker_id=broker.id)
        session.add(row)
    elif row.complete and not complete:
        raise Invalid(f"The tax report of {broker.name} is already in. Change it there.")
    elif not complete:
        clean = {**json.loads(row.figures), **clean}
    row.figures, row.complete, row.updated_on = json.dumps(clean), complete, today or date.today()


def remove_report(session: Session, year: int, broker: Broker) -> None:
    if row := _report(session, year, broker.id):
        session.delete(row)


def forget(session: Session, broker: Broker) -> None:
    """The broker is being deleted."""
    for row in session.scalars(select(TaxReport).where(TaxReport.broker_id == broker.id)):
        session.delete(row)
