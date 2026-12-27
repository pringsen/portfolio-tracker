import os
import tempfile

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, select, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app import auth, portfolio  # noqa: E402
from conftest import sign_in  # noqa: E402
from app.db import Base, migrate_expense_values, migrate_to_users, user_session  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Broker, Setting, Snapshot, Transaction, User  # noqa: E402

CSV = """Date,Asset,Platform,Type,Quantity,Fee,Fee Currency,Price,Price Currency,FX Rate,Value EUR,Comment,PositionChange
"19.10.2026 07:56:40",BTC,Bitpanda,buy,"0,01",0,BTC,"50000",EUR,"1,000000","500,00 €",{who}-1,"0,01"
"""


def test_nobody_gets_in_until_sign_in_is_set_up(monkeypatch):
    for k in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "ALLOWED_EMAILS", "OWNER_EMAIL"):
        monkeypatch.delenv(k, raising=False)
    with TestClient(app) as c:
        r = c.get("/api/summary")
        assert r.status_code == 503 and "GOOGLE_CLIENT_ID" in r.json()["detail"]
        assert c.get("/", follow_redirects=False).headers["location"] == "/login"
        assert c.get("/auth/status").json() == {
            "ready": False, "missing": ["GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "ALLOWED_EMAILS"]}
        assert c.get("/auth/login", follow_redirects=False).headers["location"] == "/login"
        monkeypatch.setenv("GOOGLE_CLIENT_ID", "id")
        monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "secret")
        assert c.get("/auth/status").json()["missing"] == ["ALLOWED_EMAILS"]  # nobody would be allowed in


def test_requires_sign_in(google):
    with TestClient(app) as c:
        assert c.get("/api/summary").status_code == 401
        r = c.get("/", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login"
        assert c.get("/login").status_code == 200
        assert c.get("/api/health").status_code == 200
        r = c.get("/auth/login", follow_redirects=False)
        assert "redirect_uri=https://pt.example.com/auth/callback" in r.headers["location"]


def test_users_see_only_their_own_data(google):
    with TestClient(app) as alice, TestClient(app) as bob:
        assert sign_in(alice, google, "alice@example.com").headers["location"] == "/"
        sign_in(bob, google, "bob@example.com")
        assert alice.get("/api/me").json()["email"] == "alice@example.com"

        assert alice.post("/api/import", files={"file": ("a.csv", CSV.format(who="alice").encode())}).json()["added"] == 1
        exp = alice.post("/api/expenses", json={"position": "Rent", "category": "Rent", "cost_eur": 1000}).json()["id"]
        alice.put("/api/settings", json={"birth_year": "1990"})

        assert len(alice.get("/api/holdings").json()) == 1
        assert bob.get("/api/holdings").json() == []
        assert bob.get("/api/expenses").json() == []
        assert bob.get("/api/summary").json()["net_worth_eur"] == 0
        assert bob.get("/api/settings").json()["birth_year"] == "1984"
        assert bob.delete(f"/api/expenses/{exp}").json() == {"deleted": False}
        assert bob.put("/api/assets/BTC/price", json={"price_eur": 1}).status_code == 404

        # the same CSV (same broker name, same transaction id) is a separate record for bob, not a duplicate
        assert bob.post("/api/import", files={"file": ("a.csv", CSV.format(who="alice").encode())}).json()["added"] == 1
        bob.put("/api/assets/BTC/price", json={"price_eur": 1})
        assert alice.get("/api/holdings").json()[0]["price_eur"] == 50000
        assert len(alice.get("/api/expenses").json()) == 1

        assert alice.post("/auth/logout").status_code == 200
        assert alice.get("/api/summary").status_code == 401


def test_refuses_accounts_not_on_the_list(google):
    with TestClient(app) as c:
        r = sign_in(c, google, "mallory@example.com")
        assert r.headers["location"].startswith("/login?error=")
        assert c.get("/api/summary").status_code == 401
        google.next_user = {"sub": "x", "email": "alice@example.com", "email_verified": False}
        assert c.get("/auth/callback", follow_redirects=False).headers["location"].startswith("/login?error=")


def test_removing_an_email_ends_its_session(google, monkeypatch):
    with TestClient(app) as c:
        sign_in(c, google, "bob@example.com")
        assert c.get("/api/summary").status_code == 200
        monkeypatch.setenv("ALLOWED_EMAILS", "alice@example.com")
        assert c.get("/api/summary").status_code == 401


def test_owner_takes_over_existing_data(google):
    with TestClient(app):  # startup
        pass
    with user_session(owner_id()) as s:
        s.add(Broker(name="Flatex"))
        s.commit()
    with TestClient(app) as c:
        sign_in(c, google, "owner@example.com")
        me = c.get("/api/me").json()
        assert me["is_owner"] and me["email"] == "owner@example.com"
        assert "Flatex" in [b["name"] for b in c.get("/api/summary").json()["brokers"]]


def owner_id() -> int:
    """An owner row without a Google account, as the migration of a single-user database leaves it."""
    from app.db import SessionLocal

    with SessionLocal() as s:
        owner = User(name="Owner", is_owner=True)
        s.add(owner)
        s.commit()
        return owner.id


def test_first_owner_sign_in_on_a_fresh_install_is_owner(google, monkeypatch):
    monkeypatch.setenv("OWNER_EMAIL", "fresh-owner@example.com")
    with TestClient(app) as c:
        sign_in(c, google, "fresh-owner@example.com")
        assert c.get("/api/me").json()["is_owner"] is True
        sign_in(c, google, "alice@example.com")
        assert c.get("/api/me").json()["is_owner"] is False


LEGACY_SCHEMA = """
CREATE TABLE brokers (id INTEGER NOT NULL, name VARCHAR(64) NOT NULL, source VARCHAR(32) NOT NULL,
  withholds_kest BOOLEAN NOT NULL, last_import DATE, PRIMARY KEY (id), UNIQUE (name));
CREATE TABLE assets (id INTEGER NOT NULL, symbol VARCHAR(32) NOT NULL, name VARCHAR(128) NOT NULL,
  asset_class VARCHAR(16) NOT NULL, price_source VARCHAR(16) NOT NULL, price_ticker VARCHAR(32) NOT NULL,
  price_eur FLOAT NOT NULL, price_date DATE, expected_return FLOAT NOT NULL, PRIMARY KEY (id), UNIQUE (symbol));
CREATE TABLE snapshots (date DATE NOT NULL, value_eur FLOAT NOT NULL, net_invested_eur FLOAT NOT NULL, PRIMARY KEY (date));
CREATE TABLE expenses (id INTEGER NOT NULL, position VARCHAR(64) NOT NULL, category VARCHAR(32) NOT NULL,
  cost_eur FLOAT NOT NULL, frequency VARCHAR(1) NOT NULL, share FLOAT NOT NULL, stage VARCHAR(16) NOT NULL, PRIMARY KEY (id));
CREATE TABLE settings ("key" VARCHAR(64) NOT NULL, value VARCHAR(256) NOT NULL, PRIMARY KEY ("key"));
CREATE TABLE transactions (id INTEGER NOT NULL, broker_id INTEGER NOT NULL, asset_id INTEGER, date DATE NOT NULL,
  type VARCHAR(16) NOT NULL, quantity FLOAT NOT NULL, amount_eur FLOAT NOT NULL, fee_eur FLOAT NOT NULL,
  tax_withheld_eur FLOAT NOT NULL, foreign_tax_eur FLOAT NOT NULL, realized_pnl_eur FLOAT, external_id VARCHAR(128) NOT NULL,
  PRIMARY KEY (id), CONSTRAINT uq_tx_external UNIQUE (broker_id, external_id),
  FOREIGN KEY(broker_id) REFERENCES brokers (id), FOREIGN KEY(asset_id) REFERENCES assets (id));
INSERT INTO brokers VALUES (1, 'Flatex', 'csv', 1, NULL);
INSERT INTO assets VALUES (1, 'IE00B3ZW0K18', 'S&P 500', 'STOCKS', 'MANUAL', '', 100.0, NULL, 0.0);
INSERT INTO transactions VALUES (1, 1, 1, '2024-02-08', 'BUY', 28, -2800, 0, 0, 0, NULL, 'x1');
INSERT INTO snapshots VALUES ('2024-02-08', 2800, 0);
INSERT INTO expenses VALUES (1, 'Rent', 'Rent', 1000, 'M', 1, 'Need');
INSERT INTO settings VALUES ('birth_year', '1990');
"""


def test_migrates_single_user_database(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        for stmt in LEGACY_SCHEMA.split(";"):
            if stmt.strip():
                conn.execute(text(stmt))
    migrate_to_users(engine)
    Base.metadata.create_all(engine)
    migrate_to_users(engine)  # second run is a no-op
    migrate_expense_values(engine)

    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as s:
        owner = s.scalars(select(User)).one()
        assert owner.is_owner and owner.google_sub is None
    with user_session(owner.id, factory) as s:
        tx = s.scalars(select(Transaction)).one()
        assert tx.broker.name == "Flatex" and tx.asset.symbol == "IE00B3ZW0K18" and tx.user_id == owner.id
        assert s.get(Snapshot, (owner.id, tx.date)).value_eur == 2800
        assert s.get(Setting, (owner.id, "birth_year")).value == "1990"
        assert portfolio.monthly_cost(s) == 1000  # the expense and its amount, now in its history
        s.add(Broker(name="Flatex"))  # names are unique per user now, so another user's 'Flatex' must not clash
    with factory() as s:
        other = User(name="b")
        s.add(other)
        s.commit()
    with user_session(other.id, factory) as s:
        assert s.scalars(select(Transaction)).all() == []
        s.add(Broker(name="Flatex"))
        s.commit()
