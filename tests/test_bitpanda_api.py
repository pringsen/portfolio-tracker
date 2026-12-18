import os
import tempfile

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())

import httpx  # noqa: E402
import pytest  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app import bitpanda_api, portfolio  # noqa: E402
from app.db import Base, scope  # noqa: E402
from app.models import Asset, Transaction, User  # noqa: E402

EUR, BTC, ETH, ETF = "eur-0000", "btc-1111", "eth-2222", "etf-3333"


def money(value, asset):
    return {"value": str(value), "asset_id": asset, "currency_id": EUR}


def tx(asset, amount, flow, wallet="MAIN", trade=None, status="BOOKED_BALANCE_CHANGED", when="2026-03-01T10:00:00Z"):
    return {"transaction_id": f"{asset}-{amount}-{flow}", "status": status, "asset_id": asset, "flow": flow,
            "wallet_type": wallet, "asset_amount": money(amount, asset), "credited_at": when, "trade": trade}


TRADE = {"trade_id": "t1", "fee": {"value": "1.49"}, "rate": "50000", "to_eur_rate": "1"}
OPERATIONS = [
    {"operation_id": "op-dep", "operation_type": "deposit", "transactions": [tx(EUR, 1000, "INCOMING")]},
    {"operation_id": "op-buy", "operation_type": "buy",
     "transactions": [tx(EUR, 500, "OUTGOING", trade=TRADE), tx(BTC, 0.01, "INCOMING", trade=TRADE)]},
    {"operation_id": "op-stake", "operation_type": "transfer",  # own wallets: nets to zero
     "transactions": [tx(BTC, 0.005, "OUTGOING"), tx(BTC, 0.005, "INCOMING", wallet="STAKING")]},
    {"operation_id": "op-reward", "operation_type": "reward", "transactions": [tx(BTC, 0.0001, "INCOMING", wallet="STAKING")]},
    {"operation_id": "op-swap", "operation_type": "swap",
     "transactions": [tx(BTC, 0.002, "OUTGOING", trade={"trade_id": "t2", "rate": "50000", "to_eur_rate": "1"}),
                      tx(ETH, 0.05, "INCOMING", trade={"trade_id": "t2", "rate": "2000", "to_eur_rate": "1"})]},
    {"operation_id": "op-etf", "operation_type": "buy",
     "transactions": [tx(EUR, 100, "OUTGOING"), tx(ETF, 1, "INCOMING")]},
    {"operation_id": "op-cancel", "operation_type": "withdrawal", "transactions": [tx(EUR, 300, "OUTGOING", status="CANCELLED")]},
]
PORTFOLIO = [
    {"asset_id": BTC, "balance": money(0.0081, BTC), "currency_balance": money(486, EUR)},
    {"asset_id": ETH, "balance": money(0.05, ETH), "currency_balance": money(150, EUR)},
    {"asset_id": ETF, "balance": money(2, ETF), "currency_balance": money(220, EUR)},  # one more than we know of
    {"asset_id": EUR, "balance": money(400, EUR), "currency_balance": money(400, EUR)},
]
ASSETS = {
    BTC: {"id": BTC, "symbol": "BTC", "name": "Bitcoin", "type": "CRYPTO"},
    ETH: {"id": ETH, "symbol": "ETH", "name": "Ethereum", "type": "CRYPTO"},
    ETF: {"id": ETF, "symbol": "VWCE", "name": "Vanguard FTSE All-World", "type": "ETF", "isin": "IE00BK5BQT80"},
}


def make_transport(calls):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.headers["x-api-key"] == "test-key"
        path, q = request.url.path, request.url.params
        if path == "/v1/currencies":
            return httpx.Response(200, json={"data": [{"id": EUR, "symbol": "EUR", "name": "Euro"}]})
        if path == "/v1/assets":
            ids = q["id"].split(",")
            return httpx.Response(200, json={"data": [ASSETS[i] for i in ids if i in ASSETS], "has_next_page": False})
        if path == "/v1/portfolio":
            return httpx.Response(200, json={"data": PORTFOLIO})
        if path == "/v1/operations":  # two pages, to exercise the cursor
            if q.get("cursor") == "p2":
                return httpx.Response(200, json={"data": OPERATIONS[3:], "has_next_page": False})
            return httpx.Response(200, json={"data": OPERATIONS[:3], "next_cursor": "p2", "has_next_page": True})
        return httpx.Response(404)

    return httpx.MockTransport(handler)


@pytest.fixture
def session(monkeypatch):
    monkeypatch.setenv("BITPANDA_API_KEY", "test-key")
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine, expire_on_commit=False)() as s:
        owner = User(name="Owner", is_owner=True)
        s.add(owner)
        s.commit()
        yield scope(s, owner.id)


def test_sync_maps_operations(session):
    calls = []
    r = bitpanda_api.run_sync(session, transport=make_transport(calls))
    assert r.operations == 7 and r.added == 6  # stake transfer and cancelled withdrawal give nothing
    txs = {t.external_id: t for t in session.query(Transaction)}
    assert txs["op-dep:fiat"].type == "DEPOSIT" and txs["op-dep:fiat"].amount_eur == 1000
    buy = txs["op-buy:BTC"]
    assert buy.type == "BUY" and buy.quantity == 0.01 and buy.amount_eur == -500 and buy.fee_eur == 1.49
    assert txs["op-reward:BTC"].amount_eur == 0
    assert txs["op-swap:BTC"].type == "SELL" and txs["op-swap:BTC"].amount_eur == 100
    assert txs["op-swap:ETH"].type == "BUY" and txs["op-swap:ETH"].amount_eur == -100
    assert txs["op-etf:IE00BK5BQT80"].type == "BUY"  # stocks/ETFs keyed by ISIN, like Flatex

    held = {h["symbol"]: h for h in portfolio.holdings(session)}
    assert abs(held["BTC"]["quantity"] - 0.0081) < 1e-12
    btc = session.query(Asset).filter_by(symbol="BTC").one()
    assert btc.price_eur == pytest.approx(486 / 0.0081) and btc.asset_class == "CRYPTO"
    assert r.prices_updated == 3
    assert r.mismatches == [{"symbol": "IE00BK5BQT80", "bitpanda": 2.0, "app": 1.0}]


def test_resync_is_incremental_and_dedupes(session):
    bitpanda_api.run_sync(session, transport=make_transport([]))
    calls = []
    r = bitpanda_api.run_sync(session, transport=make_transport(calls))
    assert r.added == 0 and r.duplicates == 6
    ops_call = next(c for c in calls if c.url.path == "/v1/operations")
    assert "from" in ops_call.url.params


def test_missing_key_is_reported(session, monkeypatch):
    monkeypatch.delenv("BITPANDA_API_KEY")
    with pytest.raises(bitpanda_api.BitpandaError, match="No Bitpanda API key"):
        bitpanda_api.run_sync(session)


def test_env_key_is_only_for_the_owner(session):
    other = User(name="Partner")
    session.add(other)
    session.commit()
    assert bitpanda_api.api_key(session) == "test-key"
    scope(session, other.id)
    assert bitpanda_api.api_key(session) == ""
    portfolio.set_setting(session, bitpanda_api.KEY_SETTING, "partner-key")
    session.commit()
    assert bitpanda_api.api_key(session) == "partner-key"


def test_unauthorized(session):
    transport = httpx.MockTransport(lambda req: httpx.Response(401, json={"error": {"code": "unauthorized"}}))
    with pytest.raises(bitpanda_api.BitpandaError, match="scopes"):
        bitpanda_api.run_sync(session, transport=transport)


def test_endpoints_without_key(monkeypatch):
    monkeypatch.delenv("BITPANDA_API_KEY", raising=False)
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        assert c.get("/api/bitpanda").json()["configured"] is False
        r = c.post("/api/bitpanda/sync")
        assert r.status_code == 400 and "No Bitpanda API key" in r.json()["detail"]
        assert c.put("/api/bitpanda/key", json={"api_key": "k"}).json()["configured"] is True
        assert "bitpanda_api_key" not in c.get("/api/settings").json()
        assert c.put("/api/settings", json={"bitpanda_api_key": "x"}).status_code == 400
        c.put("/api/bitpanda/key", json={"api_key": ""})
