"""The normalised format of the original Google Sheet ('IMPORT Transactions' / 'IMPORT Bitpanda' tabs).

Columns: Date, Asset, Platform, Type, Quantity, Fee, Fee Currency, Price, Price Currency,
FX Rate, Value EUR, Comment[, PositionChange]

Use it for manual assets and to migrate the history from the sheet (File > Download > CSV per tab).
"""
from app.importers.base import CASH_CODES, ParsedTx, guess_class, parse_date, parse_num, row_hash

HEADER = ["Date", "Asset", "Platform", "Type", "Quantity", "Fee", "Fee Currency", "Price", "Price Currency", "FX Rate", "Value EUR", "Comment"]


def matches(header: list[str]) -> bool:
    return [h.strip() for h in header[:12]] == HEADER


def parse(rows: list[list[str]], default_broker: str = "Manual") -> list[ParsedTx]:
    head = [h.strip() for h in rows[0]]
    idx = {name: i for i, name in enumerate(head)}
    out: list[ParsedTx] = []
    for n, row in enumerate(rows[1:], start=2):
        get = lambda col: row[idx[col]].strip() if col in idx and idx[col] < len(row) else ""  # noqa: E731
        if not get("Date") or not get("Asset"):
            continue
        symbol = get("Asset").upper()
        broker = get("Platform") or default_broker
        kind = get("Type").lower()
        qty = parse_num(get("Quantity"))
        change = parse_num(get("PositionChange")) if "PositionChange" in idx and get("PositionChange") else None
        value = abs(parse_num(get("Value EUR")))
        fee_ccy = get("Fee Currency").upper()
        fee = parse_num(get("Fee")) * (parse_num(get("Price")) if fee_ccy and fee_ccy != "EUR" else 1)
        ext = get("Comment") or row_hash(n, *row)
        d = parse_date(get("Date"))

        if symbol in CASH_CODES:
            if kind in {"deposit", "transfer_in"}:
                out.append(ParsedTx(broker, d, "DEPOSIT", ext, amount_eur=value))
            elif kind in {"withdraw", "withdrawal", "transfer_out"}:
                out.append(ParsedTx(broker, d, "WITHDRAWAL", ext, amount_eur=-value))
            elif kind in {"dividend", "interest", "reward"}:
                out.append(ParsedTx(broker, d, "DIVIDEND" if kind == "dividend" else "INTEREST", ext, amount_eur=value))
            # cash legs of trades are implied by the asset leg
            continue

        signed = change if change is not None else (qty if kind in {"buy", "deposit", "transfer_in", "reward"} else -qty)
        if kind in {"dividend", "interest", "reward"} and change is None:
            out.append(ParsedTx(broker, d, "DIVIDEND", ext, symbol=symbol, amount_eur=value))
            continue
        tx_type = "BUY" if signed >= 0 else "SELL"
        out.append(
            ParsedTx(
                broker, d, tx_type, ext,
                symbol=symbol, asset_class=guess_class(symbol), quantity=abs(signed),
                amount_eur=-value if tx_type == "BUY" else value, fee_eur=fee,
            )
        )
    return out
