"""Bitcoin and Ethereum wallets, read from the public blockchains. Read-only: only public addresses are ever stored.

Each wallet is one Wallet row plus a broker of its own, so its coins show up like those at any other broker.

Where the data comes from:
- Bitcoin: mempool.space, or any server with the same (Esplora) API, set with BITCOIN_API_URL. For an extended public
  key the addresses are derived here, so the service sees single addresses but never the key.
- Ethereum: Etherscan's V2 API, which needs a (free) key. Only ETH itself is read, no tokens.
- Prices in EUR: Kraken's public candles. Kraken learns nothing about the wallet.

Mapping: coins that arrive are a BUY and coins that leave a SELL, both without an EUR amount, because the chain doesn't
know one. The network fee is a FEE with a quantity. A BUY carries the market value of that day in cost_eur; portfolio
uses it as the cost unless the coins came from another of the user's accounts, then the cost moves along with them.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import date, datetime, timezone

import httpx
from embit import bip32, script
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app import documents, ingest, portfolio, price_choice, transactions
from app.importers.base import ParsedTx
from app.models import Asset, Broker, CoinNote, CoinOrigin, Transaction, TxType, Wallet, utcnow

BITCOIN_API_URL = os.environ.get("BITCOIN_API_URL", "").strip().rstrip("/") or "https://mempool.space/api"
ETHERSCAN_URL = "https://api.etherscan.io/v2/api"
KRAKEN_URL = "https://api.kraken.com/0/public/OHLC"
ETHERSCAN_KEY = "etherscan_api_key"  # setting, per user

GAP_LIMIT = 20  # wallets never leave more unused addresses in a row than this
MAX_TXS = 5000  # per address or wallet; more than this is an exchange's address, not a person's
ETHERSCAN_PAGE = 1000  # most records per request on the free plan
BLOCK_OVERLAP = 100  # re-read about 20 minutes, in case the chain's last blocks were replaced
MAX_INPUTS = 50  # a transaction that collects more payments than this belongs to an exchange, whose coins say nothing about yours
MAX_LOOKUPS = 200  # transactions to look up per sync when tracing where coins came from; the next sync goes on
PAUSE_S = {"mempool": 0.1, "etherscan": 0.35, "kraken": 0.0}  # between two requests, to stay below the services' limits


@dataclass(frozen=True)
class Chain:
    name: str
    symbol: str
    kraken_pair: str


CHAINS = {"bitcoin": Chain("Bitcoin", "BTC", "XBTEUR"), "ethereum": Chain("Ethereum", "ETH", "ETHEUR")}


class WalletError(ValueError):
    """Shown to the user."""


# ---- what the user pastes ----

SECRET_WARNING = ("This looks like a private key or recovery phrase. It was not saved. Never enter it in any app or website: "
                  "whoever has it can take your coins. Paste a public address instead.")
_SECRET = re.compile(r"^(?:[xyzYZtuv]prv\w+|[5KL][1-9A-HJ-NP-Za-km-z]{50,51}|6P[1-9A-HJ-NP-Za-km-z]{56}|(?:0x)?[0-9a-fA-F]{64})$")
_EXTENDED = re.compile(r"^[xyzYZtuvUV]pub[1-9A-HJ-NP-Za-km-z]+$")


def looks_secret(text: str) -> bool:
    words = text.split()
    return len(words) >= 12 and all(re.fullmatch(r"[^\W\d_]+", w) for w in words) or bool(_SECRET.match(text.strip()))


def clean_address(chain: str, text: str) -> str:
    """The address or extended public key in its canonical form. Raises WalletError if it isn't one."""
    if looks_secret(text):
        raise WalletError(SECRET_WARNING)
    text = text.strip()
    if not text:
        raise WalletError("Paste an address first.")
    is_eth = bool(re.fullmatch(r"0x[0-9a-fA-F]{40}", text))
    if chain == "ethereum":
        if text.lower().endswith(".eth"):
            raise WalletError("ENS names don't work here. Paste the address itself, it starts with 0x.")
        if not is_eth:
            raise WalletError("This is not an Ethereum address. It starts with 0x and has 42 characters.")
        return text.lower()
    if is_eth:
        raise WalletError("This is an Ethereum address. Add it as an Ethereum wallet instead.")
    if _EXTENDED.match(text):
        if text[0] in "YZ":
            raise WalletError("Keys of multi-signature wallets (Ypub, Zpub) are not supported. Add the addresses one by one.")
        if text[0] not in "xyz":
            raise WalletError("This key belongs to a Bitcoin test network.")
        try:
            bip32.HDKey.from_string(text)
        except Exception:
            raise WalletError("This extended public key is not valid. Check that it was copied completely.") from None
        return text
    if text.lower().startswith("bc1"):
        text = text.lower()
    try:
        if script.address_to_scriptpubkey(text).address() != text:
            raise ValueError
    except Exception:
        raise WalletError("This is not a Bitcoin address or extended public key (xpub, ypub, zpub). "
                          "Check that it was copied completely.") from None
    return text


def short(address: str) -> str:
    return f"{address[:8]}…{address[-6:]}"


# ---- the services ----

class Http:
    """GET with pacing, retries and errors people can read."""

    def __init__(self, transport: httpx.BaseTransport | None = None):
        self.client = httpx.Client(timeout=30, transport=transport, headers={"accept": "application/json"})

    def __enter__(self) -> Http:
        return self

    def __exit__(self, *_) -> None:
        self.client.close()

    def get(self, service: str, url: str, **params):
        host = httpx.URL(url).host
        for attempt in range(5):
            time.sleep(PAUSE_S[service])
            try:
                r = self.client.get(url, params=params or None)
            except httpx.HTTPError as exc:
                raise WalletError(f"Could not reach {host} ({type(exc).__name__}).") from exc
            if r.status_code != 429:
                break
            wait = r.headers.get("Retry-After", "")
            time.sleep(min(int(wait) if wait.isdigit() else 2 ** attempt, 20))
        if r.status_code == 429:
            raise WalletError(f"{host} is limiting requests at the moment. The next sync tries again.")
        if r.status_code >= 400:
            raise WalletError(f"{host} answered with error {r.status_code}.")
        try:
            return r.json()
        except ValueError:
            raise WalletError(f"{host} did not answer with JSON.") from None

    def etherscan(self, key: str, action: str, address: str, **params):
        if not key:
            raise WalletError("An Etherscan API key is needed to read Ethereum.")
        for attempt in range(4):
            body = self.get("etherscan", ETHERSCAN_URL, chainid=1, module="account", action=action, address=address,
                            apikey=key, **params)
            result = body.get("result") if isinstance(body, dict) else None
            # "No transactions found" also has status 0, but with an empty list.
            if isinstance(result, list) or (isinstance(body, dict) and body.get("status") == "1"):
                return result
            if "rate limit" not in str(result).lower():
                break
            time.sleep(2 ** attempt)
        if "invalid api key" in str(result).lower():
            raise WalletError("Etherscan rejected the API key. Check it; a new key can take a few minutes to work.")
        raise WalletError(f"Etherscan answered: {str(result)[:150]}")


class Prices:
    """EUR prices of one coin: daily for about the last two years, weekly before that."""

    def __init__(self, http: Http, chain: Chain):
        self.http, self.chain = http, chain
        self.candles: dict[int, list[tuple[date, float]]] = {}

    def _load(self, interval: int) -> list[tuple[date, float]]:
        if interval not in self.candles:
            body = self.http.get("kraken", KRAKEN_URL, pair=self.chain.kraken_pair, interval=interval)
            rows = next((v for k, v in (body.get("result") or {}).items() if k != "last"), [])
            if body.get("error") or not rows:
                raise WalletError(f"Kraken has no {self.chain.symbol} price at the moment: {', '.join(body.get('error') or [])}")
            self.candles[interval] = [(datetime.fromtimestamp(int(c[0]), timezone.utc).date(), float(c[4])) for c in rows]
        return self.candles[interval]

    def latest(self) -> float:
        return self._load(1440)[-1][1]

    def on(self, day: date) -> float:
        """Closing price of the day (or week) that the date is in; 0 if it is from before Kraken's history."""
        for interval in (1440, 10080):
            candles = self._load(interval)
            if day >= candles[0][0]:
                return candles[bisect_right(candles, day, key=lambda c: c[0]) - 1][1]
        return 0.0


# ---- reading a chain ----

@dataclass
class Move:
    kind: str  # BUY | SELL | FEE
    day: date
    ref: str
    quantity: float


@dataclass
class Reading:
    moves: list[Move]
    balance: float
    cursor: dict  # stored with the wallet, so that the next sync only reads what is new
    addresses: set[str] = field(default_factory=set)


def _day(timestamp) -> date:
    return datetime.fromtimestamp(int(timestamp), timezone.utc).date()


_SCRIPTS = {
    "p2pkh": script.p2pkh,
    "p2sh-p2wpkh": lambda key: script.p2sh(script.p2wpkh(key)),
    "p2wpkh": script.p2wpkh,
    "p2tr": script.p2tr,
}
# Ledger and others export every account as "xpub", so for those each address type is tried.
_KEY_SCRIPTS = {"x": tuple(_SCRIPTS), "y": ("p2sh-p2wpkh",), "z": ("p2wpkh",)}


def _btc_stats(http: Http, address: str) -> tuple[int, int]:
    """(number of confirmed transactions, balance in satoshi)"""
    stats = http.get("mempool", f"{BITCOIN_API_URL}/address/{address}")["chain_stats"]
    return stats["tx_count"], stats["funded_txo_sum"] - stats["spent_txo_sum"]


def _btc_used(http: Http, address: str) -> dict[str, tuple[int, int]]:
    """Every address of the wallet that was used, with _btc_stats."""
    if not _EXTENDED.match(address):
        return {address: _btc_stats(http, address)}
    account = bip32.HDKey.from_string(address)
    used: dict[str, tuple[int, int]] = {}
    for kind in _KEY_SCRIPTS[address[0]]:
        for branch in (0, 1):  # addresses to receive on, addresses for change
            chain, index, unused, found = account.derive([branch]), 0, 0, False
            while unused < GAP_LIMIT:
                a = _SCRIPTS[kind](chain.derive([index])).address()
                stats = _btc_stats(http, a)
                index += 1
                unused = 0 if stats[0] else unused + 1
                if stats[0]:
                    used[a], found = stats, True
            if not found:
                break  # nothing was ever received on this type, so there is no change either
    return used


def btc_moves(tx: dict, own: set[str]) -> list[Move]:
    """What one transaction (Esplora format) did to a wallet that consists of the addresses in `own`."""
    day, txid = _day(tx["status"]["block_time"]), tx["txid"]
    spent = [i["prevout"] for i in tx["vin"] if (i.get("prevout") or {}).get("scriptpubkey_address") in own]
    outputs = [(n, o["value"], o.get("scriptpubkey_address") in own) for n, o in enumerate(tx["vout"])]
    if not spent:
        return [Move("BUY", day, f"{txid}:{n}", v / 1e8) for n, v, mine in outputs if mine and v]
    if len(spent) == len(tx["vin"]):
        out = [Move("SELL", day, f"{txid}:{n}", v / 1e8) for n, v, mine in outputs if not mine and v]
        return out + ([Move("FEE", day, f"{txid}:fee", tx["fee"] / 1e8)] if tx["fee"] else [])
    # Paid together with someone else (e.g. a coinjoin): who paid which part of the fee is unknown, only the sum is sure.
    net = sum(v for _, v, mine in outputs if mine) - sum(i["value"] for i in spent)
    return [Move("BUY" if net > 0 else "SELL", day, f"{txid}:net", abs(net) / 1e8)] if net else []


def read_bitcoin(http: Http, address: str, cursor: dict) -> Reading:
    used = _btc_used(http, address)
    if sum(n for n, _ in used.values()) > MAX_TXS:
        raise WalletError(f"This has more than {MAX_TXS:,} transactions, so it looks like the address of an exchange or a service.")
    seen = cursor.get("tx_counts", {})
    txs: dict[str, dict] = {}
    for a, (count, _) in used.items():
        if seen.get(a) == count:
            continue
        url, last, got = f"{BITCOIN_API_URL}/address/{a}/txs/chain", "", 0
        while got < count:
            page = http.get("mempool", f"{url}/{last}" if last else url)
            if not page:
                break
            txs.update((t["txid"], t) for t in page)
            got, last = got + len(page), page[-1]["txid"]
    own = set(used)
    return Reading([m for t in txs.values() for m in btc_moves(t, own)], sum(b for _, b in used.values()) / 1e8,
                   {"tx_counts": {a: n for a, (n, _) in used.items()}}, own)


def btc_origins(http: Http, txid: str, seen: dict[str, dict]) -> list[tuple[date, float, str]]:
    """The payments whose coins a transaction passed on: day, quantity and txid:n of each. Empty if that leads nowhere."""
    def tx(ref: str) -> dict:
        if ref not in seen:
            seen[ref] = http.get("mempool", f"{BITCOIN_API_URL}/tx/{ref}")
        return seen[ref]

    inputs = tx(txid)["vin"]
    if len(inputs) > MAX_INPUTS or any(i.get("is_coinbase") or not i.get("prevout") for i in inputs):
        return []
    return [(_day(tx(i["txid"])["status"]["block_time"]), i["prevout"]["value"] / 1e8, f"{i['txid']}:{i['vout']}") for i in inputs]


def _record(row: dict) -> dict:
    return {k: v for k, v in row.items() if k != "confirmations"}  # grows between two requests


def _etherscan_all(http: Http, key: str, action: str, address: str, start: int) -> list[dict]:
    """All records from a block on, oldest first. Goes on by block, as Etherscan limits how far one can page."""
    rows: list[dict] = []
    while True:
        page = http.etherscan(key, action, address, startblock=start, endblock=9_999_999_999, page=1, offset=ETHERSCAN_PAGE, sort="asc")
        known = [_record(r) for r in rows if int(r["blockNumber"]) >= start]
        rows += [r for r in page if _record(r) not in known]
        if len(page) < ETHERSCAN_PAGE:
            return rows
        if len(rows) > MAX_TXS:
            raise WalletError(f"This has more than {MAX_TXS:,} transactions, so it looks like the address of an exchange or a service.")
        last = int(page[-1]["blockNumber"])
        if last <= start:
            raise WalletError("Etherscan returned more records for one block than can be read.")
        start = last


def read_ethereum(http: Http, address: str, cursor: dict, key: str) -> Reading:
    start = max(cursor.get("block", 0) - BLOCK_OVERLAP, 0)
    balance = int(http.etherscan(key, "balance", address, tag="latest")) / 1e18
    normal = _etherscan_all(http, key, "txlist", address, start)
    internal = _etherscan_all(http, key, "txlistinternal", address, start)
    staking = _etherscan_all(http, key, "txsBeaconWithdrawal", address, start)
    moves: list[Move] = []

    def transfer(t: dict, ref: str) -> None:
        sender, to, value = t["from"].lower(), (t.get("to") or t.get("contractAddress") or "").lower(), int(t["value"])
        if value and t.get("isError", "0") == "0" and sender != to:
            moves.append(Move("SELL" if sender == address else "BUY", _day(t["timeStamp"]), ref, value / 1e18))

    for t in normal:
        transfer(t, t["hash"])
        gas = int(t["gasUsed"]) * int(t["gasPrice"])
        if t["from"].lower() == address and gas:  # also paid if the transaction failed
            moves.append(Move("FEE", _day(t["timeStamp"]), f"{t['hash']}:fee", gas / 1e18))
    for t in internal:
        if t.get("type") not in ("delegatecall", "callcode", "staticcall"):  # these don't move ETH
            transfer(t, f"{t['hash']}:i{t.get('traceId', '')}")
    for w in staking:
        moves.append(Move("BUY", _day(w["timestamp"]), f"withdrawal:{w['withdrawalIndex']}", int(w["amount"]) / 1e9))  # gwei
    blocks = [int(t["blockNumber"]) for t in normal + internal + staking]
    return Reading(moves, balance, {"block": max(blocks, default=cursor.get("block", 0))}, {address})


def _read(http: Http, chain: str, address: str, cursor: dict, key: str) -> Reading:
    return read_bitcoin(http, address, cursor) if chain == "bitcoin" else read_ethereum(http, address, cursor, key)


# ---- wallets of a user ----

@dataclass
class SyncResult:
    added: int
    balance: float
    symbol: str
    differs: bool


def etherscan_key(session: Session) -> str:
    return portfolio.settings(session).get(ETHERSCAN_KEY, "")


def _clean_name(session: Session, name: str, broker_id: int | None = None) -> str:
    name = name.strip()
    if not 0 < len(name) <= 64:
        raise WalletError("The name must be 1 to 64 characters.")
    clash = session.scalar(select(Broker).where(func.lower(Broker.name) == name.lower()))
    if clash and clash.id != broker_id:
        raise WalletError(f"You already have a broker or wallet called {clash.name}. Choose another name.")
    return name


def _check_etherscan(key: str, address: str, transport: httpx.BaseTransport | None) -> str:
    key = key.strip()
    if looks_secret(key):
        raise WalletError(SECRET_WARNING)
    with Http(transport) as http:
        http.etherscan(key, "balance", address, tag="latest")
    return key


def add(session: Session, chain: str, address: str, name: str = "", api_key: str = "",
        transport: httpx.BaseTransport | None = None) -> Wallet:
    """Check the address and that its chain can be read, then save it. Reading the history is left to sync()."""
    address = clean_address(chain, address)
    for other in session.scalars(select(Wallet).where(Wallet.chain == chain)):
        if address == other.address or address in json.loads(other.cursor).get("tx_counts", {}):
            raise WalletError(f"This is already in your wallet {other.broker.name}.")
    if not name.strip():
        taken = {b.name.lower() for b in session.scalars(select(Broker))}
        base = f"{CHAINS[chain].name} wallet"
        name = next(n for n in (base, *(f"{base} {i}" for i in range(2, 1000))) if n.lower() not in taken)
    name = _clean_name(session, name)
    if chain == "ethereum":
        key = _check_etherscan(api_key or etherscan_key(session), address, transport)
        portfolio.set_setting(session, ETHERSCAN_KEY, key)
    elif not _EXTENDED.match(address):
        with Http(transport) as http:
            _btc_stats(http, address)
    broker = Broker(name=name, source="api", withholds_kest=False)
    session.add(broker)
    session.flush()
    wallet = Wallet(broker=broker, chain=chain, address=address)
    session.add(wallet)
    session.commit()
    return wallet


def update(session: Session, wallet: Wallet, name: str | None = None, api_key: str | None = None,
           transport: httpx.BaseTransport | None = None) -> None:
    if name is not None:
        name = _clean_name(session, name, wallet.broker_id)
    if api_key and wallet.chain == "ethereum":
        portfolio.set_setting(session, ETHERSCAN_KEY, _check_etherscan(api_key, wallet.address, transport))
        wallet.problem = ""
    if name is not None:
        wallet.broker.name = name
    session.commit()


def remove(session: Session, wallet: Wallet) -> None:
    """Remove the wallet with what was read from the chain; adding it again brings all of that back."""
    broker = wallet.broker
    gone = select(Transaction.id).where(Transaction.broker_id == broker.id, Transaction.external_id.startswith("chain:"))
    for column in (CoinOrigin.transaction_id, CoinNote.transaction_id, CoinNote.to_id):
        session.execute(delete(column.class_).where(column.in_(gone)).execution_options(synchronize_session=False))
    session.execute(delete(Transaction).where(Transaction.broker_id == broker.id, Transaction.external_id.startswith("chain:")))
    transactions.forget_deleted(session, broker)
    session.delete(wallet)
    session.flush()
    if session.scalar(select(Wallet.id).where(Wallet.chain == "ethereum").limit(1)) is None:
        portfolio.set_setting(session, ETHERSCAN_KEY, "")
    if session.scalar(select(Transaction.id).where(Transaction.broker_id == broker.id).limit(1)) is None:
        documents.forget(session, broker)
        session.delete(broker)
    session.commit()


def _store(session: Session, wallet: Wallet, reading: Reading, prices: Prices) -> SyncResult:
    chain = CHAINS[wallet.chain]
    for other in session.scalars(select(Wallet).where(Wallet.chain == wallet.chain, Wallet.id != wallet.id)):
        if reading.addresses & {other.address, *json.loads(other.cursor).get("tx_counts", {})}:
            raise WalletError(f"Shares addresses with your wallet {other.broker.name}, so its coins would count twice. Remove one of them.")
    price = prices.latest()
    parsed = [
        ParsedTx(wallet.broker.name, m.day, m.kind, f"chain:{m.ref}", symbol=chain.symbol, name=chain.name, asset_class="CRYPTO",
                 quantity=m.quantity, cost_eur=round(m.quantity * prices.on(m.day), 2) if m.kind == "BUY" else 0.0)
        for m in reading.moves
    ]
    added, _ = ingest.store(session, parsed, source="api")
    if asset := session.scalar(select(Asset).where(Asset.symbol == chain.symbol)):
        if price_choice.may_set(asset, price_choice.KRAKEN, now := utcnow()):
            price_choice.set_price(asset, price, now, price_choice.KRAKEN)
    signed = {"BUY": 1, "SELL": -1, "FEE": -1}
    held = sum(signed.get(t.type, 0) * t.quantity for t in session.scalars(
        select(Transaction).where(Transaction.broker_id == wallet.broker_id, Transaction.external_id.startswith("chain:"))))
    wallet.differs = abs(held - reading.balance) > max(1e-8, reading.balance * 1e-6)
    wallet.cursor, wallet.problem, wallet.last_sync = json.dumps(reading.cursor), "", utcnow()
    session.commit()
    return SyncResult(added, reading.balance, chain.symbol, wallet.differs)


def trace(session: Session, http: Http, wallet: Wallet) -> None:
    """Look up where coins came from that no withdrawals from other accounts explain, or only in part. Each arrival is read once. Commits."""
    if wallet.chain != "bitcoin":
        return
    links = portfolio._transfers(session, portfolio._position_changes(session))
    explained = {key: sum(p.share for p in parts) for key, parts in links.items()}
    read = set(session.scalars(select(CoinOrigin.transaction_id)))
    arrivals = session.scalars(select(Transaction).where(
        Transaction.broker_id == wallet.broker_id, Transaction.type == TxType.BUY.value, Transaction.external_id.startswith("chain:"))).all()
    seen: dict[str, dict] = {}
    for t in arrivals:
        if t.id in read or explained.get(t.id, 0.0) >= 1 - portfolio.TRANSFER_SHORT or len(seen) >= MAX_LOOKUPS:
            continue
        found = btc_origins(http, t.external_id.split(":")[1], seen)
        session.add_all([CoinOrigin(transaction_id=t.id, date=day, quantity=q, ref=ref) for day, q, ref in found]
                        or [CoinOrigin(transaction_id=t.id, date=t.date)])
        session.commit()


def sync(session: Session, wallet: Wallet, transport: httpx.BaseTransport | None = None) -> SyncResult:
    """Read what is new on the chain and update the coin's price. A failure is remembered for the integrations list."""
    wallet_id = wallet.id
    try:
        with Http(transport) as http:
            reading = _read(http, wallet.chain, wallet.address, json.loads(wallet.cursor), etherscan_key(session))
            result = _store(session, wallet, reading, Prices(http, CHAINS[wallet.chain]))
            try:
                trace(session, http, wallet)
            except Exception as exc:  # the coins themselves are read; the next sync tries to trace them again
                session.rollback()
                logging.getLogger("portfolio").warning("Could not trace where coins came from: %s", exc if isinstance(exc, WalletError) else type(exc).__name__)
            return result
    except Exception as exc:
        session.rollback()
        if wallet := session.get(Wallet, wallet_id):
            wallet.problem = str(exc) if isinstance(exc, WalletError) else "The answer from the blockchain service could not be read."
            session.commit()
        if isinstance(exc, WalletError):
            raise
        logging.getLogger("portfolio").exception("Wallet sync failed")
        raise WalletError("The answer from the blockchain service could not be read.") from exc


def listing(session: Session) -> list[dict]:
    counts = dict(session.execute(select(Transaction.broker_id, func.count()).group_by(Transaction.broker_id)).all())
    return [
        {"id": f"wallet-{w.id}", "wallet_id": w.id, "provider": w.chain, "kind": "wallet", "name": w.broker.name,
         "address": short(w.address), "symbol": CHAINS[w.chain].symbol, "transactions": counts.get(w.broker_id, 0),
         "status": "error" if w.problem else "active" if w.last_sync else "unchecked", "problem": w.problem,
         "last_sync": w.last_sync.replace(tzinfo=timezone.utc).isoformat() if w.last_sync else None, "differs": w.differs}
        for w in session.scalars(select(Wallet).order_by(Wallet.id))
    ]
