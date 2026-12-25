"""Shared helpers for broker importers. Every importer turns a file into ParsedTx records."""
import csv
import hashlib
import io
import re
from dataclasses import dataclass
from datetime import date, datetime

CASH_CODES = {"EUR", "USD", "CHF", "GBP"}
STABLECOINS = {"EURC", "USDC", "USDT", "DAI"}
KNOWN_CRYPTO = {"BTC", "ETH", "SOL", "ADA", "XRP", "DOT", "BEST", "PAN", "LTC", "LINK", "AVAX", "MATIC", "BNB"}
METALS = {"GOLD", "SILVER", "XAU", "XAG", "PLATINUM", "PALLADIUM"}
ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")


@dataclass
class ParsedTx:
    broker: str
    date: date
    type: str  # one of models.TxType values, or SETTLEMENT: the cash side of an order, see app.settlement
    external_id: str
    symbol: str | None = None
    name: str = ""
    asset_class: str | None = None
    quantity: float = 0.0
    amount_eur: float = 0.0  # signed cash effect on the account (+ = money in)
    fee_eur: float = 0.0
    tax_withheld_eur: float = 0.0
    foreign_tax_eur: float = 0.0
    realized_pnl_eur: float | None = None
    cost_eur: float = 0.0  # REBOOKING: change of the position's cost; BUY: value of coins that arrived without a price
    order_ref: str | None = None  # the broker's order number, links a trade to its settlement


class ParsedTxs(list[ParsedTx]):
    """Parsed transactions, plus how many rows of which type were left out because the importer doesn't know them."""

    def __init__(self) -> None:
        super().__init__()
        self.skipped: dict[str, int] = {}
        self.notes: list[str] = []  # things the user should know about how rows were read

    def note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)

    def skip(self, kind: str) -> None:
        self.skipped[kind] = self.skipped.get(kind, 0) + 1


class ImportError_(ValueError):
    """Raised when a file cannot be parsed; message is shown to the user."""


def parse_num(value: str | None) -> float:
    if value is None:
        return 0.0
    s = re.sub(r"[^\d,.\-]", "", str(value))
    if not s or s in {"-", ".", ","}:
        return 0.0
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    return float(s)


def parse_date(value: str) -> date:
    v = value.strip()
    for fmt in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y", "%Y-%m-%d", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(v, fmt).date()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(v).date()
    except ValueError as exc:
        raise ImportError_(f"Unrecognised date: {value!r}") from exc


def guess_class(symbol: str) -> str:
    s = symbol.upper()
    if s in CASH_CODES or s in STABLECOINS:
        return "CASH"
    if s in METALS:
        return "METALS"
    if s in KNOWN_CRYPTO:
        return "CRYPTO"
    if ISIN_RE.match(s):
        return "STOCKS"
    return "STOCKS"


def row_hash(*parts: object) -> str:
    return hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()[:20]


def read_rows(text: str, skip_until: str | None = None) -> list[list[str]]:
    """Read a CSV with ';' or ',' delimiter. Optionally skip preamble lines until one starting with skip_until."""
    lines = text.lstrip("﻿").splitlines()
    if skip_until:
        for i, line in enumerate(lines):
            if line.strip().strip('"').startswith(skip_until):
                lines = lines[i:]
                break
    sample = "\n".join(lines[:5])
    delimiter = ";" if sample.count(";") > sample.count(",") else ("\t" if "\t" in sample else ",")
    return [row for row in csv.reader(io.StringIO("\n".join(lines)), delimiter=delimiter) if any(c.strip() for c in row)]
