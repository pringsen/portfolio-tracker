"""Flatex Austria CSV exports: 'Depotumsätze' (securities) and 'Kontoumsätze' (cash account).

Depot columns: Buchungstag; Valuta; Bezeichnung; ISIN; Nominal (Stk.); <unit>; Betrag; <ccy>; Kurs; <ccy>;
               Devisenkurs; TA.-Nr.; Buchungsinformation
Konto columns: Buchungstag; Valuta; Empfänger; Zahlungspfl.; TA.Nr.; Buchungsinformationen; Betrag; <ccy>

Order settlements on the cash account are skipped (the depot file has them); the difference between
the cash settlement and the depot amount is the order fee.
"""
from app.importers.base import ParsedTx, parse_date, parse_num

BROKER = "Flatex"


def is_depot(header: list[str]) -> bool:
    h = [c.strip() for c in header]
    return "ISIN" in h and "Buchungstag" in h and any(c.startswith("Nominal") for c in h)


def is_konto(header: list[str]) -> bool:
    h = [c.strip() for c in header]
    return "Buchungstag" in h and any(c.startswith("Buchungsinformation") for c in h) and "ISIN" not in h


def parse_depot(rows: list[list[str]]) -> list[ParsedTx]:
    out = []
    for row in rows[1:]:
        if len(row) < 13 or not row[0].strip():
            continue
        info = row[12]
        qty = abs(parse_num(row[4]))
        amount = abs(parse_num(row[6]))
        fx = parse_num(row[10]) or 1.0
        amount_eur = amount / fx if row[7].strip() not in {"€", "EUR"} else amount
        lowered = info.lower()
        if "verkauf" in lowered or "ausbuchung" in lowered:
            tx_type, cash = "SELL", amount_eur
        else:  # Kauf, Sparplan, WP-Einbuchung (transfer in)
            tx_type, cash = "BUY", -amount_eur
        out.append(
            ParsedTx(BROKER, parse_date(row[0]), tx_type, f"depot-{row[11].strip()}", symbol=row[3].strip(),
                     name=row[2].strip().title(), asset_class="STOCKS", quantity=qty, amount_eur=cash)
        )
    return out


def parse_konto(rows: list[list[str]]) -> list[ParsedTx]:
    out = []
    for row in rows[1:]:
        if len(row) < 7 or not row[0].strip():
            continue
        info = row[5].lower()
        amount = parse_num(row[6])
        ext = f"konto-{row[4].strip()}"
        d = parse_date(row[0])
        if "order" in info:
            continue
        if "kest" in info or "steuer" in info:
            out.append(ParsedTx(BROKER, d, "TAX", ext, amount_eur=amount, tax_withheld_eur=-amount))
        elif "ertrag" in info or "dividend" in info or "zins" in info or "coupon" in info:
            out.append(ParsedTx(BROKER, d, "DIVIDEND", ext, amount_eur=amount))
        elif "gebühr" in info or "entgelt" in info or "spesen" in info:
            out.append(ParsedTx(BROKER, d, "FEE", ext, amount_eur=amount, fee_eur=-amount))
        else:
            out.append(ParsedTx(BROKER, d, "DEPOSIT" if amount >= 0 else "WITHDRAWAL", ext, amount_eur=amount))
    return out
