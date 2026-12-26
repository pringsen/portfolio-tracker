"""The list of transactions, and that edits and deletions outlast imports and syncs."""
import uuid

import pytest
from conftest import sign_in
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from test_bitpanda_api import make_transport
from test_flatex import BUY, FUND, KONTO, SELL, depot

from app import bitpanda_api, portfolio, settlement, transactions
from app.db import Base, user_session
from app.importers import parse_file
from app.importers.base import ParsedTx
from app.ingest import store
from app.models import Asset, Broker, CoinNote, DeletedTransaction, OrderSettlement, Transaction, User


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 't.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    with factory() as s:
        s.add(User(name="Me"))
        s.commit()
        uid = s.scalar(select(User.id))
    with user_session(uid, factory) as s:
        yield s


def imp(db, text):
    result = store(db, parse_file(text)[1])
    settlement.reconcile(db)
    return result


def values(t, **new):
    return {f: getattr(t, f) for f in transactions.FIELDS} | new


def edit(db, t, **new):
    transactions.change(db, t, values(t, **new))
    db.commit()


def only(db, **where):
    return db.scalars(select(Transaction).filter_by(**where)).one()


def cash(db, broker):
    return next(c["balance_eur"] for c in portfolio.cash(db) if c["broker"] == broker)


@pytest.fixture
def flatex(db):
    imp(db, depot(BUY, SELL))
    imp(db, KONTO)
    return db


def test_an_edit_outlasts_an_import_and_can_be_undone(flatex):
    buy = only(flatex, type="BUY")
    assert buy.fee_eur == 12
    edit(flatex, buy, fee_eur=10.0, quantity=900.0)
    added, _ = imp(flatex, depot(BUY, SELL))
    imp(flatex, KONTO)
    assert added == 0 and (buy.fee_eur, buy.quantity) == (10, 900)
    transactions.undo(flatex, buy)
    flatex.commit()
    assert (buy.fee_eur, buy.quantity, buy.imported) == (12, 1000, None)


def test_changing_a_field_back_by_hand_is_no_edit(flatex):
    buy = only(flatex, type="BUY")
    edit(flatex, buy, quantity=900.0)
    edit(flatex, buy, quantity=800.0)
    assert buy.imported == '{"quantity": 1000.0}'
    edit(flatex, buy, quantity=1000.0)
    assert buy.imported is None


def test_correcting_a_purchase_corrects_the_gain_of_the_sale(flatex):
    sell = only(flatex, type="SELL")
    before = sell.realized_pnl_eur
    edit(flatex, only(flatex, type="BUY"), amount_eur=-9000.0)
    assert sell.realized_pnl_eur == pytest.approx(before + 500)


def test_fee_and_tax_by_hand_are_no_estimate(flatex):
    sell = only(flatex, type="SELL")
    assert sell.tax_estimated
    edit(flatex, sell, fee_eur=5.9, tax_withheld_eur=281.1)
    imp(flatex, KONTO)
    assert (sell.fee_eur, sell.tax_withheld_eur, sell.tax_estimated) == (5.9, 281.1, False)


def test_a_deleted_trade_takes_its_cash_along_and_stays_away(flatex):
    before, n = cash(flatex, "Flatex"), flatex.scalar(select(func.count(OrderSettlement.id)))
    gone = transactions.remove(flatex, only(flatex, type="SELL"))
    flatex.commit()
    assert cash(flatex, "Flatex") == pytest.approx(before - 6213)
    assert imp(flatex, depot(BUY, SELL))[0] == 0 and imp(flatex, KONTO)[0] == 0
    assert flatex.scalar(select(Transaction).where(Transaction.type == "SELL")) is None
    assert not settlement.warnings(flatex)
    transactions.bring_back(flatex, gone)
    flatex.commit()
    assert cash(flatex, "Flatex") == before and flatex.scalar(select(func.count(OrderSettlement.id))) == n
    assert only(flatex, type="SELL").tax_estimated and flatex.scalar(select(DeletedTransaction)) is None


def test_a_deleted_edited_transaction_comes_back_edited(flatex):
    edit(flatex, buy := only(flatex, type="BUY"), quantity=900.0)
    t = transactions.bring_back(flatex, transactions.remove(flatex, buy))
    flatex.commit()
    assert t.quantity == 900
    transactions.undo(flatex, t)
    assert t.quantity == 1000


def test_a_preview_changes_nothing(flatex):
    buy = only(flatex, type="BUY")
    changes = {c["what"]: c for c in transactions.preview(flatex, buy, values(buy, quantity=900.0))["changes"]}
    assert (changes["units"]["before"], changes["units"]["after"]) == (500, 400)
    assert {c["what"] for c in transactions.preview(flatex, buy, None)["changes"]} >= {"cash", "units"}
    assert buy.quantity == 1000 and buy.imported is None and flatex.scalar(select(DeletedTransaction)) is None


def test_the_price_of_a_wrong_trade_is_corrected_and_not_brought_back(db):
    row = [ParsedTx("Manual", parse_day("2025-01-10"), "BUY", "m-1", symbol="X", name="X", quantity=1, amount_eur=-1000)]
    store(db, row)
    asset = db.scalar(select(Asset))
    assert asset.price_eur == 1000
    edit(db, only(db, type="BUY"), quantity=10.0)
    assert asset.price_eur == 100
    store(db, row)
    assert asset.price_eur == 100


def parse_day(text):
    from datetime import date
    return date.fromisoformat(text)


def test_moved_to_another_broker(db):
    row = [ParsedTx("One", parse_day("2025-01-10"), "BUY", "x-1", symbol="X", quantity=1, amount_eur=-10)]
    store(db, row)
    db.add(Broker(name="Two"))
    db.commit()
    t, one, two = only(db), db.scalar(select(Broker).where(Broker.name == "One")), db.scalar(select(Broker).where(Broker.name == "Two"))
    edit(db, t, broker_id=two.id)
    assert store(db, row) == (0, 1) and transactions.moved_away(db, one) == 1
    gone = transactions.remove(db, t)
    db.commit()
    assert store(db, row) == (0, 1)
    assert transactions.bring_back(db, gone).broker_id == two.id
    transactions.undo(db, only(db))
    assert only(db).broker_id == one.id and transactions.moved_away(db, one) == 0


def test_bitpanda_keeps_an_edited_quantity_and_a_deletion(db):
    client = bitpanda_api.Client("test-key", transport=make_transport([]))
    bitpanda_api.sync(db, client, full=True)
    btc = only(db, external_id="op-buy:BTC")
    edit(db, btc, quantity=0.02)
    transactions.remove(db, only(db, type="DEPOSIT"))
    db.commit()
    bitpanda_api.sync(db, client, full=True)
    assert btc.quantity == 0.02 and db.scalar(select(Transaction).where(Transaction.type == "DEPOSIT")) is None


def test_deleting_takes_notes_along(db):
    store(db, [ParsedTx("One", parse_day("2025-01-10"), "SELL", "x-1", symbol="BTC", asset_class="CRYPTO", quantity=1)])
    t = only(db)
    db.add(CoinNote(transaction_id=t.id, kind="LOST"))
    db.commit()
    transactions.remove(db, t)
    db.commit()
    assert db.scalar(select(CoinNote)) is None


@pytest.mark.parametrize("new, message", [
    ({"amount_eur": 5.0}, "needs a minus"), ({"quantity": 0.0}, "how many units"), ({"asset_id": None}, "Choose what"), ({"asset_id": 999}, "Unknown asset"),
    ({"date": parse_day("2999-01-01")}, "future"), ({"type": "DIVIDEND"}, "account file"), ({"broker_id": 999}, "account file")])
def test_what_makes_no_sense_is_refused(flatex, new, message):
    buy = only(flatex, type="BUY")
    with pytest.raises(transactions.Invalid, match=message):
        transactions.change(flatex, buy, values(buy, **new))


def test_blockchain_facts_are_locked(db):
    store(db, [ParsedTx("Wallet", parse_day("2025-01-10"), "BUY", "chain:abc", symbol="BTC", asset_class="CRYPTO", quantity=1)], source="api")
    t = only(db)
    with pytest.raises(transactions.Invalid, match="blockchain"):
        transactions.change(db, t, values(t, quantity=2.0))
    edit(db, t, amount_eur=-100.0)
    assert t.amount_eur == -100


# ---- API ----
def csv(*rows):
    return "\n".join(["Date,Asset,Platform,Type,Quantity,Fee,Fee Currency,Price,Price Currency,FX Rate,Value EUR,Comment,PositionChange", *rows])


@pytest.fixture
def mine(client, google):
    who = f"{uuid.uuid4().hex}"
    sign_in(client, google, "alice@example.com", who)
    for t in client.get("/api/transactions?limit=500").json()["transactions"]:
        client.delete(f"/api/transactions/{t['id']}")
    tag = who[:10].upper()
    rows = csv(*(f'0{n}.03.2024,{tag},Bank{tag},buy,"{n}",0,,"10",EUR,"1","{n}0,00 €",{tag}-{n},"{n}"' for n in range(1, 6)))
    assert client.post("/api/import", files={"file": ("g.csv", rows.encode())}).json()["added"] == 5
    return client, tag


def test_list_filters_and_pages(mine):
    client, tag = mine
    r = client.get(f"/api/transactions?q={tag.lower()}&limit=2&offset=1").json()
    assert r["total"] == 5 and [t["date"] for t in r["transactions"]] == ["2024-03-04", "2024-03-03"]
    assert client.get(f"/api/transactions?q={tag}&type=SELL").json()["total"] == 0
    assert client.get(f"/api/transactions?q={tag}&year=2023").json()["total"] == 0
    assert client.get("/api/transactions?q=%25").json()["total"] == 0
    o = client.get("/api/transactions/options").json()
    assert 2024 in o["years"] and tag in [a["symbol"] for a in o["assets"]]


def test_change_delete_and_restore_over_the_api(mine):
    client, tag = mine
    t = client.get(f"/api/transactions?q={tag}").json()["transactions"][0]
    body = {f: t[f] for f in transactions.FIELDS} | {"quantity": 7}
    assert client.post(f"/api/transactions/{t['id']}/preview", json=body).json()["changes"]
    assert client.get(f"/api/transactions?q={tag}&edited=true").json()["total"] == 0
    assert client.put(f"/api/transactions/{t['id']}", json=body).json()["before"] == {"quantity": 5}
    assert client.get(f"/api/transactions?q={tag}&edited=true").json()["total"] == 1
    assert client.put(f"/api/transactions/{t['id']}", json=body | {"amount_eur": 3}).status_code == 422
    assert client.post(f"/api/transactions/{t['id']}/undo").json()["quantity"] == 5
    gone = client.delete(f"/api/transactions/{t['id']}").json()["deleted_id"]
    assert gone in [d["deleted_id"] for d in client.get("/api/transactions/deleted").json()]
    assert client.post(f"/api/transactions/deleted/{gone}/restore").json()["quantity"] == 5
    assert client.get(f"/api/transactions?q={tag}").json()["total"] == 5


def test_nobody_else_can_touch_them(mine, google):
    client, tag = mine
    t = client.get(f"/api/transactions?q={tag}").json()["transactions"][0]
    gone = client.delete(f"/api/transactions/{t['id']}").json()["deleted_id"]
    other = client.get(f"/api/transactions?q={tag}").json()["transactions"][0]["id"]
    sign_in(client, google, "bob@example.com")
    assert client.get(f"/api/transactions?q={tag}").json()["total"] == 0
    assert client.get("/api/transactions/deleted").json() == []
    assert client.delete(f"/api/transactions/{other}").status_code == 404
    assert client.post(f"/api/transactions/{other}/undo").status_code == 404
    assert client.post(f"/api/transactions/deleted/{gone}/restore").status_code == 404


def test_things_are_changed_elsewhere(client):
    client.post("/api/things", json={"kind": "WEAR", "name": "Listed car", "start_eur": 1000, "start_on": "2024-01-01", "method": "REST", "rate": 0.1})
    t = client.get("/api/transactions?q=Listed car").json()["transactions"][0]
    assert t["fixed"] and client.delete(f"/api/transactions/{t['id']}").status_code == 422
