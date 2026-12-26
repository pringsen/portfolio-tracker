"""The list of all transactions, and changing it by hand.

Imports and syncs bring the same bookings again and again, so what the user did has to outlast them:
- Transaction.imported keeps the value from before the first edit, of each field that was edited. Nothing overwrites those fields.
- DeletedTransaction remembers what was deleted, so that it doesn't come back, unless the user wants it back.
"""
import json
from datetime import date

from sqlalchemy import case, delete, extract, func, or_, select
from sqlalchemy.orm import Session, joinedload

from app import portfolio, price_choice, settlement
from app.models import Asset, Broker, CoinNote, CoinOrigin, DeletedTransaction, OrderSettlement, Thing, Transaction, TxType, Wallet

FIELDS = ("date", "type", "broker_id", "asset_id", "quantity", "amount_eur", "fee_eur", "tax_withheld_eur", "foreign_tax_eur", "realized_pnl_eur")
_KEPT = (*FIELDS, "external_id", "cost_eur", "order_ref", "tax_estimated", "origin_broker_id", "imported")  # of a deleted transaction
TRADES = (TxType.BUY.value, TxType.SELL.value)
MONEY_OUT, MONEY_IN = (TxType.BUY.value, TxType.WITHDRAWAL.value), (TxType.SELL.value, TxType.DEPOSIT.value)


class Invalid(ValueError):
    """The change makes no sense; the message is shown to the user."""


# ---- Reading ----
def _things(session: Session) -> set[int]:
    return set(session.scalars(select(Thing.asset_id)))


def _wallets(session: Session) -> set[int]:
    return set(session.scalars(select(Wallet.broker_id)))


def _rules(t: Transaction, things: set[int]) -> tuple[str, list[str], str]:
    """(why it can't be changed at all, fields that can't be changed, why those can't)"""
    if t.asset_id in things:
        return "This belongs to one of the things you own. Change it on the Today page.", [], ""
    if t.type == TxType.REBOOKING.value:
        return "Flatex booked units out and in again at another tax cost. These bookings only make sense together, so they can't be changed.", [], ""
    if t.external_id.startswith("chain:"):
        return "", ["date", "type", "broker_id", "asset_id", "quantity"], "The day, coin and quantity are what the blockchain says."
    if t.order_ref:
        return "", ["type", "broker_id", "realized_pnl_eur"], "The cash of this order is in the Flatex account file, so it stays a trade at this broker." + (" The gain is worked out from your purchases." if t.type == TxType.SELL.value else "")
    return "", [], ""


def _plain(value):
    return value.isoformat() if isinstance(value, date) else value


def _row(t: Transaction, things: set[int], names: dict[str, dict[int, str]]) -> dict:
    fixed, locked, why = _rules(t, things)
    before = json.loads(t.imported) if t.imported else {}
    return {"id": t.id, **{f: _plain(getattr(t, f)) for f in FIELDS}, "broker": names["broker"][t.broker_id],
            "asset": names["asset"].get(t.asset_id), "tax_estimated": t.tax_estimated, "source": _source(t),
            "before": before, "before_broker": names["broker"].get(before.get("broker_id")), "before_asset": names["asset"].get(before.get("asset_id")),
            "fixed": fixed, "locked": locked, "locked_why": why}


def _source(t: Transaction) -> str:
    return "wallet" if t.external_id.startswith("chain:") else t.broker.source


def _names(session: Session) -> dict[str, dict[int, str]]:
    return {"broker": {b.id: b.name for b in session.scalars(select(Broker))},
            "asset": {a.id: a.name or a.symbol for a in session.scalars(select(Asset))}}


def read(session: Session, t: Transaction) -> dict:
    return _row(t, _things(session), _names(session))


def listing(session: Session, q: str = "", type: str | None = None, broker_id: int | None = None, year: int | None = None,
            edited: bool = False, limit: int = 100, offset: int = 0) -> dict:
    where = []
    if q := q.strip():
        where.append(or_(
            Transaction.asset_id.in_(select(Asset.id).where(or_(Asset.symbol.icontains(q, autoescape=True), Asset.name.icontains(q, autoescape=True)))),
            Transaction.broker_id.in_(select(Broker.id).where(Broker.name.icontains(q, autoescape=True)))))
    if type:
        where.append(Transaction.type == type)
    if broker_id:
        where.append(Transaction.broker_id == broker_id)
    if year:
        where += [Transaction.date >= date(year, 1, 1), Transaction.date <= date(year, 12, 31)]
    if edited:
        where.append(Transaction.imported.is_not(None))
    total = session.scalar(select(func.count(Transaction.id)).where(*where))
    rows = session.scalars(select(Transaction).where(*where).order_by(Transaction.date.desc(), Transaction.id.desc())
                           .limit(limit).offset(offset).options(joinedload(Transaction.broker)))
    things, names = _things(session), _names(session)
    return {"total": total, "transactions": [_row(t, things, names) for t in rows]}


def options(session: Session) -> dict:
    """What the filters and the form offer."""
    things, wallets = _things(session), _wallets(session)
    return {
        "brokers": [{"id": b.id, "name": b.name, "wallet": b.id in wallets} for b in session.scalars(select(Broker).order_by(func.lower(Broker.name)))],
        "assets": sorted(({"id": a.id, "name": a.name or a.symbol, "symbol": a.symbol} for a in session.scalars(select(Asset)) if a.id not in things),
                         key=lambda a: a["name"].lower()),
        "years": [int(y) for y in session.scalars(select(extract("year", Transaction.date)).distinct().order_by(extract("year", Transaction.date).desc()))],
    }


# ---- Changing ----
def _check(session: Session, t: Transaction, new: dict, changed: set[str]) -> None:
    fixed, locked, why = _rules(t, _things(session))
    if fixed or changed & set(locked):
        raise Invalid(fixed or why)
    kind = new["type"]
    if "date" in changed and new["date"] > date.today():
        raise Invalid("The day can't be in the future.")
    if "type" in changed and kind == TxType.REBOOKING.value:
        raise Invalid("Only Flatex can rebook units.")
    if "broker_id" in changed:
        if session.scalar(select(Broker.id).where(Broker.id == new["broker_id"])) is None:
            raise Invalid("Unknown broker.")
        if new["broker_id"] in _wallets(session):
            raise Invalid("A wallet only holds what the blockchain says.")
        if session.scalar(select(Transaction.id).where(Transaction.broker_id == new["broker_id"], Transaction.external_id == t.external_id, Transaction.id != t.id)):
            raise Invalid("That broker already has this transaction.")
    if "asset_id" in changed and new["asset_id"] is not None:
        if session.scalar(select(Asset.id).where(Asset.id == new["asset_id"])) is None:
            raise Invalid("Unknown asset.")
        if new["asset_id"] in _things(session):
            raise Invalid("Buy and sell the things you own on the Today page.")
    if changed & {"type", "asset_id", "quantity"} and kind in TRADES:
        if new["asset_id"] is None:
            raise Invalid("Choose what was bought or sold.")
        if new["quantity"] <= 0:
            raise Invalid("Enter how many units were bought or sold.")
    if changed & {"type", "amount_eur"}:
        if kind in MONEY_OUT and new["amount_eur"] > 0:
            raise Invalid("Here money leaves the account, so the amount needs a minus.")
        if kind in MONEY_IN and new["amount_eur"] < 0:
            raise Invalid("Here money arrives in the account, so the amount can't have a minus.")


def _apply(session: Session, t: Transaction, new: dict) -> None:
    changed = {f for f in FIELDS if getattr(t, f) != new[f]}
    if not changed:
        return
    _check(session, t, new, changed)
    before = json.loads(t.imported) if t.imported else {}
    for f in changed:
        old, value = _plain(getattr(t, f)), _plain(new[f])
        if f in before and before[f] == value:
            del before[f]
        else:
            before.setdefault(f, old)
    _set(session, t, new, before)
    if changed & {"fee_eur", "tax_withheld_eur"}:
        t.tax_estimated = False


def _set(session: Session, t: Transaction, new: dict, before: dict) -> None:
    assets = {t.asset_id, new["asset_id"]}
    for f in FIELDS:
        setattr(t, f, new[f])
    t.imported = json.dumps(before) if before else None
    t.origin_broker_id = before.get("broker_id")
    _work_out(session, assets)


def _work_out(session: Session, asset_ids: set[int | None]) -> None:
    """What follows from the transactions: a price that is from the last trade, and fees, tax and gains of orders."""
    session.flush()
    for a in session.scalars(select(Asset).where(Asset.id.in_(asset_ids - {None}), Asset.price_source == "TRADE", Asset.price_feed != price_choice.MANUAL)):
        last = session.scalar(select(Transaction).where(
            Transaction.asset_id == a.id, Transaction.type.in_(TRADES), Transaction.quantity > 0, func.abs(Transaction.amount_eur) >= 1)
            .order_by(Transaction.date.desc(), Transaction.id.desc()).limit(1))
        if last:
            a.price_eur, a.price_date = abs(last.amount_eur) / last.quantity, last.date
    settlement.reconcile(session, commit=False)
    session.flush()
    session.expire_all()


def change(session: Session, t: Transaction, new: dict) -> None:
    """Raises Invalid. Doesn't commit."""
    _apply(session, t, new)


def undo(session: Session, t: Transaction) -> None:
    """Put back the values from before the first edit. Doesn't commit."""
    if not t.imported:
        return
    before = json.loads(t.imported)
    new = {f: before.get(f, getattr(t, f)) for f in FIELDS}
    if isinstance(new["date"], str):
        new["date"] = date.fromisoformat(new["date"])
    _set(session, t, new, {})


def remove(session: Session, t: Transaction) -> DeletedTransaction:
    """Delete a transaction, and the cash of its order if there is any. Raises Invalid. Doesn't commit."""
    if fixed := _rules(t, _things(session))[0]:
        raise Invalid(fixed)
    booking = settlement.booking_of(session, t)
    data = {"transaction": {f: _plain(getattr(t, f)) for f in _KEPT}}
    if booking:
        data["booking"] = {f: _plain(getattr(booking, f)) for f in ("order_ref", "symbol", "date", "amount_eur", "external_id")}
        session.delete(booking)
    gone = DeletedTransaction(broker_id=t.origin_broker_id or t.broker_id, external_id=t.external_id, date=t.date,
                              booking_external_id=booking.external_id if booking else None, data=json.dumps(data))
    session.add(gone)
    # SQLite gives a deleted row's id to a new one, so nothing may still point to it.
    for column in (CoinOrigin.transaction_id, CoinNote.transaction_id, CoinNote.to_id):
        session.execute(delete(column.class_).where(column == t.id))
    asset_id = t.asset_id
    session.delete(t)
    _work_out(session, {asset_id})
    return gone


def deleted(session: Session) -> list[dict]:
    names, out = _names(session), []
    for d in session.scalars(select(DeletedTransaction).order_by(DeletedTransaction.date.desc(), DeletedTransaction.id.desc())):
        t = json.loads(d.data)["transaction"]
        out.append({"deleted_id": d.id, **{f: t[f] for f in FIELDS}, "broker": names["broker"].get(t["broker_id"], ""), "asset": names["asset"].get(t["asset_id"])})
    return out


def bring_back(session: Session, d: DeletedTransaction) -> Transaction:
    """Undo a deletion. Raises Invalid. Doesn't commit."""
    data = json.loads(d.data)
    values = {**data["transaction"], "date": date.fromisoformat(data["transaction"]["date"])}
    if values["asset_id"] is not None and session.scalar(select(Asset.id).where(Asset.id == values["asset_id"])) is None:
        raise Invalid("Its asset is gone, so it can't be brought back.")
    if session.scalar(select(Broker.id).where(Broker.id == values["broker_id"])) is None:
        raise Invalid("Its broker is gone, so it can't be brought back.")
    t = Transaction(**values)
    session.add(t)
    if b := data.get("booking"):
        session.add(OrderSettlement(broker_id=d.broker_id, **{**b, "date": date.fromisoformat(b["date"])}))
    session.delete(d)
    _work_out(session, {t.asset_id})
    return t


# ---- What a change does ----
def _state(session: Session) -> dict:
    return {"cash": {c["broker"]: c["balance_eur"] for c in portfolio.cash(session)},
            "held": {(h["name"], h["symbol"], h["broker"]): (h["quantity"], h["cost_eur"]) for h in portfolio.holdings(session)},
            "net_worth": round(portfolio.net_worth(session), 2)}


def preview(session: Session, t: Transaction, new: dict | None) -> dict:
    """What would be different after a change, or after deleting it (None). Changes nothing. Raises Invalid."""
    old = _state(session)
    try:
        if new is None:
            remove(session, t)
        else:
            _apply(session, t, new)
        now = _state(session)
    finally:
        session.rollback()
    out = []
    for broker in sorted(old["cash"].keys() | now["cash"].keys()):
        a, b = old["cash"].get(broker, 0.0), now["cash"].get(broker, 0.0)
        if abs(a - b) >= 0.005:
            out.append({"what": "cash", "name": broker, "before": a, "after": b})
    for key in sorted(old["held"].keys() | now["held"].keys()):
        (q0, c0), (q1, c1) = old["held"].get(key, (0.0, 0.0)), now["held"].get(key, (0.0, 0.0))
        name = f"{key[0]} at {key[2]}"
        if abs(q0 - q1) > 1e-9:
            out.append({"what": "units", "name": name, "before": q0, "after": q1})
        if abs(c0 - c1) >= 0.005:
            out.append({"what": "cost", "name": name, "before": c0, "after": c1})
    if abs(old["net_worth"] - now["net_worth"]) >= 0.005:
        out.append({"what": "net_worth", "name": "", "before": old["net_worth"], "after": now["net_worth"]})
    return {"changes": out}


# ---- For imports, and for brokers that go away ----
def find(session: Session, broker_id: int, external_id: str) -> Transaction | None:
    """The transaction that an import brought before, also if it was moved to another broker since."""
    return session.scalar(select(Transaction).where(Transaction.external_id == external_id, or_(Transaction.broker_id == broker_id, Transaction.origin_broker_id == broker_id))
                          .order_by(case((Transaction.origin_broker_id == broker_id, 0), else_=1)).limit(1))


def deleted_ids(session: Session) -> set[tuple[int, str]]:
    """(broker, external id) of everything that must not be imported again."""
    out = set()
    for d in session.scalars(select(DeletedTransaction)):
        out |= {(d.broker_id, d.external_id), (d.broker_id, d.booking_external_id)}
    return out


def moved_away(session: Session, broker: Broker) -> int:
    return session.scalar(select(func.count(Transaction.id)).where(Transaction.origin_broker_id == broker.id))


def forget_deleted(session: Session, broker: Broker) -> None:
    session.execute(delete(DeletedTransaction).where(DeletedTransaction.broker_id == broker.id))
