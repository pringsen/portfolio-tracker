"""Bitpanda public API sync (https://docs.public.bitpanda.com).

Uses the new API at api.public.bitpanda.com. The legacy api.bitpanda.com/v1 API is shut down on 31 January 2027.
Needs an API key with the scopes `transaction` (operations history) and `balance` (portfolio and prices).

What a sync does:
1. GET /v1/operations (paged, from the last sync minus a safety overlap) and turn each operation into
   BUY / SELL / DEPOSIT / WITHDRAWAL transactions. Quantities are netted per operation and asset, so moves between
   your own wallets (e.g. MAIN -> STAKING) cancel out and are not recorded.
2. GET /v1/portfolio and set each held asset's EUR price from Bitpanda's own valuation
   (currency_balance / balance), and compare Bitpanda's balance with the quantity the app computes. An asset the app
   still holds but Bitpanda no longer lists counts as a balance of zero. Its fiat balances become the broker's cash account.

Mapping notes (the API does not document its operation_type values, so the mapping only looks at amounts):
- only transactions with status BOOKED_BALANCE_CHANGED count;
- fiat in or out with no asset leg is a DEPOSIT / WITHDRAWAL;
- an asset leg is a BUY when it comes in and a SELL when it goes out. Its EUR value is the fiat leg of the same
  operation when there is one, otherwise quantity × trade.rate × trade.to_eur_rate, otherwise 0
  (rewards, staking income, airdrops and transfers from outside wallets come in at zero cost);
- a fee taken in the asset itself is a FEE with a quantity, see _asset_fee();
- staking rewards are reported before Bitpanda's commission, which is in fee_amount: only the rest reaches the wallet, so
  only the rest is recorded, see _withheld(). The same goes for other arrivals with a fee.
"""
from __future__ import annotations

import os
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

import httpx
from sqlalchemy.orm import Session

from app import ingest, portfolio, price_choice
from app.importers.base import ParsedTx, guess_class
from app.db import current_user_id
from app.models import Asset, Broker, Transaction, User, utcnow

BROKER = "Bitpanda"
BASE_URL = os.environ.get("BITPANDA_API_URL", "https://api.public.bitpanda.com")
BOOKED = "BOOKED_BALANCE_CHANGED"
OVERLAP = timedelta(days=3)  # re-read a few days on each sync; duplicates are dropped by external id
LAST_SYNC_KEY = "bitpanda_last_sync"
KEY_SETTING = "bitpanda_api_key"  # per-user key, entered in the app
MISMATCH_SETTING = "bitpanda_mismatches"  # symbols whose balance differed in the last sync, comma-separated
HISTORY_KEY = "bitpanda_history_version"
HISTORY_VERSION = "3"  # raise it when operations are mapped differently: the next sync then re-reads the whole history
STATE_SETTING = "bitpanda_state"  # did the key in use work last time? "ok" or "error: <message>"
TYPE_MAP = {"CRYPTO": "CRYPTO", "METAL": "METALS", "COMMODITY": "METALS", "STOCK": "STOCKS", "ETF": "STOCKS",
            "ETC": "STOCKS", "SECURITY": "STOCKS", "EQUITY_SECURITY": "STOCKS", "INDEX": "CRYPTO", "FIAT": "CASH"}


class BitpandaError(RuntimeError):
    """Shown to the user as the sync's error message."""


def api_key(session: Session) -> str:
    """The user's own key from the app, or BITPANDA_API_KEY from the environment for the owner account."""
    if key := portfolio.settings(session).get(KEY_SETTING, "").strip():
        return key
    user = session.get(User, current_user_id(session))
    return os.environ.get("BITPANDA_API_KEY", "").strip() if user and user.is_owner else ""


def record_state(session: Session, ok: bool, message: str = "") -> None:
    """Remember whether the key in use worked, so the integrations list can show it. Commits."""
    portfolio.set_setting(session, STATE_SETTING, "ok" if ok else f"error: {message}"[:250])
    session.commit()


@dataclass
class AssetInfo:
    symbol: str
    name: str = ""
    asset_class: str = "CRYPTO"
    fiat: bool = False


@dataclass
class SyncResult:
    operations: int = 0
    added: int = 0
    duplicates: int = 0
    skipped: int = 0
    prices_updated: int = 0
    cash_eur: float | None = None  # None: Bitpanda reported no fiat balance
    mismatches: list[dict] = field(default_factory=list)
    since: str | None = None


class Client:
    def __init__(self, key: str, transport: httpx.BaseTransport | None = None, base_url: str = BASE_URL):
        if not key:
            raise BitpandaError("No Bitpanda API key. Add yours under Settings → Integrations (scopes: transaction, balance).")
        self.http = httpx.Client(base_url=base_url, headers={"x-api-key": key, "accept": "application/json"},
                                 timeout=30, transport=transport)

    def get(self, path: str, **params) -> dict:
        params = {k: v for k, v in params.items() if v is not None}
        for attempt in range(5):
            r = self.http.get(path, params=params)
            if r.status_code == 429 and attempt < 4:
                time.sleep(min(float(r.headers.get("Retry-After", "1") or 1), 10))
                continue
            if r.status_code == 401:
                raise BitpandaError("Bitpanda rejected the API key (401). Check that it is valid and has the "
                                    "'transaction' and 'balance' scopes.")
            if r.status_code >= 400:
                raise BitpandaError(f"Bitpanda API error {r.status_code} on {path}: {r.text[:200]}")
            return r.json()
        raise BitpandaError("Bitpanda rate limit hit repeatedly, try again in a minute.")

    def paged(self, path: str, **params) -> list[dict]:
        out, cursor = [], None
        while True:
            page = self.get(path, cursor=cursor, page_size=100, **params)
            out.extend(page.get("data") or [])
            cursor = page.get("next_cursor")
            if not page.get("has_next_page") or not cursor:
                return out

    def close(self) -> None:
        self.http.close()


def _num(money: dict | str | None) -> float:
    if isinstance(money, dict):
        money = money.get("value")
    try:
        return float(money) if money not in (None, "") else 0.0
    except ValueError:
        return 0.0


def _date(ts: str | None) -> date:
    if not ts:
        return date.today()
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).date()


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _fallback_class(symbol: str, isin: str) -> str:
    """For a type that TYPE_MAP doesn't know (the API doesn't document them): without an ISIN it is not a stock."""
    if isin:
        return "STOCKS"
    guess = guess_class(symbol)
    return "CRYPTO" if guess == "STOCKS" else guess


def load_assets(client: Client, ids: set[str]) -> dict[str, AssetInfo]:
    """Look up symbols for asset and currency UUIDs. Fiat currencies come from /v1/currencies."""
    info: dict[str, AssetInfo] = {}
    for c in client.get("/v1/currencies").get("data") or []:
        info[c["id"]] = AssetInfo(symbol=(c.get("symbol") or "").upper(), name=c.get("name") or "", asset_class="CASH", fiat=True)
    missing = sorted(i for i in ids if i and i not in info)
    for start in range(0, len(missing), 50):
        for a in client.paged("/v1/assets", id=",".join(missing[start:start + 50])):
            kind = (a.get("type") or "").upper()
            symbol = (a.get("symbol") or "").upper()
            isin = (a.get("isin") or "").upper()
            asset_class = TYPE_MAP.get(kind) or _fallback_class(symbol, isin)
            # Stocks and ETFs are keyed by ISIN elsewhere in the app (Flatex), so the same fund shares one price.
            key = isin if asset_class == "STOCKS" and isin else symbol
            info[a["id"]] = AssetInfo(symbol=key or a["id"], name=a.get("name") or symbol, asset_class=asset_class,
                                      fiat=kind == "FIAT")
    for i in ids:
        info.setdefault(i, AssetInfo(symbol=i, asset_class="CRYPTO"))  # unknown to /v1/assets: keep the UUID
    return info


def _tx_asset_id(t: dict) -> str:
    return t.get("asset_id") or (t.get("asset_amount") or {}).get("asset_id") or t.get("currency_id") or ""


def _position_id(p: dict) -> str:
    """What a position of /v1/portfolio is in. A fiat position has only a currency_id. An asset may have both, so asset_id comes first."""
    balance = p.get("balance") if isinstance(p.get("balance"), dict) else {}
    return p.get("asset_id") or balance.get("asset_id") or p.get("currency_id") or balance.get("currency_id") or ""


def _asset_fee(t: dict) -> tuple[str, float]:
    """(asset id, quantity) of a fee that left the wallet on top of asset_amount, or ("", 0).

    Two cases: a fee paid in BEST is its own `trading_premium` operation with asset_amount 0, and a withdrawal has its
    network fee next to the amount sent. For an ordinary trade asset_amount is already what the wallet changed by.
    """
    fee = t.get("fee_amount")
    qty = abs(_num(fee))
    if not qty or (t.get("flow") or "").upper() != "OUTGOING" or (t.get("trade") and _num(t.get("asset_amount"))):
        return "", 0.0
    return (fee.get("asset_id") if isinstance(fee, dict) else "") or _tx_asset_id(t), qty


def _withheld(t: dict) -> float:
    """The part of an incoming asset_amount that Bitpanda kept as its fee, e.g. the commission on a staking reward."""
    fee = t.get("fee_amount")
    qty = abs(_num(fee))
    fee_asset = (fee.get("asset_id") if isinstance(fee, dict) else "") or _tx_asset_id(t)
    if (t.get("flow") or "").upper() != "INCOMING" or t.get("trade") or fee_asset != _tx_asset_id(t):
        return 0.0
    return qty if qty < abs(_num(t.get("asset_amount"))) else 0.0


def _booked(t: dict) -> bool:
    status = t.get("status")
    if status:
        return status == BOOKED
    return str((t.get("asset_balance_after") or {}).get("value", "")) != "-1"  # before API 1.0.22


def operation_to_txs(op: dict, assets: dict[str, AssetInfo]) -> list[ParsedTx]:
    """Turn one Bitpanda operation into ParsedTx records, netting its legs per asset."""
    txs = [t for t in op.get("transactions") or [] if _booked(t)]
    if not txs:
        return []
    op_id = op["operation_id"]
    when = min(_date(t.get("credited_at")) for t in txs)
    qty: dict[str, float] = defaultdict(float)
    fees: dict[str, float] = defaultdict(float)  # quantities paid as a fee in the asset itself
    fiat_eur = 0.0
    fee_eur = 0.0
    trade_value: dict[str, float] = defaultdict(float)  # asset -> EUR value from trade rates
    seen_trades: set[str] = set()
    for t in txs:
        aid = _tx_asset_id(t)
        info = assets.get(aid) or AssetInfo(symbol=aid)
        sign = 1 if (t.get("flow") or "").upper() == "INCOMING" else -1
        amount = abs(_num(t.get("asset_amount"))) * sign
        fee_id, fee_qty = _asset_fee(t)
        fee_info = assets.get(fee_id) or AssetInfo(symbol=fee_id)
        if fee_qty and not fee_info.fiat:
            fees[fee_info.symbol] += fee_qty
        trade = t.get("trade") or {}
        to_eur = _num(trade.get("to_eur_rate")) or 1.0
        if info.fiat:
            fiat_eur += amount * (to_eur if info.symbol != "EUR" else 1.0)
        else:
            qty[info.symbol] += amount - _withheld(t)
            if trade.get("rate"):
                trade_value[info.symbol] += abs(amount) * _num(trade.get("rate")) * to_eur
        if trade.get("trade_id") and trade["trade_id"] not in seen_trades:
            seen_trades.add(trade["trade_id"])
            fee_eur += abs(_num(trade.get("fee"))) * to_eur

    by_symbol = {i.symbol: i for i in assets.values()}
    legs = {s: q for s, q in qty.items() if abs(q) > 1e-12}
    # No fee_eur here: the EUR value of a trade's fee is already on the trade itself.
    out = [ParsedTx(BROKER, when, "FEE", f"{op_id}:{s}:fee", symbol=s, name=by_symbol[s].name if s in by_symbol else "",
                    asset_class=by_symbol[s].asset_class if s in by_symbol else "CRYPTO", quantity=q)
           for s, q in sorted(fees.items())]
    if not legs:
        if abs(fiat_eur) > 1e-9:
            kind = "DEPOSIT" if fiat_eur > 0 else "WITHDRAWAL"
            out.append(ParsedTx(BROKER, when, kind, f"{op_id}:fiat", amount_eur=round(fiat_eur, 2)))
        return out
    for i, (symbol, q) in enumerate(sorted(legs.items())):
        info = by_symbol.get(symbol) or AssetInfo(symbol=symbol)
        if len(legs) == 1 and abs(fiat_eur) > 1e-9:
            value = abs(fiat_eur)
        else:
            value = trade_value.get(symbol, 0.0)
        incoming = q > 0
        out.append(ParsedTx(BROKER, when, "BUY" if incoming else "SELL", f"{op_id}:{symbol}", symbol=symbol,
                            name=info.name, asset_class=info.asset_class, quantity=abs(q),
                            amount_eur=round(-value if incoming else value, 2),
                            fee_eur=round(fee_eur, 2) if i == 0 else 0.0))
    return out


def _store_cash(session: Session, positions: list[dict], assets: dict[str, AssetInfo], day: date) -> float | None:
    """Keep the fiat balance Bitpanda reports, in EUR, as the cash account, and return it (None: never reported). See portfolio.cash.

    Adding up the trades instead would drift: the two sides of a swap differ by its fee, which never was cash.
    """
    broker = session.query(Broker).filter_by(name=BROKER).one_or_none()
    fiat = [p for p in positions if (info := assets.get(_position_id(p))) and info.fiat]
    if broker is None or (not fiat and broker.cash_eur is None):
        return None  # not known, which is not the same as zero
    total = 0.0
    for p in fiat:
        euro = assets[_position_id(p)].symbol == "EUR"
        total += _num(p.get("balance") if euro else p.get("currency_balance"))
    broker.cash_eur, broker.cash_on = round(total, 2), day
    return broker.cash_eur


def sync(session: Session, client: Client, full: bool = False) -> SyncResult:
    cfg = portfolio.settings(session)
    full = full or cfg.get(HISTORY_KEY) != HISTORY_VERSION
    since = None
    if not full and cfg.get(LAST_SYNC_KEY):
        since = datetime.fromisoformat(cfg[LAST_SYNC_KEY]) - OVERLAP
    started = datetime.now(timezone.utc)
    ops = client.paged("/v1/operations", **({"from": _iso(since)} if since else {}))
    positions = client.get("/v1/portfolio").get("data") or []

    ids = {_tx_asset_id(t) for op in ops for t in op.get("transactions") or []}
    ids |= {_asset_fee(t)[0] for op in ops for t in op.get("transactions") or []}
    ids |= {_position_id(p) for p in positions}
    assets = load_assets(client, {i for i in ids if i})

    result = SyncResult(operations=len(ops), since=since.date().isoformat() if since else None)
    parsed: list[ParsedTx] = []
    for op in ops:
        txs = operation_to_txs(op, assets)
        result.skipped += 0 if txs else 1
        parsed.extend(txs)
    result.added, result.duplicates = ingest.store(session, parsed, source="api")
    if full:  # rows from an earlier version may have been recorded with another quantity
        quantities = {p.external_id: p.quantity for p in parsed}
        for t in session.query(Transaction).join(Broker).filter(Broker.name == BROKER):
            if not t.imported and t.external_id in quantities and abs(t.quantity - quantities[t.external_id]) > 1e-12:
                t.quantity = quantities[t.external_id]
        session.flush()

    held = {(h["symbol"]): h["quantity"] for h in portfolio.holdings(session) if h["broker"] == BROKER}
    by_symbol = {a.symbol: a for a in session.query(Asset)}
    for info in assets.values():  # coins that earlier versions filed under STOCKS
        asset = by_symbol.get(info.symbol)
        if asset and asset.asset_class == "STOCKS" and not info.fiat:
            asset.asset_class = info.asset_class
    result.cash_eur = _store_cash(session, positions, assets, started.date())
    listed: set[str] = set()
    for p in positions:
        info = assets.get(_position_id(p))
        if not info or info.fiat:
            continue
        listed.add(info.symbol)
        balance, value = _num(p.get("balance")), _num(p.get("currency_balance"))
        asset = by_symbol.get(info.symbol)
        if asset and balance > 0 and value > 0 and price_choice.may_set(asset, price_choice.BITPANDA, now := utcnow()):
            price_choice.set_price(asset, value / balance, now, price_choice.BITPANDA)
            result.prices_updated += 1
        ours = held.get(info.symbol, 0.0)
        if abs(ours - balance) > max(1e-8, abs(balance) * 1e-6):
            result.mismatches.append({"symbol": info.symbol, "bitpanda": balance, "app": round(ours, 10)})
    for symbol in sorted(held.keys() - listed):
        if abs(held[symbol]) > 1e-8:
            result.mismatches.append({"symbol": symbol, "bitpanda": 0.0, "app": round(held[symbol], 10)})
    portfolio.set_setting(session, MISMATCH_SETTING, ",".join(m["symbol"] for m in result.mismatches)[:256])
    portfolio.set_setting(session, HISTORY_KEY, HISTORY_VERSION)
    portfolio.set_setting(session, LAST_SYNC_KEY, started.isoformat())
    session.commit()
    return result


def run_sync(session: Session, full: bool = False, transport: httpx.BaseTransport | None = None) -> SyncResult:
    client = Client(api_key(session), transport=transport)
    try:
        result = sync(session, client, full=full)
        record_state(session, True)
        return result
    except (BitpandaError, httpx.HTTPError) as exc:
        session.rollback()
        record_state(session, False, str(exc) if isinstance(exc, BitpandaError) else f"Could not reach Bitpanda: {exc}")
        raise
    finally:
        client.close()


TEST_TIMEOUT_S = 10.0


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    status: int = 0  # HTTP status, 0 if Bitpanda was not reached


def _check(http: httpx.Client, name: str, path: str, scope: str, describe) -> Check:
    try:
        r = http.get(path, params={"page_size": 1} if path == "/v1/operations" else None)
    except httpx.TimeoutException:
        return Check(name, False, f"No answer from {http.base_url.host} within {TEST_TIMEOUT_S:.0f} s.")
    except httpx.HTTPError as exc:
        return Check(name, False, f"Could not reach {http.base_url.host}: {exc}. Check the server's internet access or DNS.")
    fail = lambda detail: Check(name, False, detail, r.status_code)  # noqa: E731
    if r.status_code == 401:
        return fail("Bitpanda rejected the key (401). It may be mistyped, revoked or expired.")
    if r.status_code == 403:
        return fail(f"The key is valid but lacks the '{scope}' scope (403). Create a key with it.")
    if r.status_code == 429:
        return fail("Bitpanda's rate limit was hit (429). Wait a minute and test again.")
    if r.status_code >= 400:
        return fail(f"Bitpanda answered {r.status_code}: {r.text[:200]}")
    try:
        return Check(name, True, describe(r.json()), r.status_code)
    except ValueError:
        return fail(f"Bitpanda answered {r.status_code} but not with JSON.")



def check_key(key: str, transport: httpx.BaseTransport | None = None, base_url: str = BASE_URL) -> dict:
    """Check a key without changing anything: can it read balances and transactions?

    Never raises for API or network problems; every outcome comes back as a list of checks with a message.
    """
    key = key.strip()
    if not key:
        return {"ok": False, "checks": [], "message": "No key to test. Paste one, or save one first."}
    with httpx.Client(base_url=base_url, headers={"x-api-key": key, "accept": "application/json"},
                      timeout=TEST_TIMEOUT_S, transport=transport) as http:
        first = _check(http, "Balance scope", "/v1/portfolio", "balance",
                       lambda j: f"Reads your portfolio: {len(j.get('data') or [])} positions.")
        checks = [first]
        # A 401 or a network failure means the second call can only fail the same way.
        if first.ok or first.status == 403:
            checks.append(_check(http, "Transaction scope", "/v1/operations", "transaction",
                                 lambda j: "Reads your transaction history." + (
                                     "" if j.get("data") else " No transactions yet.")))
    ok = all(c.ok for c in checks)
    failed = [c.detail for c in checks if not c.ok]
    if ok:
        message = "The key works. Sync can read balances and transactions."
    elif len(failed) < len(checks):
        message = "The key only partly works. Sync needs both scopes, see below."
    else:
        message = " ".join(dict.fromkeys(failed))
    return {"ok": ok, "checks": [c.__dict__ for c in checks], "message": message}
