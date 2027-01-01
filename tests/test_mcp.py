"""MCP server: connecting the way Claude does, what each tool returns, and who gets in."""
import base64
import hashlib
import re
from datetime import date, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app import mcp_auth
from app.db import SessionLocal
from app.main import app
from app.models import McpClient, McpConnection, utcnow
from tests.conftest import sign_in

URL = "https://pt.example.com/mcp"
CALLBACK = "https://claude.ai/api/mcp/auth_callback"
VERIFIER = "v" * 64
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).decode().rstrip("=")
CSV = """Date,Asset,Platform,Type,Quantity,Fee,Fee Currency,Price,Price Currency,FX Rate,Value EUR,Comment,PositionChange
"19.10.2025 07:56:40",BTC,Bitpanda,buy,"0,01",0,BTC,"50000",EUR,"1,000000","500,00 €",mcp-1,"0,01"
"20.10.2025 07:56:40",ETH,Bitpanda,buy,"1",0,ETH,"2000",EUR,"1,000000","2000,00 €",mcp-2,"1"
"""


@pytest.fixture
def web(google):
    with TestClient(app) as c:
        yield c


def register(c, *redirects, **extra):
    return c.post("/register", json={"client_name": "Claude", "redirect_uris": list(redirects or [CALLBACK]),
                                     "token_endpoint_auth_method": "none", **extra})


def authorize(c, client_id, redirect=CALLBACK, **extra):
    r = c.get("/authorize", follow_redirects=False, params={
        "client_id": client_id, "redirect_uri": redirect, "response_type": "code", "code_challenge": CHALLENGE,
        "code_challenge_method": "S256", "state": "st", "resource": URL, **extra})
    return r.headers.get("location", "").removeprefix("https://pt.example.com")


def answer(c, approve_path, choice="allow"):
    consent = re.search(r'name="consent" value="([^"]+)"', c.get(approve_path).text)[1]
    return c.post("/mcp/approve", data={"consent": consent, "answer": choice}, follow_redirects=False)


def token(c, client_id, **form):
    return c.post("/token", data={"client_id": client_id, **form})


def connect(c, redirect=CALLBACK):
    client_id = register(c, redirect).json()["client_id"]
    back = answer(c, authorize(c, client_id, redirect)).headers["location"]
    q = parse_qs(urlsplit(back).query)
    assert back.startswith(redirect) and q["state"] == ["st"]
    form = dict(grant_type="authorization_code", code=q["code"][0], redirect_uri=redirect, code_verifier=VERIFIER, resource=URL)
    r = token(c, client_id, **form)
    assert r.status_code == 200, r.text
    assert token(c, client_id, **form).json()["error"] == "invalid_grant"  # a code works once
    return client_id, r.json()


def rpc(c, access, method, params=None):
    return c.post("/mcp", headers={"Authorization": f"Bearer {access}", "Accept": "application/json, text/event-stream"},
                  json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})


def call(c, access, tool, **args):
    r = rpc(c, access, "tools/call", {"name": tool, "arguments": args})
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    assert not result.get("isError"), result
    return result["structuredContent"]


def test_claude_finds_its_way_from_the_401(web):
    r = web.post("/mcp", json={})
    assert r.status_code == 401
    meta = re.search(r'resource_metadata="https://pt.example.com([^"]+)"', r.headers["www-authenticate"])[1]
    resource = web.get(meta).json()
    assert resource["resource"] == URL and resource["authorization_servers"] == ["https://pt.example.com"]
    server = web.get("/.well-known/oauth-authorization-server").json()
    assert server["issuer"] == "https://pt.example.com" and server["code_challenge_methods_supported"] == ["S256"]
    assert server["registration_endpoint"] == "https://pt.example.com/register"
    assert "none" in server["token_endpoint_auth_methods_supported"]


def test_tools_return_only_the_persons_own_data(web, google):
    sign_in(web, google, "alice@example.com", sub="mcp-alice")
    web.post("/api/import", files={"file": ("a.csv", CSV.encode())})
    account = web.get("/api/brokers").json()[0]["id"]
    assert web.patch(f"/api/brokers/{account}", json={"cash_eur": 700, "cash_on": date.today().isoformat()}).status_code == 200
    web.post("/api/expenses", json={"position": "Rent", "category": "Rent", "cost_eur": 1000})
    _, alice = connect(web)
    sign_in(web, google, "bob@example.com", sub="mcp-bob")
    _, bob = connect(web)
    web.cookies.clear()  # the token alone decides, not the browser's sign-in
    a, b = alice["access_token"], bob["access_token"]

    tools = rpc(web, a, "tools/list").json()["result"]["tools"]
    assert len(tools) == 11 and all(t["annotations"]["readOnlyHint"] for t in tools)

    summary = call(web, a, "get_portfolio_summary")
    assert (summary["net_worth_eur"], summary["assets_eur"], summary["cash_eur"]) == (3200, 2500, 700)
    assert summary["unrealized_eur"] == 2500 - summary["cost_eur"]  # cash is no gain
    assert [h["symbol"] for h in call(web, a, "get_holdings")["holdings"]] == ["ETH", "BTC"]
    assert call(web, a, "get_holdings", asset_class="stocks")["holdings"] == []
    txs = call(web, a, "list_transactions", broker="bitpanda", type="BUY", limit=1)
    assert (txs["total"], txs["sum_amount_eur"], [t["symbol"] for t in txs["transactions"]]) == (2, -2500, ["ETH"])
    assert call(web, a, "list_transactions", symbol="btc", start="2025-10-19", end="2025-10-19")["total"] == 1
    assert call(web, a, "list_transactions", symbol="%")["total"] == 0
    assert call(web, a, "get_value_history")["points"][-1]["value_eur"] == 2500
    report, form = call(web, a, "get_year_report", year=2025), call(web, a, "get_tax_return", year=2025)
    assert report["year"] == 2025 and report["tax"] == {**form["totals"], "open_points": len(form["open"])}  # one answer about tax
    assert round(report["start_value_eur"] + report["net_contributions_eur"] + report["gain_eur"], 2) == report["end_value_eur"]
    assert "kest_withheld_eur" in call(web, a, "get_year_report", year=2021)["tax"]  # before the form knew coins
    assert call(web, a, "list_expenses")["monthly_total_eur"] == 1000
    free = call(web, a, "simulate_freedom", monthly_spend=500, shock=0.5)
    assert (free["scenario"]["monthly_spend"], free["rows"][0]["assets"]) == (500, 1600)
    assert free["range"]["volatility"] == 0.43 and "50" in free["range"]["years"] and "bands" not in free["range"]
    assert call(web, a, "simulate_freedom", volatility=0.1)["range"]["volatility"] == 0.1

    assert call(web, b, "get_portfolio_summary")["net_worth_eur"] == 0
    assert call(web, b, "list_transactions")["total"] == 0
    assert call(web, b, "list_expenses")["expenses"] == []
    bad = rpc(web, a, "tools/call", {"name": "list_transactions", "arguments": {"limit": 100000}}).json()
    assert bad["result"]["isError"]


def test_sign_in_first_then_back_to_the_approval(web, google):
    path = authorize(web, register(web).json()["client_id"])
    assert web.get(path, follow_redirects=False).headers["location"] == "/login"
    assert sign_in(web, google, "alice@example.com").headers["location"] == path
    page = web.get(path)
    assert "alice@example.com" in page.text and "claude.ai" in page.text and page.headers["x-frame-options"] == "DENY"
    assert sign_in(web, google, "alice@example.com").headers["location"] == "/"  # only once


def test_approval_can_be_refused_and_is_personal(web, google):
    sign_in(web, google, "alice@example.com")
    path = authorize(web, register(web).json()["client_id"])
    assert "error=access_denied" in answer(web, path, "deny").headers["location"]
    consent = re.search(r'name="consent" value="([^"]+)"', web.get(path).text)[1]
    sign_in(web, google, "bob@example.com")
    assert web.post("/mcp/approve", data={"consent": consent, "answer": "allow"}).status_code == 400
    raw = path.split("request=")[1]  # what a stranger could get hold of is not a consent
    assert web.post("/mcp/approve", data={"consent": raw, "answer": "allow"}).status_code == 400
    assert web.get("/mcp/approve?request=junk").status_code == 400


def test_only_claude_or_this_computer_can_connect(web, google):
    for bad in ("https://evil.example/cb", "https://claude.ai.evil.example/api/mcp/auth_callback", "https://claude.ai/elsewhere",
                "http://localhost.evil.example/cb"):
        assert register(web, bad).json()["error"] == "invalid_redirect_uri"
        assert register(web, CALLBACK, bad).status_code == 400
    assert register(web, client_name="x" * 9000).status_code == 400
    evil = register(web, client_name="<img src=x>").json()["client_id"]
    sign_in(web, google, "alice@example.com")
    assert "<img src=x>" not in web.get(authorize(web, evil)).text

    code = register(web, "http://localhost:1111/callback").json()["client_id"]  # Claude Code: another port next time
    assert authorize(web, code, "http://localhost:2222/callback").startswith("/mcp/approve")
    assert authorize(web, code, "http://localhost:2222/other") == ""
    assert authorize(web, code, CALLBACK) == ""
    assert "invalid_target" in authorize(web, code, "http://localhost:1111/callback", resource="https://other.example/mcp")


def test_refresh_rotates_and_wrong_verifier_fails(web, google):
    sign_in(web, google, "alice@example.com")
    client_id, old = connect(web)
    new = token(web, client_id, grant_type="refresh_token", refresh_token=old["refresh_token"])
    assert new.status_code == 200
    assert rpc(web, old["access_token"], "tools/list").status_code == 401
    assert rpc(web, new.json()["access_token"], "tools/list").status_code == 200
    again = token(web, client_id, grant_type="refresh_token", refresh_token=old["refresh_token"])
    assert again.status_code == 400 and again.json()["error"] == "invalid_grant"
    other = register(web).json()["client_id"]
    assert token(web, other, grant_type="refresh_token", refresh_token=new.json()["refresh_token"]).status_code == 400

    code = parse_qs(urlsplit(answer(web, authorize(web, client_id)).headers["location"]).query)["code"][0]
    r = token(web, client_id, grant_type="authorization_code", code=code, redirect_uri=CALLBACK, code_verifier="w" * 64)
    assert r.json()["error"] == "invalid_grant"


def test_access_ends(web, google, monkeypatch):
    sign_in(web, google, "bob@example.com", sub="mcp-bob2")
    client_id, t = connect(web)
    access = t["access_token"]
    assert rpc(web, access, "tools/list").status_code == 200
    with SessionLocal() as s:  # expired: refused, but can be refreshed
        s.execute(update(McpConnection).where(McpConnection.client_id == client_id).values(access_expires=utcnow() - timedelta(1)))
        s.commit()
        assert access not in str([(c.access_hash, c.refresh_hash) for c in s.scalars(select(McpConnection))])
    assert rpc(web, access, "tools/list").status_code == 401
    t = token(web, client_id, grant_type="refresh_token", refresh_token=t["refresh_token"]).json()

    monkeypatch.setenv("ALLOWED_EMAILS", "alice@example.com")
    assert rpc(web, t["access_token"], "tools/list").status_code == 401
    assert token(web, client_id, grant_type="refresh_token", refresh_token=t["refresh_token"]).status_code == 400
    monkeypatch.setenv("ALLOWED_EMAILS", "alice@example.com, bob@example.com")
    assert rpc(web, t["access_token"], "tools/list").status_code == 200

    status = web.get("/api/mcp").json()
    assert status["url"] == URL
    conn = status["connections"][-1]
    assert conn["name"] == "Claude" and conn["last_used"]
    sign_in(web, google, "alice@example.com")
    assert web.delete(f"/api/mcp/connections/{conn['id']}").status_code == 404  # not alice's to end
    sign_in(web, google, "bob@example.com", sub="mcp-bob2")
    assert web.delete(f"/api/mcp/connections/{conn['id']}").status_code == 200
    assert rpc(web, t["access_token"], "tools/list").status_code == 401


def test_unapproved_registrations_do_not_pile_up(web, monkeypatch):
    old = register(web).json()["client_id"]
    with SessionLocal() as s:
        s.execute(update(McpClient).where(McpClient.client_id == old).values(created_at=utcnow() - timedelta(days=2)))
        s.commit()
    register(web)
    with SessionLocal() as s:
        assert s.get(McpClient, old) is None
    monkeypatch.setattr(mcp_auth, "MAX_UNUSED_CLIENTS", 0)
    assert register(web).status_code == 400


@pytest.mark.parametrize("url", ["", "http://192.168.1.5:8080"])
def test_off_without_a_public_https_address(google, monkeypatch, url):
    monkeypatch.setenv("PUBLIC_URL", url)
    with TestClient(app) as c:
        assert c.post("/mcp", json={}).status_code == 503
        sign_in(c, google, "alice@example.com")
        assert c.get("/api/mcp").json()["url"] is None
        assert c.get("/api/summary").status_code == 200
