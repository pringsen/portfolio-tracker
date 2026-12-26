"""Bitcoin and Ethereum wallets: address checks, reading the chains, and transfers that carry their cost along."""
from datetime import date, datetime

import httpx
import pytest

from app import ingest, portfolio, wallets
from app.db import SessionLocal, init_db, scope
from app.importers.base import ParsedTx
from app.models import Asset, Broker, Transaction, User, Wallet
from tests.conftest import sign_in

# Test vectors from BIP 84 and BIP 86.
ZPUB = "zpub6rFR7y4Q2AijBEqTUquhVz398htDFrtymD9xYYfG1m4wAcvPhXNfE3EfH1r1ADqtfSdVCToUG868RvUUkgDKf31mGDtKsAYz2oz2AGutZYs"
Z0, Z1 = "bc1qcr8te4kr609gcawutmrza0j4xv80jy8z306fyu", "bc1qnjg0jd8228aq7egyzacy8cys3knf9xvrerkf9g"
Z_CHANGE = "bc1q8c6fshw2dlwun7ekn9qwf37cu2rn755upcp6el"
XPUB = "xpub6BgBgsespWvERF3LHQu6CnqdvfEvtMcQjYrcRzx53QJjSxarj2afYWcLteoGVky7D3UKDP9QyrLprQ3VCECoY49yfdDEHGCtMMj92pReUsQ"
X_TAPROOT = "bc1p5cyxnuxmeuwuvkwfem96lqzszd02n6xdcjrs20cac6yqjjwudpxqkedrcr"
OTHER = "1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa"
ME, YOU = "0x" + "a1" * 20, "0x" + "b2" * 20


def ts(day: str) -> int:
    return int(datetime.fromisoformat(day + "T12:00:00+00:00").timestamp())


def btc_tx(txid, day, ins, outs, fee=0):
    out = lambda a, v: {"scriptpubkey_address": a, "value": v}  # noqa: E731
    return {"txid": txid, "fee": fee, "vin": [{"prevout": out(a, v)} for a, v in ins], "vout": [out(a, v) for a, v in outs],
            "status": {"confirmed": True, "block_time": ts(day)}}


class Net:
    """Stands in for mempool.space, Etherscan and Kraken."""

    def __init__(self):
        self.btc, self.eth, self.balance, self.urls = [], {"txlist": [], "txlistinternal": [], "txsBeaconWithdrawal": []}, 0, []
        self.page = 25
        self.fail = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        self.urls.append(str(url))
        if self.fail:
            return self.fail
        q = dict(url.params)
        if url.host == "api.kraken.com":
            step = int(q["interval"]) * 60
            end = ts("2026-06-30") // 86400 * 86400
            rows = [[end - step * i, "0", "0", "0", str(100_000 if i == 0 else 50_000), "0", "0", 1] for i in range(720)][::-1]
            return httpx.Response(200, json={"error": [], "result": {"PAIR": rows, "last": 1}})
        if url.host == "api.etherscan.io":
            assert q["chainid"] == "1"
            if q["apikey"] != "good":
                return httpx.Response(200, json={"status": "0", "message": "NOTOK", "result": "Invalid API Key (#err2)"})
            if q["action"] == "balance":
                return httpx.Response(200, json={"status": "1", "message": "OK", "result": str(self.balance)})
            rows = [r for r in self.eth[q["action"]] if int(r["blockNumber"]) >= int(q["startblock"])][:int(q["offset"])]
            return httpx.Response(200, json={"status": "1" if rows else "0", "message": "OK" if rows else "No transactions found", "result": rows})
        parts = url.path.split("/")
        if parts[2] == "tx":
            return httpx.Response(200, json={"vin": [{"is_coinbase": True}]})  # leads nowhere; see test_tax_cost.py
        address = parts[3]
        mine = [t for t in self.btc if address in [i["prevout"]["scriptpubkey_address"] for i in t["vin"]] + [o["scriptpubkey_address"] for o in t["vout"]]]
        if len(parts) == 4:
            funded = sum(o["value"] for t in mine for o in t["vout"] if o["scriptpubkey_address"] == address)
            spent = sum(i["prevout"]["value"] for t in mine for i in t["vin"] if i["prevout"]["scriptpubkey_address"] == address)
            return httpx.Response(200, json={"chain_stats": {"tx_count": len(mine), "funded_txo_sum": funded, "spent_txo_sum": spent}})
        mine = mine[::-1]
        start = next((n + 1 for n, t in enumerate(mine) if t["txid"] == parts[6]), 0) if len(parts) > 6 else 0
        return httpx.Response(200, json=mine[start:start + self.page])


@pytest.fixture
def net(monkeypatch):
    fake = Net()
    monkeypatch.setattr(wallets, "PAUSE_S", dict.fromkeys(wallets.PAUSE_S, 0))
    monkeypatch.setattr(wallets.time, "sleep", lambda s: None)
    init = wallets.Http.__init__
    monkeypatch.setattr(wallets.Http, "__init__", lambda self, transport=None: init(self, httpx.MockTransport(fake)))
    return fake


@pytest.fixture
def db():
    """A session of a new user, so that these tests don't see each other's data."""
    init_db()
    with SessionLocal() as s:
        user = User(name="wallet tester")
        s.add(user)
        s.commit()
        yield scope(s, user.id)


@pytest.mark.parametrize("text", [
    "abandon " * 11 + "about", "5HueCGU8rMjxEXxiPuD5BDku4MkFqeZyd4dZ1jvhTVqvbTLvyTJ", "KwDiBf89QgGbjEhKnhXJuH7LrciVrZi3qYjgd9M7rFU73sVHnoWn",
    "ab" * 32, "0x" + "ab" * 32,
    "xprv9s21ZrQH143K3QTDL4LXw2F7HEK3wJUD2nW2nRk4stbPy6cq3jPPqjiChkVvvNKmPGJxWUtg6LnF5kejMRNNU3TGtRBeJgk33yuGBxrMPHi"])
@pytest.mark.parametrize("chain", ["bitcoin", "ethereum"])
def test_secrets_are_refused(chain, text):
    with pytest.raises(wallets.WalletError, match="private key") as exc:
        wallets.clean_address(chain, f" {text} ")
    assert text not in str(exc.value)


def test_addresses():
    assert wallets.clean_address("bitcoin", f" {Z0.upper()}\n") == Z0
    for ok in (ZPUB, XPUB, OTHER, X_TAPROOT, "3J98t1WpEZ73CNmQviecrnyiWrnqRhWNLy"):
        assert wallets.clean_address("bitcoin", ok) == ok
    assert wallets.clean_address("ethereum", "0x" + "A1" * 20) == ME
    for chain, text in [("bitcoin", Z0[:-1] + "q"), ("bitcoin", OTHER[:-1]), ("bitcoin", ZPUB[:-1]), ("bitcoin", ME), ("bitcoin", ""),
                        ("bitcoin", "tb1qw508d6qejxtdg4y5r3zarvary0c5xw7kxpjzsx"), ("ethereum", Z0), ("ethereum", "vitalik.eth"), ("ethereum", ME[:-1])]:
        with pytest.raises(wallets.WalletError):
            wallets.clean_address(chain, text)


def btc_wallet(db, address=ZPUB, name="Ledger"):
    return wallets.add(db, "bitcoin", address, name)


def held(db, broker="Ledger"):
    h = next((h for h in portfolio.holdings(db) if h["broker"] == broker), None)
    return h and (round(h["quantity"], 8), h["cost_eur"])


def test_bitcoin_account_with_change_and_fee(db, net):
    net.btc = [btc_tx("a", "2026-03-01", [(OTHER, 9e8)], [(Z0, 100_000_000), (OTHER, 1)]),
               btc_tx("b", "2026-03-05", [(Z0, 100_000_000)], [(OTHER, 30_000_000), (Z_CHANGE, 69_999_000)], fee=1000)]
    w = btc_wallet(db)
    r = wallets.sync(db, w)
    assert (r.added, r.balance, r.differs) == (3, 0.69999, False)
    assert held(db) == (0.69999, 34999.5)  # bought elsewhere: value of that day, 50,000 per BTC
    assert db.query(Asset).one().price_eur == 100_000  # the latest price
    assert not any(ZPUB in u for u in net.urls)  # the extended key is not given to anyone

    net.urls.clear()
    assert wallets.sync(db, w).added == 0 and not any("/txs/" in u for u in net.urls)  # nothing new: no history is read
    net.btc.append(btc_tx("c", "2026-03-09", [(OTHER, 9e8)], [(Z1, 1_000_000)]))
    assert (wallets.sync(db, w).added, held(db)[0]) == (1, 0.70999)


def test_xpub_finds_the_address_type(db, net):
    net.btc = [btc_tx("a", "2026-03-01", [(OTHER, 9e8)], [(X_TAPROOT, 5_000_000)])]
    assert wallets.sync(db, btc_wallet(db, XPUB)).balance == 0.05


def test_bitcoin_history_is_paged(db, net):
    net.btc = [btc_tx(f"t{n}", "2026-03-01", [(OTHER, 9e8)], [(Z0, 1_000_000)]) for n in range(60)]
    r = wallets.sync(db, btc_wallet(db, Z0))
    assert (r.added, r.balance, r.differs) == (60, 0.6, False)


def test_paying_together_with_others_counts_the_net_amount():
    [m] = wallets.btc_moves(btc_tx("j", "2026-03-01", [(Z0, 500), (OTHER, 900)], [(Z1, 480), (OTHER, 880)], fee=40), {Z0, Z1})
    assert (m.kind, m.quantity) == ("SELL", 20 / 1e8)


def eth(h, day, block, sender, to, value, **kw):
    return {"hash": h, "timeStamp": str(ts(day)), "blockNumber": str(block), "from": sender, "to": to, "value": str(int(value * 1e18)),
            "gasUsed": "21000", "gasPrice": str(10**12), "isError": "0", **kw}


def test_ethereum(db, net, monkeypatch):
    net.eth["txlist"] = [
        eth("in", "2026-01-01", 1000, YOU, ME, 3), eth("out", "2026-01-02", 1010, ME, YOU, 1),
        eth("failed", "2026-01-03", 1020, ME, YOU, 1, isError="1"), eth("spam", "2026-01-04", 1030, YOU, ME, 0),
        eth("self", "2026-01-05", 1040, ME, ME, 1)]
    net.eth["txlistinternal"] = [eth("swap", "2026-01-06", 1050, YOU, ME, 0.5, traceId="0_1", type="call"),
                                 eth("swap", "2026-01-06", 1050, YOU, ME, 0.5, traceId="0_2", type="delegatecall")]
    net.eth["txsBeaconWithdrawal"] = [{"withdrawalIndex": "7", "timestamp": str(ts("2026-01-07")), "blockNumber": "1060", "amount": "250000000"}]
    net.balance = int(2.75e18) - 3 * 21000 * 10**12
    with pytest.raises(wallets.WalletError, match="rejected"):
        wallets.add(db, "ethereum", ME, api_key="bad")
    assert not db.query(Wallet).count() and not wallets.etherscan_key(db)
    monkeypatch.setattr(wallets, "ETHERSCAN_PAGE", 3)
    w = wallets.add(db, "ethereum", ME, api_key="good")
    r = wallets.sync(db, w)
    assert (r.differs, r.added) == (False, 7)
    assert held(db, "Ethereum wallet")[0] == 2.687
    net.urls.clear()
    assert wallets.sync(db, w).added == 0
    assert "startblock=960" in "".join(net.urls)
    net.balance += 10**18
    assert wallets.sync(db, w).differs
    wallets.remove(db, w)
    assert not wallets.etherscan_key(db) and not db.query(Transaction).count() and not db.query(Broker).count()


def bitpanda(db, *rows):
    ingest.store(db, [ParsedTx("Bitpanda", date.fromisoformat(d), kind, f"x{n}", symbol="BTC", asset_class="CRYPTO", quantity=q, amount_eur=eur)
                      for n, (d, kind, q, eur) in enumerate(rows)], source="api")


def test_coins_from_bitpanda_keep_their_cost(db, net):
    bitpanda(db, ("2026-01-01", "BUY", 1.0, -20_000), ("2026-02-01", "SELL", 0.5, 0), ("2026-02-01", "SELL", 0.25, 0), ("2026-02-02", "BUY", 0.25, -9000))
    net.btc = [btc_tx("batch", "2026-02-02", [(OTHER, 9e8)], [(Z0, 50_000_000), (Z0, 25_000_000)]),
               btc_tx("gift", "2026-02-02", [(OTHER, 9e8)], [(Z0, 10_000_000)]),
               btc_tx("spend", "2026-02-02", [(Z0, 50_000_000)], [(OTHER, 25_000_000), (Z_CHANGE, 25_000_000)])]
    before = held(db, "Bitpanda")
    w = btc_wallet(db)
    wallets.sync(db, w)
    assert before == held(db, "Bitpanda") == (0.5, 14_000)
    # 0.75 BTC for 15,000 from Bitpanda and 0.1 at that day's 50,000; then 0.25 of the 0.85 are spent
    assert held(db) == (0.6, round(20_000 * 0.6 / 0.85, 2))
    wallets.remove(db, w)
    assert held(db) is None and held(db, "Bitpanda") == before


def test_transfer_chain_on_one_day_and_back_to_the_exchange(db, net):
    bitpanda(db, ("2026-01-01", "BUY", 1.0, -20_000), ("2026-02-01", "SELL", 0.5, 0), ("2026-02-01", "BUY", 0.4998, 0))
    net.btc = [btc_tx("1", "2026-02-01", [(OTHER, 9e8)], [(Z0, 50_000_000)]),
               btc_tx("2", "2026-02-01", [(Z0, 50_000_000)], [(Z1, 49_990_000)], fee=10_000),
               btc_tx("3", "2026-02-01", [(Z1, 49_990_000)], [(OTHER, 49_980_000)], fee=10_000)]
    wallets.sync(db, btc_wallet(db, Z1, "Second"))
    wallets.sync(db, btc_wallet(db, Z0, "First"))
    [h] = portfolio.holdings(db)
    assert h["broker"] == "Bitpanda" and h["cost_eur"] == pytest.approx(20_000, abs=5)


def test_same_wallet_twice(db, net):
    net.btc = [btc_tx("a", "2026-03-01", [(OTHER, 9e8)], [(Z0, 1000)])]
    wallets.sync(db, btc_wallet(db))
    with pytest.raises(wallets.WalletError, match="already in your wallet Ledger"):
        btc_wallet(db, Z0, "Again")
    wallets.remove(db, db.query(Wallet).one())
    btc_wallet(db, Z0, "Single")
    account = btc_wallet(db)
    with pytest.raises(wallets.WalletError, match="count twice"):
        wallets.sync(db, account)
    assert account.problem and not db.query(Transaction).count()


def test_failed_sync_is_shown_and_changes_nothing(db, net):
    net.btc = [btc_tx("a", "2026-03-01", [(OTHER, 9e8)], [(Z0, 1000)])]
    w = btc_wallet(db, Z0)
    net.fail = httpx.Response(429)
    with pytest.raises(wallets.WalletError, match="limiting"):
        wallets.sync(db, w)
    net.fail = httpx.Response(200, json={"unexpected": 1})
    with pytest.raises(wallets.WalletError, match="could not be read"):
        wallets.sync(db, w)
    [row] = wallets.listing(db)
    assert row["status"] == "error" and "could not be read" in row["problem"]
    net.fail = None
    assert wallets.sync(db, w).added == 1 and wallets.listing(db)[0]["status"] == "active"


def test_routes(client, google, net):
    sign_in(client, google, "alice@example.com")
    net.btc = [btc_tx("a", "2026-03-01", [(OTHER, 9e8)], [(Z0, 100_000_000)])]
    refused = client.post("/api/wallets", json={"chain": "bitcoin", "address": "abandon " * 12})
    assert refused.status_code == 422 and "abandon" not in refused.text
    wid = client.post("/api/wallets", json={"chain": "bitcoin", "address": ZPUB, "name": "Cold"}).json()["id"]
    assert client.post(f"/api/wallets/{wid}/sync").json()["balance"] == 1
    listing = client.get("/api/integrations")
    row = next(i for i in listing.json()["integrations"] if i["kind"] == "wallet")
    assert (row["name"], row["status"], row["transactions"]) == ("Cold", "active", 1) and ZPUB not in listing.text
    assert {"bitcoin", "ethereum"} <= {p["id"] for p in listing.json()["providers"]}
    assert client.patch(f"/api/wallets/{wid}", json={"name": "Vault"}).status_code == 200
    assert client.post(f"/api/wallets/{wid}/sync").json()["added"] == 0  # still finds its broker after a rename

    sign_in(client, google, "bob@example.com")
    assert client.post(f"/api/wallets/{wid}/sync").status_code == client.delete(f"/api/wallets/{wid}").status_code == 404
    sign_in(client, google, "alice@example.com")
    assert client.delete(f"/api/wallets/{wid}").status_code == 200
    assert "Vault" not in [b["name"] for b in client.get("/api/brokers").json()]
