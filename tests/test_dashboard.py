"""The answer the pages start with: the same figures as the single ones, never old, and one per user."""
import json
import sqlite3
from datetime import date, timedelta

import pytest
from conftest import sign_in
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app import dashboard, db, main, portfolio
from app.db import Base, SessionLocal, user_session
from app.main import app
from app.models import Asset, Broker, Transaction, User


@pytest.fixture(autouse=True)
def nothing_in_the_background(monkeypatch):
    """The app's own jobs write a snapshot and prepare answers at any time, while these tests count both."""
    async def idle():
        pass
    monkeypatch.setattr(main, "snapshot_loop", idle)
    monkeypatch.setattr(dashboard, "keep_ready", idle)


@pytest.fixture
def me(google):
    with TestClient(app) as c:
        sign_in(c, google, "alice@example.com")
        s = user_session(uid(c))
        broker, asset = Broker(name="Dash", source="manual"), Asset(symbol="DASH", name="Dash", price_eur=100, price_date=date.today())
        s.add_all([broker, asset])
        s.flush()
        s.add(Transaction(broker_id=broker.id, asset_id=asset.id, date=date.today() - timedelta(days=400), type="BUY", quantity=10, amount_eur=-900, external_id="dash-1"))
        s.commit()
        yield c
        for model in (Transaction, Asset, Broker):
            for row in s.scalars(select(model)):
                s.delete(row)
            s.commit()
        s.close()


def uid(client) -> int:
    with SessionLocal() as s:
        return s.scalar(select(User.id).where(User.email == client.get("/api/me").json()["email"]))


def net_worth(client):
    return client.get("/api/dashboard").json()["summary"]["net_worth_eur"]


def test_same_figures_as_the_single_answers(me):
    all_ = me.get("/api/dashboard").json()
    spending = round(all_["summary"]["monthly_cost_eur"]) or 3000
    for part, path in {"settings": "settings", "summary": "summary", "tax": "tax", "past": "past", "performance": "performance", "things": "things",
                       "plan": f"freedom?monthly_spend={spending}"}.items():
        assert all_[part] == me.get("/api/" + path).json(), part


def test_no_api_key_gets_out(me):
    me.put("/api/bitpanda/key", json={"api_key": "very-secret"})
    try:
        assert "very-secret" not in me.get("/api/dashboard").text
    finally:
        me.put("/api/bitpanda/key", json={"api_key": ""})


def test_unchanged_data_is_worked_out_once(me, monkeypatch):
    net_worth(me)
    monkeypatch.setattr(dashboard, "build", lambda s: pytest.fail("worked out again"))
    assert net_worth(me) == 1000


@pytest.mark.parametrize("change", [
    lambda c: c.put("/api/assets/DASH/price", json={"price_eur": 200}),
    lambda c: _feed_price(200),
])
def test_a_new_price_shows_at_once(me, change):
    assert net_worth(me) == 1000
    change(me)
    assert net_worth(me) == 2000


def _feed_price(price):
    """As a feed does it: in a session of nobody."""
    with SessionLocal() as s:
        s.scalar(select(Asset).where(Asset.symbol == "DASH")).price_eur = price
        s.commit()


def test_changes_of_settings_and_transactions_show_at_once(me):
    before = me.get("/api/dashboard").json()
    me.put("/api/settings", json={"kest_rate": 0.3})
    assert me.get("/api/dashboard").json()["tax"]["rate"] == 0.3
    me.put("/api/settings", json={"kest_rate": before["settings"]["kest_rate"]})
    t = me.get("/api/transactions").json()["transactions"][0]
    assert me.delete(f"/api/transactions/{t['id']}").status_code == 200
    assert net_worth(me) == 0
    deleted = me.get("/api/transactions/deleted").json()[0]
    me.post(f"/api/transactions/deleted/{deleted['deleted_id']}/restore")
    assert net_worth(me) == 1000


def test_a_change_while_it_is_worked_out_is_not_missed(me, monkeypatch):
    build = dashboard.build

    def slow(session):
        out = build(session)
        _feed_price(300)
        return out
    _feed_price(150)
    monkeypatch.setattr(dashboard, "build", slow)
    assert net_worth(me) == 1500
    monkeypatch.setattr(dashboard, "build", build)
    assert net_worth(me) == 3000


def test_a_new_day_starts_over(me, monkeypatch):
    net_worth(me)
    built = []
    monkeypatch.setattr(dashboard, "build", lambda s: built.append(1) or {})

    class Tomorrow(date):
        @classmethod
        def today(cls):
            return date.today() + timedelta(days=1)
    monkeypatch.setattr(dashboard, "date", Tomorrow)
    me.get("/api/dashboard")
    assert built


def test_everyone_gets_their_own(me, google):
    assert net_worth(me) == 1000
    with TestClient(app) as other:
        sign_in(other, google, "bob@example.com")
        assert "DASH" not in other.get("/api/dashboard").text
    assert net_worth(me) == 1000


def test_needs_sign_in(me):
    with TestClient(app) as nobody:
        assert nobody.get("/api/dashboard").status_code == 401


def test_the_background_prepares_only_for_recent_visitors(me, monkeypatch):
    user = uid(me)
    monkeypatch.setattr(dashboard, "_seen", {})
    monkeypatch.setattr(dashboard, "_ready", {})
    dashboard.refresh()
    assert not dashboard._ready
    net_worth(me)
    _feed_price(250)
    dashboard.refresh()
    assert json.loads(dashboard._ready[user].body)["summary"]["net_worth_eur"] == 2500
    dashboard._seen[user] -= dashboard.LATELY_S + 1
    dashboard.refresh()
    assert not dashboard._ready and not dashboard._seen


# ---- app.db: results worked out once per session, and the version of the data ----
def test_a_session_sees_its_own_changes(me):
    with user_session(uid(me)) as s:
        a = s.scalar(select(Asset))
        assert portfolio.net_worth(s) == 1000
        a.price_eur = 110  # neither flushed nor committed
        assert portfolio.net_worth(s) == 1100
        s.rollback()
        assert portfolio.net_worth(s) == 1000


def test_only_writing_changes_the_version(me):
    user = uid(me)
    v = db.data_version()
    with user_session(user) as s:
        portfolio.summary(s)
        s.commit()
        assert db.data_version() == v
        s.scalar(select(Asset)).price_eur = 1
        s.flush()
        s.rollback()
    assert db.data_version() == v
    _feed_price(120)
    assert db.data_version() > v


def test_prices_can_be_saved_while_a_page_is_read(tmp_path):
    file = tmp_path / "t.db"
    engine = create_engine(f"sqlite:///{file}")
    Base.metadata.create_all(engine)
    db.use_write_ahead_log(engine)
    with sessionmaker(bind=engine)() as s:
        s.add_all([User(name="A"), User(name="B")])
        s.commit()
    reader, writer = sqlite3.connect(file), sqlite3.connect(file, timeout=0)
    reading = reader.execute("SELECT * FROM users")
    reading.fetchone()
    writer.execute("UPDATE users SET name = 'C'")
    writer.commit()  # "database is locked" without the write-ahead log
