"""Settings page API: assumptions, profile, Bitpanda key test, brokers."""
import httpx
import pytest
from fastapi.testclient import TestClient

from app import bitpanda_api
from app.main import app
from tests.conftest import sign_in


def test_settings_roundtrip_and_validation(client):
    s = client.get("/api/settings").json()
    assert set(s) == {"inflation", "expected_return", "cash_return", "tax_on_yield", "kest_rate", "birth_year",
                      "pension_start_year", "pension_monthly_net", "monthly_savings", "risk_free_rate"}
    r = client.put("/api/settings", json={"inflation": "0,025", "birth_year": 1990.0, "pension_start_year": ""})
    assert r.status_code == 200, r.text
    assert r.json()["inflation"] == "0.025" and r.json()["birth_year"] == "1990" and r.json()["pension_start_year"] == ""

    bad = client.put("/api/settings", json={"expected_return": "0.07", "tax_on_yield": "27.5"})
    assert bad.status_code == 422 and bad.json()["detail"].startswith("tax_on_yield must be between")
    assert client.get("/api/settings").json()["expected_return"] == "0.10"  # nothing saved when one value is bad
    assert client.put("/api/settings", json={"birth_year": "abc"}).status_code == 422
    assert client.put("/api/settings", json={"bitpanda_api_key": "x"}).status_code == 400
    assert client.put("/api/settings", json={"whatever": "1"}).status_code == 400


def test_display_name(client):
    assert client.put("/api/me", json={"name": "  Phil  "}).json() == {"name": "Phil"}
    assert client.get("/api/me").json()["name"] == "Phil"
    assert client.put("/api/me", json={"name": "  "}).status_code == 422


def test_brokers_crud_and_isolation(client, google):
    r = client.post("/api/brokers", json={"name": "Trade Republic", "source": "csv", "withholds_kest": True})
    assert r.status_code == 201, r.text
    b = r.json()
    assert b["transactions"] == 0 and b["withholds_kest"] is True
    assert client.post("/api/brokers", json={"name": "trade republic"}).status_code == 409
    assert client.post("/api/brokers", json={"name": "X", "source": "fax"}).status_code == 422

    r = client.patch(f"/api/brokers/{b['id']}", json={"name": "TR", "withholds_kest": False})
    assert r.json()["name"] == "TR" and r.json()["withholds_kest"] is False

    csv = ("Date,Asset,Platform,Type,Quantity,Fee,Fee Currency,Price,Price Currency,FX Rate,Value EUR,Comment,PositionChange\n"
           '02.01.2026,BTC,Kraken,buy,"0,1",0,EUR,"40000",EUR,"1,0","4.000,00 €",k-1,"0,1"\n')
    assert client.post("/api/import", files={"file": ("t.csv", csv)}).status_code == 200
    kraken = next(x for x in client.get("/api/brokers").json() if x["name"] == "Kraken")
    assert kraken["transactions"] == 1
    r = client.delete(f"/api/brokers/{kraken['id']}")
    assert r.status_code == 409 and "1 transactions" in r.json()["detail"]

    sign_in(client, google, "alice@example.com")  # another user sees none of it and can't touch it
    assert b["id"] not in {x["id"] for x in client.get("/api/brokers").json()}
    assert client.patch(f"/api/brokers/{b['id']}", json={"name": "mine"}).status_code == 404
    assert client.delete(f"/api/brokers/{b['id']}").status_code == 404

    sign_in(client, google, "tester@example.com")
    assert client.delete(f"/api/brokers/{b['id']}").json() == {"deleted": True}


def handler_for(portfolio_status=200, operations_status=200):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-api-key"] == "k"
        if request.url.path == "/v1/portfolio":
            return httpx.Response(portfolio_status, json={"data": [{}, {}]})
        assert request.url.params["page_size"] == "1"
        return httpx.Response(operations_status, json={"data": []})
    return httpx.MockTransport(handler)


@pytest.mark.parametrize("p, o, ok, n_checks, words", [
    (200, 200, True, 2, "The key works"),
    (401, 200, False, 1, "rejected the key (401)"),
    (200, 403, False, 2, "only partly works"),  # details are in the checks
    (403, 403, False, 2, "lacks the 'balance' scope"),
    (500, 200, False, 1, "answered 500"),
])
def test_check_key(p, o, ok, n_checks, words):
    r = bitpanda_api.check_key("k", transport=handler_for(p, o))
    assert r["ok"] is ok and len(r["checks"]) == n_checks and words in r["message"]


def test_check_key_network_error_and_empty():
    def boom(request):
        raise httpx.ConnectError("Name or service not known")
    r = bitpanda_api.check_key("k", transport=httpx.MockTransport(boom))
    assert not r["ok"] and "Could not reach api.public.bitpanda.com" in r["message"]
    assert bitpanda_api.check_key("  ")["ok"] is False


def test_key_test_endpoint_uses_entered_or_saved_key(client, monkeypatch):
    seen = []
    monkeypatch.setattr(bitpanda_api, "check_key", lambda key: seen.append(key) or {"ok": True, "checks": [], "message": "fine"})
    assert client.post("/api/bitpanda/test", json={"api_key": " new "}).json()["key_source"] == "entered"
    client.put("/api/bitpanda/key", json={"api_key": "stored"})
    assert client.post("/api/bitpanda/test", json={}).json()["key_source"] == "saved"
    assert seen == ["new", "stored"]
    assert "stored" not in client.get("/api/settings").text


def test_settings_page_needs_sign_in(google):
    with TestClient(app) as c:
        assert all(c.get(p, follow_redirects=False).headers["location"] == "/login" for p in ("/", "/settings", "/accounts", "/charts"))
        sign_in(c, google, "tester@example.com")
        assert "Expected return" in c.get("/settings").text and "Brokers and wallets" in c.get("/accounts").text
