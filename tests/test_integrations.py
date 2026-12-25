"""Integrations list: adding, status, removing, and the Trade Republic export."""
import httpx
import pytest

from app import bitpanda_api
from app.importers import parse_file
from tests.conftest import sign_in
from tests.test_import import FLATEX_DEPOT

HEADER = ("datetime,date,account_type,category,type,asset_class,name,symbol,shares,price,amount,fee,tax,currency,original_amount,"
          "original_currency,fx_rate,description,transaction_id,counterparty_name,counterparty_iban,payment_reference,mcc_code")


def tr_row(day, category, kind, asset_class="", name="", symbol="", shares="", price="", amount="", fee="", tax="", ccy="EUR", tid="t"):
    cells = [f"{day}T10:00:00Z", day, "DEFAULT", category, kind, asset_class, name, symbol, shares, price, amount, fee, tax, ccy,
             "", "", "", "some, text", tid, "", "", "", ""]
    return ",".join(f'"{c}"' for c in cells)


ISIN = "IE00B4L5Y983"
TR = "\n".join([
    ",".join(f'"{h}"' for h in HEADER.split(",")),
    tr_row("2026-03-02", "TRADING", "SELL", "FUND", "MSCI World", ISIN, "-4.0000000000", "110", "440.000000", "-1.000000", "-11.000000", tid="s"),
    tr_row("2026-01-02", "CASH", "CUSTOMER_INBOUND", amount="1500.000000", tid="d"),
    tr_row("2026-01-03", "TRADING", "BUY", "FUND", "MSCI World", ISIN, "10.0000000000", "100", "-1000.000000", "-1.000000", tid="b"),
    tr_row("2026-01-04", "TRADING", "BUY", "CRYPTO", "Bitcoin", "XF000BTC0017", "0.0010000000", "80000", "-80.000000", tid="c"),
    tr_row("2026-02-01", "CASH", "DIVIDEND", "FUND", "MSCI World", ISIN, "10.0000000000", "", "10.000000", "", "-2.750000", tid="v"),
    tr_row("2026-02-02", "CASH", "INTEREST_PAYMENT", amount="2.000000", tax="-0.500000", tid="i"),
    tr_row("2026-02-03", "CASH", "CARD_TRANSACTION", amount="-6.400000", tid="p"),
    tr_row("2026-02-04", "CORPORATE_ACTION", "SPLIT", "STOCK", "X", "US0000000001", "9", tid="x"),
    tr_row("2026-02-05", "CASH", "DIVIDEND", "STOCK", "Y", "US0000000002", amount="3", ccy="USD", tid="y"),
])


def upload(client, provider, text, name="f.csv"):
    return client.post(f"/api/integrations/{provider}/import", files={"file": (name, text.encode())})


def row(client, provider):
    return next((i for i in client.get("/api/integrations").json()["integrations"] if i["id"] == provider), None)


@pytest.fixture
def user(client, google):
    """Signed in as alice, whose account these tests start empty (the database is shared between test files)."""
    sign_in(client, google, "alice@example.com")
    for p in ("bitpanda", "trade-republic", "flatex"):
        client.delete(f"/api/integrations/{p}")
    return client


def test_parses_trade_republic_export():
    fmt, txs = parse_file(TR)
    assert fmt == "trade-republic" and txs.skipped == {"SPLIT": 1, "DIVIDEND in USD": 1}
    assert [t.type for t in txs] == ["DEPOSIT", "BUY", "BUY", "DIVIDEND", "INTEREST", "WITHDRAWAL", "SELL"]  # oldest first
    dep, buy, btc, div, interest, card, sell = txs
    assert (buy.symbol, buy.quantity, buy.amount_eur, buy.fee_eur) == (ISIN, 10, -1000, 1)
    assert (btc.symbol, btc.asset_class) == ("BTC", "CRYPTO")
    assert (div.symbol, div.amount_eur, div.tax_withheld_eur, div.quantity) == (ISIN, 10, 2.75, 0)
    assert (interest.symbol, interest.tax_withheld_eur, card.amount_eur) == (None, 0.5, -6.4)
    assert (sell.quantity, sell.amount_eur, sell.tax_withheld_eur) == (4, 440, 11)


def test_subscription_without_amount_is_valued_at_its_price():
    text = "\n".join([TR.splitlines()[0], tr_row("2026-01-02", "DELIVERY", "FREE_RECEIPT", "STOCK", "Z", "US0000000003", "3", "20")])
    assert parse_file(text)[1][0].amount_eur == -60


def test_csv_integration_lifecycle(user):
    assert row(user, "trade-republic") is None
    assert user.put("/api/integrations/trade-republic", json={"withholds_kest": False}).status_code == 200
    r = row(user, "trade-republic")
    assert (r["status"], r["kind"], r["withholds_kest"], r["last_import"]) == ("empty", "csv", False, None)

    wrong = upload(user, "trade-republic", FLATEX_DEPOT)
    assert wrong.status_code == 422 and "not a Trade Republic export" in wrong.json()["detail"]
    assert row(user, "trade-republic")["status"] == "empty"

    first, again = upload(user, "trade-republic", TR).json(), upload(user, "trade-republic", TR).json()
    assert (first["added"], again["added"], again["duplicates"]) == (7, 0, 7) and first["skipped"]["SPLIT"] == 1
    r = row(user, "trade-republic")
    assert (r["status"], r["transactions"], r["withholds_kest"]) == ("active", 7, False)

    user.delete("/api/integrations/trade-republic")
    assert row(user, "trade-republic") is None  # disconnected, but the data stays
    assert next(b for b in user.get("/api/brokers").json() if b["name"] == "Trade Republic")["transactions"] == 7


def test_removing_an_empty_csv_integration_leaves_no_broker(user):
    user.post("/api/brokers", json={"name": "FLATEX"})
    user.put("/api/integrations/flatex", json={})
    assert [b["name"] for b in user.get("/api/brokers").json() if b["name"].lower() == "flatex"] == ["Flatex"]
    user.delete("/api/integrations/flatex")
    assert "Flatex" not in [b["name"] for b in user.get("/api/brokers").json()]


def test_earlier_imports_show_up_by_themselves(client, google):
    sign_in(client, google, "bob@example.com")
    assert row(client, "flatex") is None
    client.post("/api/import", files={"file": ("d.csv", FLATEX_DEPOT.encode())})
    assert row(client, "flatex")["status"] == "active"


def test_bitpanda_status_follows_the_key(user, monkeypatch):
    assert user.put("/api/integrations/bitpanda", json={"api_key": " "}).status_code == 422
    user.put("/api/bitpanda/key", json={"api_key": "k" * 28 + "wxyz"})  # a key saved the old way is there too
    r = row(user, "bitpanda")
    assert (r["status"], r["key_hint"], r["own_key"]) == ("unchecked", "wxyz", True)
    assert "k" * 28 not in user.get("/api/integrations").text

    outcome = {"ok": False, "checks": [], "message": "Bitpanda rejected the key (401)."}
    monkeypatch.setattr(bitpanda_api, "check_key", lambda key: outcome)
    user.post("/api/bitpanda/test", json={"api_key": "another"})
    assert row(user, "bitpanda")["status"] == "unchecked"  # testing a pasted key says nothing about the saved one
    user.post("/api/bitpanda/test", json={})
    assert (row(user, "bitpanda")["status"], row(user, "bitpanda")["problem"]) == ("error", outcome["message"])
    outcome["ok"] = True
    user.post("/api/bitpanda/test", json={})
    assert row(user, "bitpanda")["status"] == "active"

    monkeypatch.setattr(bitpanda_api, "sync", lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("no route")))
    assert user.post("/api/bitpanda/sync").status_code == 502
    assert "Could not reach Bitpanda" in row(user, "bitpanda")["problem"]

    user.put("/api/integrations/bitpanda", json={"api_key": "new-key"})
    assert row(user, "bitpanda")["status"] == "unchecked"
    user.delete("/api/integrations/bitpanda")
    assert row(user, "bitpanda") is None


def test_unknown_or_unsuitable_provider(user):
    assert user.put("/api/integrations/kraken", json={}).status_code == 404
    assert upload(user, "bitpanda", FLATEX_DEPOT).status_code == 400
