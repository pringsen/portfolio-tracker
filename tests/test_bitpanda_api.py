import os
import sys
import tempfile
from datetime import date

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())

import httpx  # noqa: E402
import pytest  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app import bitpanda_api, history as app_history, portfolio  # noqa: E402
from app.db import Base, scope  # noqa: E402
from app.models import Asset, Broker, Transaction, User  # noqa: E402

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
    {"currency_id": EUR, "balance": {"value": "400", "currency_id": EUR}, "currency_balance": {"value": "400", "currency_id": EUR}},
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
    assert r.prices_updated == 3 and r.cash_eur == 400
    assert r.mismatches == [{"symbol": "IE00BK5BQT80", "bitpanda": 2.0, "app": 1.0}]


def test_resync_is_incremental_and_dedupes(session):
    bitpanda_api.run_sync(session, transport=make_transport([]))
    calls = []
    r = bitpanda_api.run_sync(session, transport=make_transport(calls))
    assert r.added == 0 and r.duplicates == 6
    ops_call = next(c for c in calls if c.url.path == "/v1/operations")
    assert "from" in ops_call.url.params


def bought(op_id, asset, qty, eur, when):
    return {"operation_id": op_id, "transactions": [tx(EUR, eur, "OUTGOING", when=when), tx(asset, qty, "INCOMING", when=when)]}


@pytest.fixture
def history(monkeypatch):
    """Newest first, as the API sends it. Nothing of it is left at Bitpanda."""
    best, coin = "best-4444", "coin-5555"
    monkeypatch.setitem(ASSETS, best, {"id": best, "symbol": "BEST", "name": "Bitpanda Ecosystem Token", "type": "CRYPTO"})
    monkeypatch.setitem(ASSETS, coin, {"id": coin, "symbol": "ATOM", "name": "Cosmos", "type": "SOMETHING_NEW"})
    trade = {**TRADE, "trade_id": "t9"}
    ops = [
        {"operation_id": "convert", "transactions": [tx(best, 92, "OUTGOING", when="2025-07-16T10:00:00Z")]},
        {"operation_id": "send", "transactions": [
            {**tx(coin, 49.9, "OUTGOING", when="2021-04-01T10:00:00Z"), "fee_amount": money(0.1, coin)}]},
        {"operation_id": "premium", "operation_type": "trading_premium", "transactions": [
            {**tx(best, 0, "OUTGOING", trade=trade, when="2021-03-02T10:00:00Z"), "fee_amount": money(8, best)}]},
        bought("buy-coin", coin, 50, 20, "2021-01-02T10:00:00Z"),
        bought("buy-best", best, 100, 10, "2021-01-01T10:00:00Z"),
    ]
    monkeypatch.setattr(sys.modules[__name__], "OPERATIONS", ops)
    monkeypatch.setattr(sys.modules[__name__], "PORTFOLIO", [])
    return ops


def test_fees_paid_in_coins_reduce_the_holding(session, history):
    r = bitpanda_api.run_sync(session, transport=make_transport([]))
    fees = {t.external_id: t for t in session.query(Transaction).filter_by(type="FEE")}
    assert fees["premium:BEST:fee"].quantity == 8 and fees["send:ATOM:fee"].quantity == 0.1
    assert portfolio.holdings(session) == [] and r.mismatches == []


def test_fee_of_a_normal_trade_is_not_taken_twice(session, history):
    history[:] = [{"operation_id": "sell", "transactions": [
        {**tx(BTC, 0.01, "OUTGOING", trade=TRADE), "fee_amount": money(0.0001, BTC)}, tx(EUR, 500, "INCOMING", trade=TRADE)]}]
    bitpanda_api.run_sync(session, transport=make_transport([]))
    assert [t.type for t in session.query(Transaction)] == ["SELL"]


def test_asset_gone_from_bitpanda_is_a_mismatch(session, history):
    del history[2]  # the BEST fee
    r = bitpanda_api.run_sync(session, transport=make_transport([]))
    assert r.mismatches == [{"symbol": "BEST", "bitpanda": 0.0, "app": 8.0}]
    held = portfolio.holdings(session)
    assert held[0]["cost_eur"] == pytest.approx(0.8)  # 8 of the 100 that cost 10
    assert portfolio.settings(session)[bitpanda_api.MISMATCH_SETTING] == "BEST"


def test_history_from_before_is_read_again_once(session, history):
    bitpanda_api.run_sync(session, transport=make_transport([]))
    session.query(Transaction).filter_by(type="FEE").delete()  # as an older version left it
    session.query(Asset).filter_by(symbol="ATOM").one().asset_class = "STOCKS"
    portfolio.set_setting(session, bitpanda_api.HISTORY_KEY, "")
    session.commit()
    r = bitpanda_api.run_sync(session, transport=make_transport([]))
    assert r.since is None and r.added == 2 and portfolio.holdings(session) == []
    assert session.query(Asset).filter_by(symbol="ATOM").one().asset_class == "CRYPTO"
    assert bitpanda_api.run_sync(session, transport=make_transport([])).since is not None


def test_staking_rewards_count_after_commission(session, history):
    day = "2022-08-16T10:00:00Z"
    reward = {"operation_id": "reward", "transactions": [
        {**tx(BTC, 0.1, "INCOMING", wallet="STAKING", when=day), "fee_amount": money(0.018, BTC)}]}
    bonus = {"operation_id": "buy2", "transactions": [  # a trade's amount is already what arrived
        tx(EUR, 50, "OUTGOING", trade=TRADE, when=day), {**tx(BTC, 1, "INCOMING", trade=TRADE, when=day), "fee_amount": money(0.01, BTC)}]}
    history[:] = [reward, bonus, bought("buy", BTC, 1, 100, "2021-01-01T10:00:00Z")]
    bitpanda_api.run_sync(session, transport=make_transport([]))
    row = session.query(Transaction).filter_by(external_id="reward:BTC").one()
    assert row.quantity == pytest.approx(0.082)
    row.quantity = 0.1  # as an older version recorded it
    portfolio.set_setting(session, bitpanda_api.HISTORY_KEY, "2")
    session.commit()
    bitpanda_api.run_sync(session, transport=make_transport([]))
    held = portfolio.holdings(session)[0]
    assert (held["quantity"], held["cost_eur"]) == (pytest.approx(2.082), 150)


def test_moving_into_staking_keeps_the_cost(session, history):
    move = "2022-05-10T10:00:00Z"
    history[:] = [{"operation_id": "in", "transactions": [tx(BTC, 1, "INCOMING", wallet="STAKING", when=move)]},
                  {"operation_id": "out", "transactions": [tx(BTC, 1, "OUTGOING", when=move)]},
                  bought("buy", BTC, 1, 100, "2021-01-01T10:00:00Z")]
    bitpanda_api.run_sync(session, transport=make_transport([]))
    held = portfolio.holdings(session)[0]
    assert (held["quantity"], held["cost_eur"]) == (1, 100)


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


def test_endpoints_without_key(monkeypatch, client):
    monkeypatch.delenv("BITPANDA_API_KEY", raising=False)
    assert client.get("/api/bitpanda").json()["configured"] is False
    r = client.post("/api/bitpanda/sync")
    assert r.status_code == 400 and "No Bitpanda API key" in r.json()["detail"]
    assert client.put("/api/bitpanda/key", json={"api_key": "k"}).json()["configured"] is True
    assert "bitpanda_api_key" not in client.get("/api/settings").json()
    assert client.put("/api/settings", json={"bitpanda_api_key": "x"}).status_code == 400
    client.put("/api/bitpanda/key", json={"api_key": ""})


def test_cash_from_a_sale_stays_in_the_net_worth(session, history, monkeypatch):
    usd = "usd-6666"
    swap = {"trade_id": "t2", "rate": "1", "to_eur_rate": "1"}
    history[:] = [
        {"operation_id": "sell", "transactions": [tx(BTC, 0.1, "OUTGOING", when="2026-03-03T10:00:00Z"), tx(EUR, 5000, "INCOMING", when="2026-03-03T10:00:00Z")]},
        {"operation_id": "swap", "transactions": [  # 20 less arrives, but that was never cash
            tx(BTC, 1000, "OUTGOING", trade=swap, when="2026-03-02T10:00:00Z"), tx(ETH, 980, "INCOMING", trade=swap, when="2026-03-02T10:00:00Z")]},
        bought("buy", BTC, 1000.1, 900, "2026-03-01T11:00:00Z"),
        {"operation_id": "dep", "transactions": [tx(EUR, 1000, "INCOMING", when="2026-03-01T10:00:00Z")]}]
    bitpanda_api.run_sync(session, transport=make_transport([]))
    assert portfolio.cash(session) == []  # Bitpanda reported no cash so far: unknown, not zero

    # A fiat position has no asset_id
    eur = {"currency_id": EUR, "balance": {"value": "5099", "currency_id": EUR}, "currency_balance": {"value": "5099", "currency_id": EUR}}
    monkeypatch.setattr(sys.modules[__name__], "PORTFOLIO", [eur])
    bitpanda_api.run_sync(session, transport=make_transport([]))
    account = portfolio.cash(session)[0]
    assert account["balance_eur"] == 5099 and account["synced"]
    held = sum(h["value_eur"] for h in portfolio.holdings(session))
    assert portfolio.net_worth(session) == pytest.approx(held + 5099)
    events = sorted(portfolio.cash_events(session, session.query(Transaction).first().broker))
    assert [amount for _, amount in events] == [-900, -1, 1000, 5000]  # no swap; the unexplained euro is a cost, since the first day that had it

    # Both the 20 that the swap cost and that euro lower the gain. Neither was paid out.
    past = app_history.overview(session, date(2026, 3, 4))
    assert past["net_worth_eur"] == pytest.approx(held + 5099) and past["accounts"] == {"fees": -1}
    assert past["put_in_eur"] == pytest.approx(1000)
    eth = next(l for l in app_history.Past(session, date(2026, 3, 4)).lines if l.asset.symbol == "ETH")
    assert [m.paid for m in eth.moves] == [pytest.approx(1000)]

    monkeypatch.setitem(ASSETS, usd, {"id": usd, "symbol": "USD", "name": "US Dollar", "type": "FIAT"})
    dollars = {"currency_id": usd, "balance": {"value": "100", "currency_id": usd}, "currency_balance": {"value": "90", "currency_id": EUR}}
    monkeypatch.setattr(sys.modules[__name__], "PORTFOLIO", [eur, dollars])
    bitpanda_api.run_sync(session, transport=make_transport([]))
    assert portfolio.cash(session)[0]["balance_eur"] == 5189

    monkeypatch.setattr(sys.modules[__name__], "PORTFOLIO", [])  # all spent: the balance is no longer listed
    bitpanda_api.run_sync(session, transport=make_transport([]))
    assert portfolio.cash(session)[0]["balance_eur"] == 0


def test_unexplained_cash_is_a_cost_only_if_it_is_small(session):
    assert portfolio._spread([(date(2026, 1, 1), 100), (date(2026, 1, 2), -97), (date(2026, 1, 5), 50), (date(2026, 1, 6), -45)], -6, date(2026, 1, 9)) == [
        (date(2026, 1, 1), -3), (date(2026, 1, 5), -3)]  # never more than what was there on a later day
    broker = Broker(name="Exchange", source="api", cash_on=date(2026, 1, 9))
    session.add(broker)
    session.flush()
    session.add_all([Transaction(broker_id=broker.id, date=date(2026, 1, 1), type="DEPOSIT", amount_eur=2000, external_id="a:fiat"),
                     Transaction(broker_id=broker.id, date=date(2026, 1, 2), type="BUY", quantity=1, amount_eur=-1000, external_id="b:BTC")])
    for balance, costs in ((998, [(date(2026, 1, 1), -2)]), (997, []), (1001, [])):
        broker.cash_eur = balance
        assert portfolio.cash_costs(session, broker) == costs
        assert sum(amount for _, amount in portfolio.cash_events(session, broker)) == balance
