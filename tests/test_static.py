"""Pages must not run with scripts cached from an earlier version of the app."""
import re

import pytest

from app import main


@pytest.mark.parametrize("path", ["/", "/past", "/future", "/transactions", "/accounts", "/prices", "/settings", "/login"])
def test_pages_link_to_versioned_files(client, path):
    r = client.get(path)
    assert r.headers["cache-control"] == "no-cache"
    links = re.findall(r'(?:src|href)="(/static/[^"]+)"', r.text)
    assert links and all(re.search(r"\?v=[0-9a-f]{10}$", link) for link in links)
    for link in links:
        f = client.get(link)
        assert f.status_code == 200 and f.headers["cache-control"] == "no-cache"


def test_version_changes_with_the_content(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "STATIC", tmp_path)
    (tmp_path / "p.html").write_text('<script src="/static/a.js"></script>')
    (tmp_path / "a.js").write_text("one")
    before = main.page("p.html").body
    assert main.page("p.html").body == before
    (tmp_path / "a.js").write_text("two")
    assert main.page("p.html").body != before
