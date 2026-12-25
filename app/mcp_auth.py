"""Who may use the MCP server: OAuth sign-in for Claude, on top of the app's own Google sign-in.

Claude finds these endpoints by itself. It registers as a client, sends the person to /mcp/approve, and gets a token
once they press Allow there. A token stands for one person and only ever reads that person's data. Tokens are stored
as hashes; Settings → Claude lists the connections and can end them.
"""
import hashlib
import html
import logging
import secrets
import time
from datetime import timedelta

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from itsdangerous import BadData, URLSafeTimedSerializer
from mcp.server.auth.provider import (
    AccessToken, AuthorizationCode, AuthorizationParams, AuthorizeError, RefreshToken, RegistrationError, TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import InvalidRedirectUriError, OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app import auth
from app.auth import user_db
from app.db import SessionLocal, get_session
from app.models import McpClient, McpConnection, User, utcnow

SCOPE = "portfolio:read"
MCP_PATH = "/mcp"
CODE_TTL_S = 5 * 60
APPROVAL_TTL_S = 15 * 60
ACCESS_TTL = timedelta(hours=1)
REFRESH_TTL = timedelta(days=90)  # since the last refresh, so a connection in use does not end
MAX_CLIENT_BYTES = 8_000
MAX_UNUSED_CLIENTS = 500

# Where an approval may send people back to. Anyone can register a client and call it "Claude", so this is what keeps
# a stranger's site from collecting an approval: only Claude itself, or a program on the person's own computer.
CLAUDE_CALLBACKS = {"https://claude.ai/api/mcp/auth_callback", "https://claude.com/api/mcp/auth_callback"}
LOOPBACK = {"localhost", "127.0.0.1", "[::1]"}

log = logging.getLogger("portfolio")
router = APIRouter()


def mcp_url() -> str:
    return auth.public_url() + MCP_PATH


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _is_loopback(uri: AnyUrl) -> bool:
    return uri.scheme == "http" and uri.host in LOOPBACK


class Client(OAuthClientInformationFull):
    def validate_redirect_uri(self, redirect_uri: AnyUrl | None) -> AnyUrl:
        """Claude Code listens on a different local port each time, so ports don't count there (RFC 8252, 7.3)."""
        try:
            return super().validate_redirect_uri(redirect_uri)
        except InvalidRedirectUriError:
            if redirect_uri is not None and _is_loopback(redirect_uri) and any(
                _is_loopback(u) and (u.host, u.path) == (redirect_uri.host, redirect_uri.path) for u in self.redirect_uris or []
            ):
                return redirect_uri
            raise


class Provider:
    """Storage behind the SDK's /register, /authorize, /token and /revoke endpoints."""

    def __init__(self) -> None:
        self._codes: dict[str, AuthorizationCode] = {}  # short-lived and single use, so memory is enough

    # ---- clients ----
    async def get_client(self, client_id: str) -> Client | None:
        with SessionLocal() as s:
            row = s.get(McpClient, client_id)
            return Client.model_validate_json(row.data) if row else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if not all(str(u) in CLAUDE_CALLBACKS or _is_loopback(u) for u in client_info.redirect_uris or []):
            raise RegistrationError("invalid_redirect_uri", "Only Claude, or an app on your own computer, can connect")
        data = client_info.model_dump_json(exclude_none=True)
        if len(data) > MAX_CLIENT_BYTES:
            raise RegistrationError("invalid_client_metadata", "Too much client metadata")
        # Registration is open to anyone, so clients that nobody approved are dropped after a day.
        unused = McpClient.client_id.not_in(select(McpConnection.client_id))
        with SessionLocal() as s:
            s.execute(delete(McpClient).where(unused, McpClient.created_at < utcnow() - timedelta(days=1)))
            if s.scalar(select(func.count()).select_from(McpClient).where(unused)) >= MAX_UNUSED_CLIENTS:
                raise RegistrationError("invalid_client_metadata", "Too many registrations, try again tomorrow")
            s.add(McpClient(client_id=client_info.client_id, data=data))
            s.commit()

    # ---- approval ----
    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if params.resource and params.resource.rstrip("/") != mcp_url():
            raise AuthorizeError("invalid_target", f"This server is {mcp_url()}")
        blob = _sign("request", {"client_id": client.client_id, "params": params.model_dump(mode="json")})
        return f"{auth.public_url()}/mcp/approve?request={blob}"

    def issue_code(self, user: User, client_id: str, params: AuthorizationParams) -> str:
        now = time.time()
        self._codes = {k: c for k, c in self._codes.items() if c.expires_at > now}
        code = secrets.token_urlsafe(32)
        self._codes[code] = AuthorizationCode(
            code=code, scopes=[SCOPE], expires_at=now + CODE_TTL_S, client_id=client_id, subject=str(user.id),
            code_challenge=params.code_challenge, redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly, resource=mcp_url(),
        )
        return code

    async def load_authorization_code(self, client: OAuthClientInformationFull, authorization_code: str):
        return self._codes.get(authorization_code)

    # ---- tokens ----
    async def exchange_authorization_code(self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode):
        if self._codes.pop(authorization_code.code, None) is None:
            raise TokenError("invalid_grant", "authorization code was already used")
        user_id = int(authorization_code.subject)
        tokens, columns = _new_tokens()
        with SessionLocal() as s:
            s.execute(delete(McpConnection).where(McpConnection.user_id == user_id, McpConnection.client_id == client.client_id))
            s.add(McpConnection(user_id=user_id, client_id=client.client_id, name=_client_name(client), **columns))
            s.commit()
        return tokens

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        with SessionLocal() as s:
            row = _connection(s, McpConnection.refresh_hash == _hash(refresh_token), McpConnection.refresh_expires > utcnow())
            return row and RefreshToken(token=refresh_token, client_id=row.client_id, scopes=[SCOPE], subject=str(row.user_id))

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]):
        tokens, columns = _new_tokens()
        with SessionLocal() as s:
            done = s.execute(update(McpConnection).where(McpConnection.refresh_hash == _hash(refresh_token.token)).values(**columns))
            s.commit()
        if not done.rowcount:
            raise TokenError("invalid_grant", "refresh token was already used")
        return tokens

    async def load_access_token(self, token: str) -> AccessToken | None:
        with SessionLocal() as s:
            row = _connection(s, McpConnection.access_hash == _hash(token), McpConnection.access_expires > utcnow())
            if row is None:
                return None
            if row.last_used is None or row.last_used < utcnow() - timedelta(minutes=1):
                row.last_used = utcnow()
                s.commit()
            return AccessToken(token=token, client_id=row.client_id, scopes=[SCOPE], resource=mcp_url(), subject=str(row.user_id))

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        h = _hash(token.token)
        with SessionLocal() as s:
            s.execute(delete(McpConnection).where((McpConnection.access_hash == h) | (McpConnection.refresh_hash == h)))
            s.commit()


provider = Provider()


def _new_tokens() -> tuple[OAuthToken, dict]:
    access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    return (
        OAuthToken(access_token=access, refresh_token=refresh, expires_in=int(ACCESS_TTL.total_seconds()), scope=SCOPE),
        {"access_hash": _hash(access), "access_expires": utcnow() + ACCESS_TTL,
         "refresh_hash": _hash(refresh), "refresh_expires": utcnow() + REFRESH_TTL},
    )


def _connection(s: Session, *where) -> McpConnection | None:
    """The connection with this token, if its owner may still use the app."""
    row = s.scalar(select(McpConnection).where(*where))
    user = s.get(User, row.user_id) if row else None
    return row if user and auth.sign_in_ready() and auth.is_allowed(user.email) else None


def _client_name(client: OAuthClientInformationFull) -> str:
    return (client.client_name or "Unnamed app")[:64]


# ---- the page where a person approves a connection ----

def _sign(purpose: str, data: dict) -> str:
    return URLSafeTimedSerializer(auth.session_secret(), salt="mcp-" + purpose).dumps(data)


def _unsign(purpose: str, blob: str) -> dict | None:
    try:
        return URLSafeTimedSerializer(auth.session_secret(), salt="mcp-" + purpose).loads(blob, max_age=APPROVAL_TTL_S)
    except BadData:
        return None


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    # Not in a frame: another site could otherwise lay its own buttons over Allow.
    return HTMLResponse(f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} · Portfolio Tracker</title><link rel="stylesheet" href="/static/styles.css"></head>
<body><main class="login"><div class="card login-card"><div class="logo h">freedom<span class="pos">.</span>desk</div>
<h1>{title}</h1>{body}</div></main></body></html>""", status_code=status, headers={
        "Cache-Control": "no-store", "X-Frame-Options": "DENY", "Content-Security-Policy": "frame-ancestors 'none'",
        "Referrer-Policy": "no-referrer"})


def _expired() -> HTMLResponse:
    return _page("Request expired", "<p>Go back to Claude and connect again.</p>", 400)


def _signed_in(request: Request, session: Session) -> User | None:
    uid = request.session.get("uid")
    user = session.get(User, uid) if uid else None
    return user if user and auth.is_allowed(user.email) else None


@router.get("/mcp/approve", include_in_schema=False)
async def approve_page(request: Request, session: Session = Depends(get_session)):
    blob = request.query_params.get("request", "")
    pending = _unsign("request", blob)
    client = await provider.get_client(pending["client_id"]) if pending else None
    if client is None:
        return _expired()
    user = _signed_in(request, session)
    if user is None:
        auth.return_after_login(request, f"/mcp/approve?request={blob}")
        return RedirectResponse("/login", status_code=303)
    target = AnyUrl(pending["params"]["redirect_uri"])
    where = "an app on this computer. Only allow this if you just started it yourself" if _is_loopback(target) else target.host
    # Bound to this person, so a request that somebody else started can't be submitted for them unseen.
    consent = _sign("consent", {**pending, "uid": user.id})
    return _page(f"Connect {html.escape(_client_name(client))}?", f"""
<p>It will be able to <b>read</b> the portfolio of {html.escape(user.email)}: holdings, transactions, value history,
expenses, tax report and freedom plan. It can't change anything and doesn't see your API keys.</p>
<p class="mut">Access goes to {html.escape(where)}. You can end it at any time under Settings → Claude.</p>
<form method="post" action="/mcp/approve" class="actions"><input type="hidden" name="consent" value="{consent}">
<button class="btn" name="answer" value="allow">Allow</button><button class="btn ghost" name="answer" value="deny">Cancel</button></form>""")


@router.post("/mcp/approve", include_in_schema=False)
async def approve(request: Request, consent: str = Form(""), answer: str = Form(""), session: Session = Depends(get_session)):
    pending, user = _unsign("consent", consent), _signed_in(request, session)
    if pending is None or user is None or pending["uid"] != user.id or await provider.get_client(pending["client_id"]) is None:
        return _expired()
    params = AuthorizationParams.model_validate(pending["params"])
    if answer == "allow":
        log.info("%s connected an app over MCP", user.email)
        result = {"code": provider.issue_code(user, pending["client_id"], params)}
    else:
        result = {"error": "access_denied"}
    return RedirectResponse(construct_redirect_uri(str(params.redirect_uri), **result, state=params.state), status_code=303)


# ---- Settings → Claude ----

@router.get("/api/mcp")
def mcp_status(request: Request, session: Session = Depends(user_db)):
    return {
        "url": mcp_url() if request.app.state.mcp_enabled else None,
        "connections": [
            {"id": c.id, "name": c.name, "created_at": c.created_at.isoformat() + "Z",
             "last_used": c.last_used.isoformat() + "Z" if c.last_used else None}
            for c in session.scalars(select(McpConnection).where(McpConnection.refresh_expires > utcnow()).order_by(McpConnection.id))
        ],
    }


@router.delete("/api/mcp/connections/{connection_id}")
def disconnect(connection_id: int, session: Session = Depends(user_db)):
    row = session.scalar(select(McpConnection).where(McpConnection.id == connection_id))  # filtered to this user's
    if row is None:
        raise HTTPException(404, "Unknown connection")
    session.delete(row)
    session.commit()
    return {"deleted": True}
