import os
import tempfile

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())

from fastapi.testclient import TestClient  # noqa: E402

from app import changelog  # noqa: E402
from app.main import app  # noqa: E402


def test_parse_versions_dates_and_items():
    text = """# Changelog
<!-- ## 9.9.9 · 2000-01-01
- hidden example -->
## 1.1.0 · 2026-12-18
- Footer changelog
* Second item

## 1.0.0
- First
"""
    assert changelog.parse(text) == [
        {"version": "1.1.0", "date": "2026-12-18", "changes": ["Footer changelog", "Second item"]},
        {"version": "1.0.0", "date": None, "changes": ["First"]},
    ]


def test_shipped_changelog_is_valid():
    releases = changelog.releases()
    assert releases, "app/CHANGELOG.md has no entries"
    for r in releases:
        assert r["date"] and r["changes"], r


def test_changelog_endpoint():
    with TestClient(app) as client:
        r = client.get("/api/changelog")
    assert r.status_code == 200
    assert r.json()[0] == changelog.releases()[0]


def test_changelog_needs_sign_in_when_google_is_on(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "secret")
    with TestClient(app) as client:
        assert client.get("/api/changelog").status_code == 401
