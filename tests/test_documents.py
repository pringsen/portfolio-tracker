"""Original files are kept unchanged. All data is made up."""
import hashlib

import pytest
from conftest import sign_in
from fastapi.testclient import TestClient

from app import documents
from app.main import app


@pytest.fixture
def mine(client):
    """The suite shares one database, so start without documents."""
    for d in client.get("/api/documents").json()["documents"]:
        client.delete(f"/api/documents/{d['id']}")
    return client


def add(client, content=b"%PDF-1.7 report", name="report.pdf", **data):
    return client.post("/api/documents", files={"file": (name, content)}, data={"kind": "REPORT", **data})


def stored(client, **params):
    return client.get("/api/documents", params=params).json()["documents"]


def test_an_import_keeps_its_file_byte_for_byte(mine, monkeypatch):
    from datetime import date

    from app import main
    from app.importers.base import ParsedTx

    rows = [ParsedTx("Doc Bank", date(y, 5, 1), "DEPOSIT", f"doc-{y}", amount_eur=10) for y in (2024, 2026)]
    monkeypatch.setattr(main, "parse_file", lambda text, default_broker: ("generic", rows))
    raw = "Datum;Betrag\r\n01.05.2024;Übertrag\r\n".encode("windows-1252")
    for _ in range(2):  # the second time it is the same file
        assert mine.post("/api/import", files={"file": ("konto.csv", raw)}).status_code == 200
    [doc] = stored(mine)
    assert (doc["kind"], doc["broker"], doc["first_year"], doc["last_year"]) == ("IMPORT", "Doc Bank", 2024, 2026)
    assert doc["sha256"] == hashlib.sha256(raw).hexdigest() and doc["size"] == len(raw)
    assert mine.get(f"/api/documents/{doc['id']}/file").content == raw
    assert len(stored(mine, year=2025)) == 1 and stored(mine, year=2023) == []


def test_a_file_that_can_not_be_read_is_not_kept(mine):
    assert mine.post("/api/import", files={"file": ("x.csv", b"a,b\n1,2\n")}).status_code == 422
    assert stored(mine) == []


def test_add_download_and_delete(mine):
    broker = mine.post("/api/brokers", json={"name": "Evidence Bank"}).json()["id"]
    r = add(mine, name="C:\\tax\\Übersicht 25.pdf", broker_id=broker, year=2025)
    assert r.status_code == 201 and r.json()["name"] == "Übersicht 25.pdf" and r.json()["broker"] == "Evidence Bank"
    f = mine.get(f"/api/documents/{r.json()['id']}/file")
    assert f.content == b"%PDF-1.7 report" and f.headers["content-type"] == "application/pdf"
    assert f.headers["content-disposition"] == "attachment; filename*=UTF-8''%C3%9Cbersicht%2025.pdf"
    assert add(mine, name="again.pdf").status_code == 409
    assert mine.delete(f"/api/brokers/{broker}").status_code == 200
    [doc] = stored(mine, year=2025)  # outlives its broker
    assert doc["broker"] is None
    assert mine.delete(f"/api/documents/{doc['id']}").status_code == 200 and stored(mine) == []


def test_documents_without_a_year_show_in_every_year(mine):
    add(mine, kind="STATEMENT")
    assert len(stored(mine, year=2022)) == len(stored(mine, year=2026)) == 1


@pytest.mark.parametrize("change", [{"name": "page.html"}, {"name": "noending"}, {"content": b""}, {"kind": "IMPORT"}, {"year": 1}])
def test_refused(mine, change):
    assert add(mine, **change).status_code == 422 and stored(mine) == []


def test_too_large(mine, monkeypatch):
    monkeypatch.setattr(documents, "MAX_BYTES", 10)
    assert add(mine, b"x" * 10).status_code == 201 and add(mine, b"y" * 11).status_code == 422


def test_nobody_else_sees_them(mine, google):
    doc = add(mine).json()["id"]
    with TestClient(app) as other:
        sign_in(other, google, "bob@example.com")
        assert doc not in [d["id"] for d in stored(other)]
        assert other.get(f"/api/documents/{doc}/file").status_code == other.delete(f"/api/documents/{doc}").status_code == 404
        assert add(other).status_code == 201  # the same file, in another account
        assert add(other, b"other", broker_id=999_999).status_code == 404
