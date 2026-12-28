"""What is really spent, from the bookings of bank accounts, next to the expenses the person planned.

Bookings are grouped by who was paid (merchant()). Each group goes to an expense, to everything else, or doesn't count, such as
transfers between own accounts and money sent to a broker. The person's choice (SpendRule) wins. Without one the app tries
the name of the expense, then the kind of shop. What stays open is listed as not sorted, and still counts as spent.

Results are averages per month over the full months that all accounts cover, twelve at most, and only the person's own share.
"""
from __future__ import annotations

import calendar
import re
from collections import defaultdict
from datetime import date

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app import expenses
from app.cpi import month_no, month_start
from app.importers.bank import BankFile
from app.models import BankAccount, BankBooking, Broker, Expense, ExpenseValue, SpendRule, User

EXPENSE, OTHER, IGNORE = "EXPENSE", "OTHER", "IGNORE"
REST = "Everything else"  # the expense that takes what belongs to no other
MOST_MONTHS = 12
EDGE_DAYS = 5  # a month counts as full if the first or last booking is this close to its end: not every day has one

# Words in front of the name of a shop, or that say nothing about it
NOISE = {"POS", "DANKT", "SAGT", "DANKE", "KARTENZAHLUNG", "BEZAHLUNG", "ZAHLUNG", "KARTE", "CARD", "PAYMENT", "TRANSACTION", "GMBH", "AG", "KG", "OG", "SE", "CO", "UND",
         "THE", "E", "COMM", "ECOMM", "LASTSCHRIFT", "SEPA", "UEBERWEISUNG", "TRANSFER", "DIRECT", "DEBIT", "MIT", "DEBITKARTE", "KREDITKARTE"}
BROKERS = ("FLATEX", "FLATEXDEGIRO", "DEGIRO", "BITPANDA", "TRADE REPUBLIC", "KRAKEN", "PAYWARD", "BITFINEX", "COINBASE", "BINANCE", "SCALABLE CAPITAL", "DADAT")

# Kind of shop: merchant codes of card payments, words in the booking, words in the name or category of the expense
TOPICS: list[tuple[set[int], str, str]] = [
    ({5411, 5422, 5441, 5451, 5462, 5499}, "BILLA SPAR EUROSPAR INTERSPAR HOFER LIDL PENNY MPREIS MERKUR UNIMARKT NAHUNDFRISCH ADEG ALDI REWE EDEKA",
     "GROCERIES GROCERY LEBENSMITTEL SUPERMARKET SUPERMARKT FOOD ESSEN EINKAUF"),
    ({5811, 5812, 5813, 5814}, "RESTAURANT CAFE GASTHAUS GASTHOF PIZZERIA MCDONALDS LIEFERANDO MJAM FOODORA WOLT STARBUCKS BURGER",
     "EATING RESTAURANT RESTAURANTS DINING TAKEAWAY AUSGEHEN"),
    ({5541, 5542, 5172, 5983}, "OMV SHELL JET ENI AVANTI TURMOEL TANKSTELLE", "FUEL PETROL TANKEN BENZIN DIESEL SPRIT CAR AUTO"),
    ({4111, 4112, 4131}, "ÖBB OEBB WIENMOBIL WESTBAHN KLIMATICKET LINIEN", "TRAIN TRANSPORT TICKET KLIMATICKET ÖFFIS BAHN PUBLIC"),
    (set(range(3000, 4000)) | {4511, 4722, 7011}, "BOOKING AIRBNB HOTEL RYANAIR AUSTRIAN LUFTHANSA WIZZ EASYJET EXPEDIA", "TRAVEL HOLIDAY HOLIDAYS VACATION URLAUB REISEN"),
    ({5912, 8011, 8021, 8062, 8099}, "APOTHEKE ORDINATION ARZT ZAHNARZT", "HEALTH PHARMACY DOCTOR GESUNDHEIT APOTHEKE ARZT"),
    ({4814, 4899}, "MAGENTA YESSS SPUSU", "PHONE MOBILE INTERNET HANDY TELEFON"),
    ({4900}, "WIEN ENERGIE,EVN,VERBUND,ENERGIE,STROM,FERNWÄRME", "ENERGY ELECTRICITY HEATING STROM ENERGIE HEIZUNG"),
    ({6300, 5960}, "UNIQA GENERALI ALLIANZ VERSICHERUNG DONAU HELVETIA ZURICH", "INSURANCE VERSICHERUNG VERSICHERUNGEN"),
    (set(), "MIETE HAUSVERWALTUNG", "RENT MIETE WOHNUNG"),
    ({7997}, "FITINN FITNESS MCFIT JOHNHARRIS", "GYM FITNESS SPORT"),
    ({5691, 5651, 5621, 5611, 5661}, "ZALANDO ZARA HUMANIC DEICHMANN PEEK", "CLOTHES CLOTHING KLEIDUNG GEWAND"),
]


class SpendingError(ValueError):
    """Something the person can correct; the text is shown to them."""


def words(text: str) -> list[str]:
    return re.findall(r"[^\W\d_]+", text.upper())


def merchant(partner: str, text: str) -> str:
    """The same for every booking of a shop: 'BILLA DANKT 0412' and 'BILLA DANKT 1177' are both BILLA."""
    for source in (partner, text):
        found: list[str] = []
        for token in re.split(r"[\s*,;:/|]+", source.upper()):
            clean = [w for w in words(token) if w not in NOISE]
            if re.search(r"\d", token) or not clean:
                if found:
                    break  # what follows is the branch, the day or the card
                continue
            if not found and len(clean[0]) < 2:
                continue
            found += clean
            if len(found) >= 3:
                break
        if found:
            return " ".join(found[:3])[:64]
    return "UNKNOWN"


# ---- import ----

def store(session: Session, file: BankFile) -> dict:
    """Add what isn't there yet. Doesn't commit."""
    account = session.scalar(select(BankAccount).where(BankAccount.bank == file.bank, BankAccount.iban == file.iban))
    if account is None:
        account = BankAccount(bank=file.bank, iban=file.iban, first_on=file.first_on, last_on=file.last_on)
        session.add(account)
        session.flush()
    gap = max((file.first_on - account.last_on).days, (account.first_on - file.last_on).days)
    known = set(session.scalars(select(BankBooking.external_id).where(BankBooking.account_id == account.id)))
    new = {b.external_id: b for b in file.bookings if b.external_id not in known}
    session.add_all(BankBooking(account_id=account.id, external_id=b.external_id, date=b.date, amount_eur=b.amount_eur, partner=b.partner, iban=b.iban,
                                text=b.text, mcc=b.mcc, merchant=merchant(b.partner, b.text)) for b in new.values())
    account.first_on, account.last_on = min(account.first_on, file.first_on), max(account.last_on, file.last_on)
    session.flush()
    return {"bank": file.bank, "added": len(new), "duplicates": len(file.bookings) - len(new), "skipped": file.skipped,
            "first_on": file.first_on.isoformat(), "last_on": file.last_on.isoformat(), "gap_days": gap if gap > EDGE_DAYS * 2 else 0}


def remove_account(session: Session, account: BankAccount) -> None:
    session.execute(delete(BankBooking).where(BankBooking.account_id == account.id))
    session.delete(account)


# ---- where a booking belongs ----

class Sorter:
    def __init__(self, session: Session, items: list[Expense], accounts: list[BankAccount]):
        self.rules = {r.merchant: r for r in session.scalars(select(SpendRule))}
        self.items = {e.id: e for e in items}
        self.rest = next((e.id for e in items if e.position.lower() == REST.lower()), None)
        self.own_ibans = {a.iban for a in accounts if a.iban}
        user = session.get(User, session.info["user_id"])
        self.own_name = set(words(user.name)) if user else set()
        self.brokers = {*BROKERS, *(" ".join(words(b.name)) for b in session.scalars(select(Broker)) if len(b.name) > 4)}

    def target(self, name: str, last: BankBooking, total: float) -> tuple[str | None, int | None, bool]:
        """Kind, expense and whether the person chose it. No kind: not sorted."""
        if rule := self.rules.get(name):
            if rule.target == OTHER:
                return OTHER, self.rest, True
            if rule.target == IGNORE or rule.expense_id in self.items:
                return rule.target, rule.expense_id, True
        own = len(self.own_name) > 1 and self.own_name <= set(words(last.partner))
        if own or last.iban in self.own_ibans or any(f" {b} " in f" {name} " for b in self.brokers) or total >= 0:
            return IGNORE, None, False
        expense = self._by_name(last) or self._by_topic(last)
        return (EXPENSE, expense, False) if expense else (None, None, False)

    def _by_name(self, booking: BankBooking) -> int | None:
        there = set(words(f"{booking.partner} {booking.text}"))
        fits = [e.id for e in self.items.values() if (name := [w for w in words(e.position) if len(w) > 2]) and set(name) <= there]
        return fits[0] if len(fits) == 1 else None

    def _by_topic(self, booking: BankBooking) -> int | None:
        there, code = f" {' '.join(words(f'{booking.partner} {booking.text}'))} ", int(booking.mcc) if booking.mcc.isdigit() else 0
        for codes, shops, names in TOPICS:
            if code not in codes and not any(f" {shop} " in there for shop in (shops.split(",") if "," in shops else shops.split())):
                continue
            for part in ("position", "category"):
                named = {e.id: set(words(getattr(e, part) or "")) for e in self.items.values()}
                insurance = "INSURANCE" in names  # 'Car insurance' is not where fuel belongs
                fits = [i for i, name in named.items() if name & set(names.split()) and (insurance or not any("INSURANCE" in w or "VERSICHERUNG" in w for w in name))]
                if len(fits) == 1:
                    return fits[0]
                if fits:
                    return None  # several could be meant, so the person decides
        return None


# ---- planned against real ----

def _full_months(account: BankAccount, now: int) -> tuple[int, int]:
    first, last = month_no(account.first_on), month_no(account.last_on)
    if account.first_on.day > EDGE_DAYS:
        first += 1
    if calendar.monthrange(account.last_on.year, account.last_on.month)[1] - account.last_on.day > EDGE_DAYS:
        last -= 1
    return first, min(last, now - 1)


def _period(accounts: list[BankAccount], now: int) -> tuple[int, int] | None:
    """The full months that all accounts cover."""
    spans = [_full_months(a, now) for a in accounts]
    if not spans:
        return None
    first, last = max(f for f, _ in spans), min(l for _, l in spans)
    return (max(first, last - MOST_MONTHS + 1), last) if first <= last else None


def overview(session: Session, today: date | None = None) -> dict:
    now = month_no(today or date.today())
    accounts = list(session.scalars(select(BankAccount).order_by(BankAccount.bank, BankAccount.id)))
    items = expenses._all(session)
    period = _period(accounts, now)
    groups: dict[str, list[BankBooking]] = defaultdict(list)
    for b in session.scalars(select(BankBooking).order_by(BankBooking.date, BankBooking.id)):
        groups[b.merchant].append(b)

    sorter = Sorter(session, items, accounts)
    months = period[1] - period[0] + 1 if period else 0
    paid: dict[int | str, float] = defaultdict(float)  # by expense id, OTHER or None; in the period
    count: dict[int | str, int] = defaultdict(int)
    merchants = []
    for name, bookings in groups.items():
        spent = [b for b in bookings if b.amount_eur < 0] or bookings
        kind, expense, chosen = sorter.target(name, spent[-1], sum(b.amount_eur for b in bookings))
        inside = [b for b in bookings if period and period[0] <= month_no(b.date) <= period[1]]
        if kind != IGNORE:
            to = expense or kind or "OPEN"
            paid[to] -= sum(b.amount_eur for b in inside)
            count[to] += len(inside)
        merchants.append({
            "merchant": name, "partner": spent[-1].partner or spent[-1].text, "text": spent[-1].text, "bookings": len(bookings), "last_on": bookings[-1].date.isoformat(),
            "total_eur": round(-sum(b.amount_eur for b in bookings), 2), "target": kind, "expense_id": expense, "chosen": chosen,
        })
    merchants.sort(key=lambda m: -abs(m["total_eur"]))

    rows = []
    for e in items:
        planned, value = expenses.monthly(e, now), expenses.value_at(e, now)
        if not planned and not count[e.id]:
            continue
        real = None
        if count[e.id]:  # a yearly bill in a period of three months is still a twelfth a month
            real = paid[e.id] / max(months, expenses.MONTHS[value.frequency] if value else 1) * (e.share if e.paid_whole else 1.0)
        rows.append({"expense_id": e.id, "position": e.position, "stage": e.stage, "share": e.share, "paid_whole": e.paid_whole, "bookings": count[e.id],
                     "planned_eur": round(planned, 2), "real_eur": None if real is None else round(max(real, 0.0), 2)})
    other = paid[OTHER] / months if months else 0.0
    unsorted = paid["OPEN"] / months if months else 0.0
    planned_total = sum(r["planned_eur"] for r in rows)
    return {
        "accounts": [{"id": a.id, "bank": a.bank, "iban_end": a.iban[-4:], "first_on": a.first_on.isoformat(), "last_on": a.last_on.isoformat()} for a in accounts],
        "period": {"first": month_start(period[0]).isoformat(), "last": month_start(period[1]).isoformat(), "months": months} if period else None,
        "rows": rows,
        "other_eur": round(other, 2), "unsorted_eur": round(unsorted, 2),
        "planned_total_eur": round(planned_total, 2),
        # an expense without a booking counts as planned: it may be paid from an account the app doesn't know
        "real_total_eur": round(sum(r["planned_eur"] if r["real_eur"] is None else r["real_eur"] for r in rows) + other + unsorted, 2),
        "merchants": merchants, "bookings": sum(len(g) for g in groups.values()),
    }


# ---- changes ----

def choose(session: Session, name: str, target: str | None, expense_id: int | None) -> None:
    """Remember where the bookings of a merchant belong. No target: let the app decide again."""
    if session.scalar(select(BankBooking.id).where(BankBooking.merchant == name).limit(1)) is None:
        raise SpendingError("There is no booking of this name")
    if target == EXPENSE and session.get(Expense, expense_id or 0) is None:
        raise SpendingError("This expense doesn't exist")
    session.execute(delete(SpendRule).where(SpendRule.merchant == name, SpendRule.user_id == session.info["user_id"]))
    if target:
        session.add(SpendRule(merchant=name, target=target, expense_id=expense_id if target == EXPENSE else None))
    session.flush()


def use(session: Session, expense_ids: list[int], other: bool, today: date | None = None) -> list[dict]:
    """Make the real amounts the planned ones, from this month on. Returns what is needed to undo it."""
    start = (today or date.today()).replace(day=1)
    now, changes = overview(session, today), []
    for row in now["rows"]:
        if row["expense_id"] not in expense_ids or not row["real_eur"]:
            continue
        e = session.get(Expense, row["expense_id"])
        old = next((v for v in e.values if v.start_on == start), None)
        before = {"cost_eur": old.cost_eur, "frequency": old.frequency, "reason": old.reason, "start_on": start.isoformat()} if old else None
        expenses.set_value(session, e, round(row["real_eur"] / e.share, 2), "M", start, "BANK")
        value = session.scalar(select(ExpenseValue).where(ExpenseValue.expense_id == e.id, ExpenseValue.start_on == start))
        changes.append({"expense_id": e.id, "value_id": value.id, "before": before, "new": False})
    if other and now["other_eur"] >= 0.01:
        e = expenses.add(session, REST, "Want", now["other_eur"], "M", start)
        changes.append({"expense_id": e.id, "value_id": None, "before": None, "new": True})
    if not changes:
        raise SpendingError("There is no real amount to use yet")
    return changes
