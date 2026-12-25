"""Trade Republic's official CSV: app > Profile > Account statements > Transaction export.

Columns: datetime, date, account_type, category, type, asset_class, name, symbol (ISIN), shares, price, amount, fee,
tax, currency, original_amount, original_currency, fx_rate, description, transaction_id, counterparty_name, ...

Money in is positive, money out negative, also for fee and tax; the cash effect of a row is amount + fee + tax.

NOTE: Trade Republic does not document this format. The mapping follows published descriptions of real exports and is
not yet checked against a real file. Row types it does not know (e.g. splits) are counted in ParsedTxs.skipped, so the
user is told about them instead of getting wrong numbers.
"""
import re

from app.importers.base import ParsedTx, ParsedTxs, parse_date, parse_num, row_hash

BROKER = "Trade Republic"
REQUIRED = {"date", "type", "asset_class", "symbol", "shares", "amount", "transaction_id"}
CLASS_MAP = {"CRYPTO": "CRYPTO"}  # stocks, funds, bonds and derivatives all count as STOCKS
CASH_MOVES = {"CUSTOMER_INBOUND", "CUSTOMER_INPAYMENT", "TRANSFER_IN", "TRANSFER_OUT", "CARD_TRANSACTION",
              "CARD_TRANSACTION_INTERNATIONAL", "BENEFITS_SAVEBACK"}
INCOME = {"DIVIDEND": "DIVIDEND", "DISTRIBUTION": "DIVIDEND", "INTEREST_PAYMENT": "INTEREST"}
CRYPTO_ISIN = re.compile(r"^XF000([A-Z]{2,5})\d+$")  # Trade Republic's own ids for coins, e.g. XF000BTC0017


def matches(header: list[str]) -> bool:
    return REQUIRED <= {h.strip().lower() for h in header}


def parse(rows: list[list[str]]) -> ParsedTxs:
    idx = {h.strip().lower(): i for i, h in enumerate(rows[0])}
    entries: list[tuple[str, ParsedTx]] = []
    out = ParsedTxs()
    for row in rows[1:]:
        get = lambda col: row[idx[col]].strip() if col in idx and idx[col] < len(row) else ""  # noqa: E731
        kind = get("type").upper()
        if not get("date") or not kind:
            continue
        if get("currency").upper() not in {"", "EUR"}:
            out.skip(f"{kind} in {get('currency')}")
            continue
        amount, fee, tax = (parse_num(get(c)) for c in ("amount", "fee", "tax"))
        shares = abs(parse_num(get("shares")))
        symbol = get("symbol").upper()
        if coin := CRYPTO_ISIN.match(symbol):
            symbol = coin.group(1)
        tx = ParsedTx(BROKER, parse_date(get("date")), "", f"{get('transaction_id') or row_hash(*row)}:{kind}",
                      fee_eur=-fee, tax_withheld_eur=-tax)
        if kind in {"BUY", "SELL", "FREE_RECEIPT"} and symbol and shares:
            # Subscriptions and securities transferred in have no amount: value them at the given price.
            value = abs(amount) or shares * parse_num(get("price"))
            tx.type = "SELL" if kind == "SELL" else "BUY"
            tx.quantity, tx.amount_eur = shares, round(value if kind == "SELL" else -value, 2)
        elif kind in INCOME:
            tx.type, tx.amount_eur = INCOME[kind], amount
        elif kind in CASH_MOVES:
            tx.type, tx.amount_eur = "DEPOSIT" if amount >= 0 else "WITHDRAWAL", amount
        elif kind == "TAX_OPTIMIZATION":
            tx.type, tx.amount_eur = "TAX", amount + tax
        else:
            out.skip(kind)
            continue
        if symbol and tx.type in {"BUY", "SELL", "DIVIDEND"}:
            tx.symbol, tx.name = symbol, get("name")
            tx.asset_class = CLASS_MAP.get(get("asset_class").upper(), "STOCKS")
        entries.append((get("datetime") or get("date"), tx))
    out.extend(tx for _, tx in sorted(entries, key=lambda e: e[0]))  # oldest first, whatever order the file has
    return out
