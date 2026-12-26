"""Flatex Austria CSV exports: 'Depotumsätze' (securities) and 'Kontoumsätze' (cash account).

Depot columns: Buchungstag; Valuta; Bezeichnung; ISIN; Nominal (Stk.); <unit>; Betrag; <ccy>; Kurs; <ccy>;
               Devisenkurs; TA.-Nr.; Buchungsinformation
Konto columns: Buchungstag; Valuta; Empfänger; Zahlungspfl.; TA.Nr.; Buchungsinformationen; Betrag; <ccy>

Files straight from flatex write numbers the German way (1.309 is one thousand three hundred and nine), copies that
went through a spreadsheet may use a decimal point. Every Betrag has two decimals, so that column shows which it is.

- Orders are in both files. The depot row becomes the trade, the konto row a SETTLEMENT: app.settlement compares the
  two to find the order fee and the KESt.
- When a fund distributes or is taxed on retained income, flatex books each tax lot out at its old cost and in again at
  its new one ("Thesaurierung", "Erträgnisausschüttung"). Nothing is traded, so these rows become REBOOKINGs, which only
  change the cost. The money (distribution, KESt) is in the konto file.
- Depot rows of a kind not known here (e.g. splits) are skipped and reported instead of being guessed at.
"""
import re

from app.importers.base import ParsedTx, ParsedTxs, parse_date, parse_num

BROKER = "Flatex"
DEPOT_ID = "depot-"  # starts the id of every row of the Depotumsätze; what they moved in cash is only in the Kontoumsätze
REBOOKINGS = ("thesaurierung", "erträgnis", "ausschüttung")
ISIN = re.compile(r"\b[A-Z]{2}[A-Z0-9]{9}[0-9]\b")
ORDER = re.compile(r"\border\s+(kauf|verkauf)\b.*?(\d+)\s*$", re.IGNORECASE)


def is_depot(header: list[str]) -> bool:
    h = [c.strip() for c in header]
    return "ISIN" in h and "Buchungstag" in h and any(c.startswith("Nominal") for c in h)


def is_konto(header: list[str]) -> bool:
    h = [c.strip() for c in header]
    return "Buchungstag" in h and any(c.startswith("Buchungsinformation") for c in h) and "ISIN" not in h


def _number_parser(rows: list[list[str]], amount_col: int):
    """parse_num for this file; knows whether a lone '.' groups thousands."""
    if any("," in row[amount_col] for row in rows if len(row) > amount_col):
        return lambda s: parse_num(s.replace(".", ""))
    return parse_num


def _is_eur(currency: str) -> bool:
    return currency.strip() in {"EUR", "€", "\x80", ""}  # \x80 is € in Windows-1252, read as latin-1


def _asset(isin: str) -> dict:
    # XF... are the ids of coins, everything else with an ISIN counts as STOCKS
    return {"symbol": isin, "asset_class": "CRYPTO" if isin.startswith("XF") else "STOCKS"}


def _kind(info: str) -> str:
    """The booking text without ids and numbers, to name a row type that was skipped."""
    return " ".join(re.sub(r"\S*\d\S*", " ", info).split()) or "no booking text"


def parse_depot(rows: list[list[str]]) -> ParsedTxs:
    rows = [r for r in rows[1:] if len(r) >= 13 and r[0].strip()]
    num = _number_parser(rows, 6)
    # Securities transferred in from abroad carry the rate 1: use the closest real rate of that currency in the file.
    rates = [(parse_date(r[0]), r[7].strip(), num(r[10])) for r in rows if not _is_eur(r[7]) and num(r[10]) not in (0.0, 1.0)]
    out = ParsedTxs()
    for row in rows:
        d, isin, info, ccy = parse_date(row[0]), row[3].strip(), row[12].strip(), row[7].strip()
        qty, amount, fx = num(row[4]), abs(num(row[6])), num(row[10]) or 1.0
        lowered = info.lower()
        name = row[2].strip().title()
        if not _is_eur(ccy) and fx == 1.0:
            near = min((r for r in rates if r[1] == ccy), key=lambda r: abs((r[0] - d).days), default=None)
            if near:
                fx = near[2]
                out.note(f"{name}: flatex gives no exchange rate for the transfer on {d:%d.%m.%Y}, so its cost uses the {near[0]:%d.%m.%Y} rate")
            else:
                out.note(f"{name}: flatex gives no exchange rate for {d:%d.%m.%Y}, so its {ccy} cost is counted as EUR")
        amount_eur = amount if _is_eur(ccy) else amount / fx
        tx = ParsedTx(BROKER, d, "", f"{DEPOT_ID}{row[11].strip()}", name=name, quantity=abs(qty), **_asset(isin))
        if any(k in lowered for k in REBOOKINGS):
            tx.type, tx.quantity, tx.cost_eur = "REBOOKING", qty, amount_eur if qty >= 0 else -amount_eur
        elif order := ORDER.search(info):
            tx.type, tx.order_ref = "SELL" if order[1].lower() == "verkauf" else "BUY", order[2]
        elif "verkauf" in lowered or "ausbuchung" in lowered:
            tx.type = "SELL"
        elif "kauf" in lowered or "sparplan" in lowered or "einbuchung" in lowered:
            tx.type = "BUY"
        else:
            out.skip(_kind(info))
            continue
        if tx.type != "REBOOKING":
            tx.amount_eur = amount_eur if tx.type == "SELL" else -amount_eur
        out.append(tx)
    return out


def parse_konto(rows: list[list[str]]) -> ParsedTxs:
    rows = [r for r in rows[1:] if len(r) >= 7 and r[0].strip()]
    num = _number_parser(rows, 6)
    out = ParsedTxs()
    for row in rows:
        info, amount = row[5].strip(), num(row[6])
        lowered = info.lower()
        if not amount:  # quarterly interest statements over 0.00
            continue
        if len(row) > 7 and not _is_eur(row[7]):
            out.skip(f"account booking in {row[7].strip()}")
            continue
        tx = ParsedTx(BROKER, parse_date(row[0]), "", f"konto-{row[4].strip()}", amount_eur=amount)
        isin = ISIN.search(info)
        if order := ORDER.search(info):
            tx.type, tx.order_ref = "SETTLEMENT", order[2]
        elif "thesaurierung" in lowered or "kest" in lowered or "steuer" in lowered:
            tx.type, tx.tax_withheld_eur = "TAX", -amount
        elif any(k in lowered for k in ("erträgnis", "ausschüttung", "ertrag", "dividend")):
            tx.type = "DIVIDEND"
        elif any(k in lowered for k in ("zins", "coupon", "kupon")):
            if amount > 0:
                tx.type = "INTEREST"
            else:  # interest paid on a loan is a cost, not negative income
                tx.type, tx.fee_eur = "FEE", -amount
        elif any(k in lowered for k in ("gebühr", "entgelt", "spesen")):
            tx.type, tx.fee_eur = "FEE", -amount
        else:
            tx.type = "DEPOSIT" if amount >= 0 else "WITHDRAWAL"
        if isin and tx.type in {"TAX", "DIVIDEND", "INTEREST", "SETTLEMENT"}:
            for k, v in _asset(isin[0]).items():
                setattr(tx, k, v)
        out.append(tx)
    return out
