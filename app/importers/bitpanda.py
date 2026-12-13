"""Bitpanda 'transaction history' CSV (Profile > History > Export).

The export starts with a few preamble lines, then a header beginning with 'Transaction ID'. Columns used:
Transaction ID, Timestamp, Transaction Type, In/Out, Amount Fiat, Fiat, Amount Asset, Asset, Asset class, Fee, Tax Fiat.

NOTE: written from Bitpanda's documented export layout, not yet checked against a real file. If an import
fails, export the same data in the generic sheet format instead and open an issue with the header line.
"""
from app.importers.base import ParsedTx, guess_class, parse_date, parse_num

BROKER = "Bitpanda"
CLASS_MAP = {"cryptocurrency": "CRYPTO", "metal": "METALS", "stock (derivative)": "STOCKS", "etf (derivative)": "STOCKS", "fiat": "CASH"}


def matches(header: list[str]) -> bool:
    return bool(header) and header[0].strip().strip('"') == "Transaction ID"


def parse(rows: list[list[str]]) -> list[ParsedTx]:
    head = [h.strip() for h in rows[0]]
    idx = {name: i for i, name in enumerate(head)}
    out = []
    for row in rows[1:]:
        g = lambda c: row[idx[c]].strip() if c in idx and idx[c] < len(row) else ""  # noqa: E731
        if not g("Transaction ID"):
            continue
        kind, direction = g("Transaction Type").lower(), g("In/Out").lower()
        asset = g("Asset").upper()
        fiat = abs(parse_num(g("Amount Fiat")))
        qty = abs(parse_num(g("Amount Asset")))
        d = parse_date(g("Timestamp"))
        tax = abs(parse_num(g("Tax Fiat")))
        ext = g("Transaction ID")
        if kind == "deposit" and g("Asset class").lower() == "fiat":
            out.append(ParsedTx(BROKER, d, "DEPOSIT", ext, amount_eur=fiat))
        elif kind == "withdrawal" and g("Asset class").lower() == "fiat":
            out.append(ParsedTx(BROKER, d, "WITHDRAWAL", ext, amount_eur=-fiat))
        elif kind in {"buy", "sell", "transfer", "deposit", "withdrawal", "reward", "staking"}:
            incoming = direction == "incoming" or kind == "buy"
            asset_class = CLASS_MAP.get(g("Asset class").lower(), guess_class(asset))
            out.append(
                ParsedTx(BROKER, d, "BUY" if incoming else "SELL", ext, symbol=asset, asset_class=asset_class,
                         quantity=qty, amount_eur=-fiat if incoming else fiat, tax_withheld_eur=tax)
            )
    return out
