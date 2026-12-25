"""Sign-in with Google (OpenID Connect) and the current user.

Configuration, all through the container's environment:

GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET  OAuth client of type "Web application". Sign-in is mandatory: without
                                         these (and ALLOWED_EMAILS or OWNER_EMAIL) nobody can get in, and the
                                         sign-in page says what is missing.
PUBLIC_URL                               Address people open, e.g. https://portfolio.example.com. Used for the
                                         redirect URI https://<PUBLIC_URL>/auth/callback that Google calls back.
ALLOWED_EMAILS                           Comma-separated Google accounts that may sign in, or * for anyone.
OWNER_EMAIL                              Account that takes over the data from before sign-in existed. If unset,
                                         the first account to sign in does.
SESSION_SECRET                           Key for the sign-in cookie. If unset, one is created in DATA_DIR.
"""
import logging
import os
import secrets
import time
from urllib.parse import quote

from authlib.integrations.starlette_client import OAuth, OAuthError
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import DATA_DIR, SessionLocal, get_session, user_session
from app.models import User, utcnow

GOOGLE_METADATA = "https://accounts.google.com/.well-known/openid-configuration"
SESSION_DAYS = 30
log = logging.getLogger("portfolio")
router = APIRouter()


def missing_settings() -> list[str]:
    """Environment variables that must be set before anyone can sign in."""
    missing = [k for k in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET") if not os.environ.get(k, "").strip()]
    if not (os.environ.get("ALLOWED_EMAILS", "").strip() or os.environ.get("OWNER_EMAIL", "").strip()):
        missing.append("ALLOWED_EMAILS")
    return missing


def sign_in_ready() -> bool:
    return not missing_settings()


def public_url() -> str:
    return os.environ.get("PUBLIC_URL", "").strip().rstrip("/")


def session_secret() -> str:
    if secret := os.environ.get("SESSION_SECRET", "").strip():
        return secret
    path = DATA_DIR / "session_secret"
    if not path.exists():
        path.write_text(secrets.token_urlsafe(48))
        path.chmod(0o600)
    return path.read_text().strip()


def cookie_secure() -> bool:
    return public_url().startswith("https://")


def is_allowed(email: str | None) -> bool:
    allowed = {e.strip().lower() for e in os.environ.get("ALLOWED_EMAILS", "").split(",") if e.strip()}
    owner = os.environ.get("OWNER_EMAIL", "").strip().lower()
    if owner:
        allowed.add(owner)
    return bool(email) and ("*" in allowed or email.lower() in allowed)


_oauth: OAuth | None = None


def oauth_client():
    global _oauth
    if _oauth is None:
        _oauth = OAuth()
        _oauth.register(
            "google",
            client_id=os.environ["GOOGLE_CLIENT_ID"],
            client_secret=os.environ["GOOGLE_CLIENT_SECRET"],
            server_metadata_url=GOOGLE_METADATA,
            client_kwargs={"scope": "openid email profile"},
        )
    return _oauth.google


# ---- users ----

def user_from_google(session: Session, info: dict) -> User:
    """Find or create the user for a verified Google identity. Commits."""
    sub, email = info["sub"], (info.get("email") or "").lower()
    user = session.scalar(select(User).where(User.google_sub == sub))
    if user is None:
        user = _claim_owner(session, email)
    if user is None:
        user = User(google_sub=sub, is_owner=_is_owner_email(session, email))
        session.add(user)
        log.info("New user %s", email)
    user.google_sub, user.email = sub, email
    user.name, user.picture = info.get("name") or email, info.get("picture") or ""
    user.last_login = utcnow()
    session.commit()
    return user


def _is_owner_email(session: Session, email: str) -> bool:
    """OWNER_EMAIL, or if that is unset, the first account ever to sign in."""
    owner = os.environ.get("OWNER_EMAIL", "").strip().lower()
    if owner:
        return email == owner
    return session.scalar(select(User.id).where(User.google_sub.is_not(None))) is None


def _claim_owner(session: Session, email: str) -> User | None:
    """Hand the data from before sign-in existed (an owner user without a Google account) to the owner's account."""
    unclaimed = session.scalar(select(User).where(User.is_owner.is_(True), User.google_sub.is_(None)))
    if unclaimed is not None and _is_owner_email(session, email):
        log.info("%s takes over the existing data", email)
        return unclaimed
    return None


def current_user(request: Request, session: Session = Depends(get_session)) -> User:
    if not sign_in_ready():
        raise HTTPException(503, "Sign-in is not set up. Missing: " + ", ".join(missing_settings()))
    uid = request.session.get("uid")
    user = session.get(User, uid) if uid else None
    if user is None or not is_allowed(user.email):
        request.session.clear()
        raise HTTPException(401, "Not signed in")
    return user


def user_db(user: User = Depends(current_user)):
    """Database session that only sees the signed-in user's data."""
    with user_session(user.id) as s:
        yield s


# ---- routes ----

def _redirect_uri(request: Request) -> str:
    return f"{public_url()}/auth/callback" if public_url() else str(request.url_for("auth_callback"))


def return_after_login(request: Request, path: str) -> None:
    """Remember where to go once the person has signed in. Only for paths of this app."""
    request.session["next"] = [path, time.time() + 15 * 60]


def _next_page(request: Request) -> str:
    path, until = request.session.get("next") or ("/", 0)
    return path if time.time() < until else "/"


def _to_login(error: str) -> RedirectResponse:
    return RedirectResponse(f"/login?error={quote(error)}", status_code=303)


@router.get("/auth/status")
def auth_status():
    """Public: tells the sign-in page whether sign-in is configured."""
    return {"ready": sign_in_ready(), "missing": missing_settings()}


@router.get("/auth/login")
async def auth_login(request: Request):
    if not sign_in_ready():
        return RedirectResponse("/login", status_code=303)
    return await oauth_client().authorize_redirect(request, _redirect_uri(request), prompt="select_account")


@router.get("/auth/callback", name="auth_callback")
async def auth_callback(request: Request):
    if not sign_in_ready():
        return RedirectResponse("/login", status_code=303)
    try:
        token = await oauth_client().authorize_access_token(request)
    except OAuthError as exc:
        log.warning("Google sign-in failed: %s", exc.error)
        return _to_login("Google sign-in failed or was cancelled. Please try again.")
    info = token.get("userinfo") or {}
    if not info.get("email_verified"):
        return _to_login("Your Google account has no verified email address.")
    if not is_allowed(info.get("email")):
        log.warning("Refused sign-in from %s (not in ALLOWED_EMAILS)", info.get("email"))
        return _to_login(f"{info.get('email')} is not allowed to use this tracker. Ask the admin to add it.")
    with SessionLocal() as s:
        user = user_from_google(s, info)
    if os.environ.get("SEED_DEMO", "").lower() in {"1", "true", "yes"}:
        from app.seed import seed_demo  # demo data for a new, empty account

        with user_session(user.id) as s:
            seed_demo(s)
    target = _next_page(request)
    request.session.clear()
    request.session["uid"] = user.id
    return RedirectResponse(target, status_code=303)


@router.post("/auth/logout")
def auth_logout(request: Request):
    request.session.clear()
    return {"signed_out": True}


@router.get("/api/me")
def me(user: User = Depends(current_user)):
    return {
        "email": user.email,
        "name": user.name,
        "picture": user.picture,
        "is_owner": user.is_owner,
    }
