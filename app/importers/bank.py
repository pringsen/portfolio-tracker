"""Bookings of a bank account, read for what was spent: George (Erste Bank and Sparkasse) and Trade Republic.

George lets everyone choose the columns, their order and the separator of the CSV, and the language of the header follows the
app. So columns are found by name, in any order. Only the date, the amount and one column that says who or what are needed.

NOTE: neither bank documents its file. The column names follow published descriptions and are not checked against real files yet.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date

from app.importers import trade_republic
from app.importers.base import ImportError_, parse_date, parse_num, read_rows, row_hash

ERSTE, TRADE_REPUBLIC = "Erste Bank", "Trade Republic"
COLUMNS = {  # the first one that is there and filled counts
    "date": ("buchungsdatum", "buchungstag", "booking date", "bookingdate", "buchung", "datum", "date"),
    "amount": ("betrag", "amount", "umsatz", "betrag in eur", "amount in eur"),
    "currency": ("währung", "waehrung", "currency"),
    "partner": ("partnername", "partner name", "partner", "empfänger", "auftraggeber", "empfänger/auftraggeber", "payee", "counterparty"),
    "partner_iban": ("partner iban", "partneriban", "iban partner", "partner account iban", "counterparty iban"),
    "text": ("buchungs-details", "buchungsdetails", "booking details", "buchungsinfo", "buchungsinformation", "buchungstext", "verwendungszweck",
             "zahlungsreferenz", "payment reference", "reference", "zahlungsgrund", "beschreibung", "description", "purpose"),
    "own_iban": ("eigene iban", "own iban", "own account iban", "eigenes konto", "konto iban", "iban"),
}
TR_SPENDING = re.compile(r"CARD|TRANSFER|DIRECT_DEBIT|OUTBOUND")
THOUSANDS = re.compile(r"^-?\d{1,3}([.,]\d{3})+$")


@dataclass
class Booking:
    external_id: str
    date: date
    amount_eur: float  # money out is negative
    partner: str = ""
    iban: str = ""
    text: str = ""
    mcc: str = ""  # merchant category code of a card payment


@dataclass
class BankFile:
    bank: str
    iban: str  # the own account, empty if the file doesn't say
    first_on: date
    last_on: date
    bookings: list[Booking] = field(default_factory=list)
    skipped: int = 0  # not in EUR


def decode(raw: bytes) -> str:
    """George writes UTF-16, others UTF-8 or Windows-1252."""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", errors="replace")
    if b"\x00" in raw[:200]:
        return raw.decode("utf-16-le" if raw[1:2] == b"\x00" else "utf-16-be", errors="replace")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def money(text: str) -> float:
    clean = text.replace("−", "-").replace("\xa0", "").replace(" ", "").replace("'", "").replace("€", "").replace("EUR", "")
    if clean.endswith("-"):
        clean = "-" + clean[:-1]
    if THOUSANDS.match(clean):  # amounts never have three decimals
        clean = re.sub(r"[.,]", "", clean)
    return parse_num(clean)


def parse(raw: bytes) -> BankFile:
    rows = read_rows(decode(raw))
    if len(rows) < 2:
        raise ImportError_("The file has no bookings.")
    if trade_republic.matches(rows[0]):
        return _trade_republic(rows)
    return _george(rows)


def _george(rows: list[list[str]]) -> BankFile:
    header = [h.strip().strip('"').lower() for h in rows[0]]
    at = {name: [header.index(alias) for alias in aliases if alias in header] for name, aliases in COLUMNS.items()}
    missing = [label for name, label in (("date", "Buchungsdatum"), ("amount", "Betrag")) if not at[name]]
    if not at["partner"] and not at["text"]:
        missing.append("Partnername")
    if missing:
        raise ImportError_(f"The file has no column {', '.join(missing)}. Choose CSV and tick these columns when you export from George. "
                           f"The columns are: {', '.join(h for h in header[:12] if h)}")

    def cell(row: list[str], name: str) -> str:
        return next((row[i].strip() for i in at[name] if i < len(row) and row[i].strip()), "")

    days: list[date] = []
    bookings: list[Booking] = []
    seen: Counter = Counter()
    ibans: Counter = Counter()
    skipped = 0
    for line, row in enumerate(rows[1:], start=2):
        if not cell(row, "date") or not cell(row, "amount"):
            continue
        try:
            day, amount = parse_date(cell(row, "date").replace("/", ".")), money(cell(row, "amount"))
        except ValueError as exc:
            raise ImportError_(f"Line {line} can't be read: {exc}. Nothing was imported.") from exc
        if cell(row, "currency").upper() not in {"", "EUR", "€"}:
            skipped += 1
            continue
        days.append(day)
        ibans[_iban(cell(row, "own_iban"))] += 1
        # Known by day, amount and its place among equal ones: that is the same in every export, whatever columns were chosen
        seen[day, amount] += 1
        bookings.append(Booking(f"{day}:{amount:.2f}:{seen[day, amount]}", day, amount, cell(row, "partner")[:140], _iban(cell(row, "partner_iban")),
                                cell(row, "text")[:200]))
    if not days:
        raise ImportError_("The file has no bookings in EUR.")
    if len(set(ibans) - {""}) > 1:
        raise ImportError_("The file has bookings of several accounts. Export each account by itself.")
    return BankFile(ERSTE, next((i for i in ibans if i), ""), min(days), max(days), bookings, skipped)


def _iban(text: str) -> str:
    clean = re.sub(r"\s", "", text).upper()
    return clean if re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{8,30}", clean) else ""


def _trade_republic(rows: list[list[str]]) -> BankFile:
    """Card payments, transfers and direct debits. Trades, interest and dividends only say which time the file covers."""
    idx = {h.strip().lower(): i for i, h in enumerate(rows[0])}
    days: list[date] = []
    bookings: list[Booking] = []
    skipped = 0
    for row in rows[1:]:
        get = lambda col: row[idx[col]].strip() if col in idx and idx[col] < len(row) else ""  # noqa: E731
        if not get("date"):
            continue
        day = parse_date(get("date"))
        days.append(day)
        if get("category").upper() not in {"", "CASH"} or not TR_SPENDING.search(get("type").upper()) or get("symbol"):
            continue
        if get("currency").upper() not in {"", "EUR"}:
            skipped += 1
            continue
        amount = round(money(get("amount")) + money(get("fee")), 2)
        if amount:
            bookings.append(Booking((get("transaction_id") or row_hash(*row))[:64], day, amount, (get("counterparty_name") or get("name") or get("description"))[:140],
                                    _iban(get("counterparty_iban")), (get("payment_reference") or get("description"))[:200], get("mcc_code")[:4]))
    if not days:
        raise ImportError_("The file has no bookings.")
    return BankFile(TRADE_REPUBLIC, "", min(days), max(days), bookings, skipped)
