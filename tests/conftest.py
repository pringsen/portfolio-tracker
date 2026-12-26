import os
import tempfile

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ["LIVE_PRICES"] = "false"  # no requests to the price sources; test_prices.py uses stand-ins

import pytest  # noqa: E402
from fastapi.responses import RedirectResponse  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import auth  # noqa: E402
from app.main import app  # noqa: E402  (before a test sets PUBLIC_URL, which would limit the cookie to HTTPS)


class FakeGoogle:
    """Stands in for Authlib's Google client: the callback 'returns' whoever is set as .next_user."""

    next_user: dict = {}

    async def authorize_redirect(self, request, redirect_uri, **kw):
        return RedirectResponse(f"https://accounts.google.com/o/oauth2/auth?redirect_uri={redirect_uri}")

    async def authorize_access_token(self, request):
        return {"userinfo": self.next_user}


@pytest.fixture
def google(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "secret")
    monkeypatch.setenv("ALLOWED_EMAILS", "alice@example.com, bob@example.com, tester@example.com")
    monkeypatch.setenv("OWNER_EMAIL", "owner@example.com")
    monkeypatch.setenv("PUBLIC_URL", "https://pt.example.com")
    fake = FakeGoogle()
    monkeypatch.setattr(auth, "oauth_client", lambda: fake)
    return fake


def sign_in(client: TestClient, fake: FakeGoogle, email: str, sub: str | None = None):
    fake.next_user = {"sub": sub or "sub-" + email, "email": email, "email_verified": True, "name": email.split("@")[0]}
    return client.get("/auth/callback", follow_redirects=False)


@pytest.fixture
def client(google):
    """A test client signed in as tester@example.com."""
    with TestClient(app) as c:
        sign_in(c, google, "tester@example.com")
        yield c
