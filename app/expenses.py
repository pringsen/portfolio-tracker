"""Living costs with their history, compared with inflation.

An expense has dated values: what it costs from a month on, and how often that is paid. A value of 0 means that it ended.
The comparison asks what the expense would cost if it had only followed the Austrian consumer price index (app.cpi) since its
first value: first value × index now ÷ index then. An expense that ended and began again is compared from its new beginning.

All results are per month and only the person's own share.
"""
from __future__ import annotations

import csv
import io
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import cpi
from app.cpi import month_no, month_start
from app.models import Expense, ExpenseValue

STAGES = ("Need", "Want", "Fun")
MONTHS = {"M": 1, "Q": 3, "H": 6, "Y": 12}  # how many months one payment covers
MAX_AHEAD = 24  # months a value may start in the future


class ExpenseError(ValueError):
    """Something the person can correct; the text is shown to them."""


def _all(session: Session) -> list[Expense]:
    order = {stage: i for i, stage in enumerate(STAGES)}
    return sorted(session.scalars(select(Expense).order_by(Expense.id)), key=lambda e: order.get(e.stage, 0))


def _monthly(expense: Expense, value: ExpenseValue) -> float:
    return value.cost_eur / MONTHS[value.frequency] * expense.share


def value_at(expense: Expense, no: int) -> ExpenseValue | None:
    """The value in force in a month."""
    return next((v for v in reversed(expense.values) if month_no(v.start_on) <= no), None)


def monthly(expense: Expense, no: int) -> float:
    value = value_at(expense, no)
    return _monthly(expense, value) if value else 0.0


def inflation_only(expense: Expense, no: int, inflation: float) -> float:
    """What the expense would cost in a month if it had only followed inflation."""
    base = None
    for v in expense.values:
        if month_no(v.start_on) > no:
            break
        if not v.cost_eur:
            base = None
        elif base is None:
            base = v
    return _monthly(expense, base) * cpi.index(no, inflation) / cpi.index(month_no(base.start_on), inflation) if base else 0.0


def monthly_total(session: Session) -> float:
    now = month_no(date.today())
    return sum(monthly(e, now) for e in _all(session))


def monthly_by_stage(session: Session) -> dict[str, float]:
    now, totals = month_no(date.today()), dict.fromkeys(STAGES, 0.0)
    for e in _all(session):
        totals[e.stage] += monthly(e, now)
    return totals


def listing(session: Session, inflation: float) -> list[dict]:
    """Every expense with its value today and its history."""
    now, rows = month_no(date.today()), []
    for e in _all(session):
        current = value_at(e, now) or e.values[0]
        history, before = [], None
        for v in e.values:
            comparable = before is not None and before.cost_eur and v.cost_eur
            history.append({
                "id": v.id, "start_on": v.start_on.isoformat(), "cost_eur": v.cost_eur, "frequency": v.frequency, "reason": v.reason,
                "change": round(_monthly(e, v) / _monthly(e, before) - 1, 6) if comparable and e.share else None,
                "inflation": round(cpi.index(month_no(v.start_on), inflation) / cpi.index(month_no(before.start_on), inflation) - 1, 6) if comparable else None,
            })
            before = v
        rows.append({
            "id": e.id, "position": e.position, "category": e.category, "stage": e.stage, "share": e.share,
            "cost_eur": current.cost_eur, "frequency": current.frequency, "since": current.start_on.isoformat(),
            "monthly_share_eur": round(monthly(e, now), 2), "inflation_only_eur": round(inflation_only(e, now, inflation), 2),
            "values": history,
        })
    return rows


def own_inflation(session: Session) -> float | None:
    """How much more the same expenses cost than twelve months ago. Those that began or ended since don't count."""
    now = month_no(date.today())
    pairs = [(monthly(e, now - 12), monthly(e, now)) for e in _all(session)]
    same = [(old, new) for old, new in pairs if old > 0 and new > 0]
    return sum(new for _, new in same) / sum(old for old, _ in same) - 1 if same else None


def overview(session: Session, inflation: float) -> dict:
    """Everything for the Expenses page. The lines have one figure per month, from the first value until now."""
    items, now = _all(session), month_no(date.today())
    first = min([month_no(e.values[0].start_on) for e in items] + [now])
    months = range(first, now + 1)
    own = own_inflation(session)
    rows = listing(session, inflation)
    for row, e in zip(rows, items):
        row["spent"] = [round(monthly(e, m), 2) for m in months]
        row["model"] = [round(inflation_only(e, m, inflation), 2) for m in months]
    return {
        "months": [month_start(m).isoformat() for m in months],
        "expenses": rows,
        "monthly_total_eur": round(sum(r["monthly_share_eur"] for r in rows), 2),
        "inflation_only_eur": round(sum(r["inflation_only_eur"] for r in rows), 2),
        "own_inflation": round(own, 6) if own is not None else None,
        "cpi": {"last_month": month_start(cpi.LAST).isoformat(), "last_12_months": round(cpi.last_12_months(), 6),
                "first_month": month_start(cpi.FIRST).isoformat(), "assumed": inflation},
    }


# ---- changes ----

def parse_month(text: str) -> date:
    """'2026-04', or a day in that month."""
    try:
        start = date.fromisoformat(f"{text[:7]}-01")
    except ValueError:
        raise ExpenseError("Enter the month as YYYY-MM") from None
    if month_no(start) < cpi.FIRST:
        raise ExpenseError(f"The first month can be January {cpi.FIRST_YEAR}, where the stored price index begins")
    if month_no(start) > month_no(date.today()) + MAX_AHEAD:
        raise ExpenseError(f"The month can be at most {MAX_AHEAD} months ahead")
    return start


def add(session: Session, position: str, stage: str, cost_eur: float, frequency: str, start_on: date, share: float = 1.0, category: str = "") -> Expense:
    if cost_eur <= 0:
        raise ExpenseError("Enter an amount above 0")
    e = Expense(position=position, category=category, stage=stage, share=share)
    e.values = [ExpenseValue(start_on=start_on, cost_eur=cost_eur, frequency=frequency)]
    session.add(e)
    session.flush()
    return e


def set_value(session: Session, expense: Expense, cost_eur: float, frequency: str, start_on: date, reason: str) -> None:
    """A new or earlier value. It replaces one that starts in the same month."""
    value = next((v for v in expense.values if v.start_on == start_on), None)
    earliest = min([v.start_on for v in expense.values if v is not value] + [start_on])
    if not cost_eur and earliest == start_on:
        raise ExpenseError("An expense can't end before it began")
    if value is None:
        value = ExpenseValue(expense_id=expense.id, start_on=start_on)
        session.add(value)
    value.cost_eur, value.frequency, value.reason = cost_eur, frequency, reason
    session.flush()
    session.refresh(expense, ["values"])


def delete_value(session: Session, expense: Expense, value_id: int) -> bool:
    value = next((v for v in expense.values if v.id == value_id), None)
    if value is None:
        return False
    rest = [v for v in expense.values if v is not value]
    if not any(v.cost_eur for v in rest):
        raise ExpenseError("This is the only value. Remove the whole expense instead")
    if not rest[0].cost_eur:
        raise ExpenseError("Without this value the expense would begin with its end. Remove the end first")
    session.delete(value)
    session.flush()
    session.refresh(expense, ["values"])
    return True


# ---- import of a table ----

def _number(text: str) -> float:
    """'1.258,00 €', '1258.00' or '75,00%' (as 0.75)."""
    clean = text.replace("€", "").replace("\xa0", "").replace(" ", "")
    percent = clean.endswith("%")
    clean = clean.rstrip("%")
    if "," in clean:
        thousands = "," if clean.rfind(".") > clean.rfind(",") else "."
        clean = clean.replace(thousands, "").replace(",", ".")
    return float(clean) / (100 if percent else 1)


def stage_name(text: str) -> str:
    """The stage as the app calls it. The sheet has 'Nice to have' for what is Fun here."""
    clean = text.strip().lower()
    names = {"need": "Need", "needs": "Need", "want": "Want", "wants": "Want", "fun": "Fun", "nice to have": "Fun"}
    if clean not in names:
        raise ValueError(f"'{text.strip()}' is not a priority. Use Need, Want or Fun")
    return names[clean]


def import_csv(session: Session, text: str, start_on: date) -> dict:
    """Read the sheet's 'Costs' tab, or any CSV with Position, Cost, Frequency and Stage. The column that ends in 'Part' or
    'Share' is the person's own share. Expenses with a name that is already there are left out. All rows or none are stored."""
    try:
        dialect = csv.Sniffer().sniff(text.splitlines()[0], delimiters=",;\t")
    except (csv.Error, IndexError):
        raise ExpenseError("This is not a CSV file with columns") from None
    rows = list(csv.reader(io.StringIO(text), dialect))
    header = [h.strip().lower().lstrip("\ufeff") for h in rows[0]]
    column = {name: header.index(name) for name in ("position", "category", "cost", "frequency", "stage") if name in header}
    column |= {"share": i for i, h in enumerate(header) if h.endswith(("part", "share"))}
    if missing := [name for name in ("position", "cost", "frequency", "stage") if name not in column]:
        raise ExpenseError(f"The file has no column named {' or '.join(m.capitalize() for m in missing)}")
    known, added, there = {e.position.lower() for e in _all(session)}, 0, 0
    for line, row in enumerate(rows[1:], start=2):
        cell = {name: row[i].strip() if i < len(row) else "" for name, i in column.items()}
        if not cell["position"]:
            continue
        if cell["position"].lower() in known:
            there += 1
            continue
        try:
            frequency = cell["frequency"].upper()[:1]
            if frequency not in MONTHS:
                raise ValueError(f"'{cell['frequency']}' is not a frequency. Use M, Q, H or Y")
            share = _number(cell["share"]) if cell.get("share") else 1.0
            if not 0 < share <= 1:
                raise ValueError("the share must be above 0% and at most 100%")
            cost = _number(cell["cost"])
            add(session, cell["position"][:64], stage_name(cell["stage"]), cost, frequency, start_on, share, cell.get("category", "")[:32])
        except ValueError as exc:  # ExpenseError is one, too
            raise ExpenseError(f"Line {line}, {cell['position']}: {exc}. Nothing was imported") from exc
        known.add(cell["position"].lower())
        added += 1
    return {"added": added, "already_there": there}
