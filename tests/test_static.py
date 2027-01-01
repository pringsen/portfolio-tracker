"""Pages must not run with scripts cached from an earlier version of the app."""
import re

import pytest

from app import main


@pytest.mark.parametrize("path", ["/", "/performance", "/projection", "/expenses", "/tax-return", "/transactions", "/accounts", "/charts", "/settings", "/login"])
def test_pages_link_to_versioned_files(client, path):
    r = client.get(path)
    assert r.headers["cache-control"] == "no-cache"
    links = re.findall(r'(?:src|href)="(/static/[^"]+)"', r.text)
    assert links and all(re.search(r"\?v=[0-9a-f]{10}$", link) for link in links)
    for link in links:
        f = client.get(link)
        assert f.status_code == 200 and "immutable" in f.headers["cache-control"]


@pytest.mark.parametrize("query", ["", "?v=", "?v=0123456789"])
def test_files_without_their_version_are_not_kept(client, query):
    """Also not under the version of an update that isn't running yet."""
    assert client.get("/static/app.js" + query).headers["cache-control"] == "no-cache"


def test_answers_are_compressed_but_not_documents_and_mcp(client):
    assert client.get("/static/app.js").headers["content-encoding"] == "gzip"
    assert client.get("/api/dashboard").headers["content-encoding"] == "gzip"
    doc = client.post("/api/documents", files={"file": ("a.txt", b"x" * 5000)}, data={"kind": "OTHER"}).json()
    r = client.get(f"/api/documents/{doc['id']}/file")
    assert "content-encoding" not in r.headers and r.content == b"x" * 5000
    client.delete(f"/api/documents/{doc['id']}")


def test_version_changes_with_the_content(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "STATIC", tmp_path)
    (tmp_path / "p.html").write_text('<script src="/static/a.js"></script>')
    (tmp_path / "a.js").write_text("one")
    before = main.page("p.html").body
    assert main.page("p.html").body == before
    (tmp_path / "a.js").write_text("two")
    assert main.page("p.html").body != before


@pytest.mark.parametrize("old,new", [("/past", "/performance"), ("/future", "/projection"), ("/prices", "/charts"), ("/report", "/performance")])
def test_old_addresses_lead_to_the_renamed_pages(client, old, new):
    r = client.get(old, follow_redirects=False)
    assert r.status_code == 308 and r.headers["location"] == new


MENU = ["/", "/performance", "/expenses", "/projection", "/tax-return", "/transactions", "/accounts", "/settings"]


@pytest.mark.parametrize("path", [*MENU, "/charts"])
def test_every_page_has_the_same_menu_and_marks_itself(client, path):
    html = client.get(path).text
    wide, phone = html.index('<nav class="levels"'), html.index('<nav class="dock"')
    for menu in (html[wide:phone], html[phone:html.index("</nav>", phone)]):
        links = re.findall(r'<a [^>]*href="([^"]+)"( aria-current="page")?', menu)
        assert [link for link, _ in links] == MENU
        assert [link for link, now in links if now] == ([path] if path in MENU else [])
