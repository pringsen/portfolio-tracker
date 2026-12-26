"""Store ParsedTx records (from a CSV importer or a broker API) in the database, de-duplicated by external id."""
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import transactions
from app.importers.base import ParsedTx
from app.models import Asset, Broker, OrderSettlement, Transaction


def store(session: Session, parsed: list[ParsedTx], source: str = "csv") -> tuple[int, int]:
    """Insert new transactions and return (added, duplicates). Commits."""
    brokers = {b.name: b for b in session.scalars(select(Broker))}
    assets = {a.symbol: a for a in session.scalars(select(Asset))}
    deleted = transactions.deleted_ids(session)
    added = dupes = 0
    for p in parsed:
        b = brokers.get(p.broker)
        if b is None:
            b = brokers[p.broker] = Broker(name=p.broker, source="manual" if p.broker == "Manual" else source)
            session.add(b)
            session.flush()
        elif source == "api" and b.source != "api":
            b.source = "api"
        if (b.id, p.external_id) in deleted:
            dupes += 1
            continue
        if p.type == "SETTLEMENT":
            if session.scalar(select(OrderSettlement.id).where(OrderSettlement.broker_id == b.id, OrderSettlement.external_id == p.external_id)):
                dupes += 1
            else:
                session.add(OrderSettlement(broker_id=b.id, order_ref=p.order_ref, symbol=p.symbol or "", date=p.date,
                                            amount_eur=p.amount_eur, external_id=p.external_id))
                b.last_import = date.today()
                added += 1
            continue
        known = transactions.find(session, b.id, p.external_id)
        a = None
        if p.symbol:
            a = assets.get(p.symbol)
            if a is None:
                a = assets[p.symbol] = Asset(symbol=p.symbol, name=p.name, asset_class=p.asset_class or "STOCKS")
                session.add(a)
                session.flush()
            elif p.name and not a.name:
                a.name = p.name
            # The price of the last trade, unless there is a newer one or one of that day with a time (see app.prices).
            # Amounts are in whole cents, so a trade of a few cents says little about the price.
            newer = a.price_date is None or p.date > a.price_date or (p.date == a.price_date and a.price_at is None)
            corrected = known is not None and known.imported
            if p.quantity and newer and not corrected and a.price_feed != "MANUAL" and (abs(p.amount_eur) >= 1 or (p.amount_eur and not a.price_eur)):
                a.price_eur, a.price_date, a.price_at, a.price_source = abs(p.amount_eur) / p.quantity, p.date, None, "TRADE"
        if known:
            dupes += 1
            continue
        session.add(
            Transaction(broker_id=b.id, asset_id=a.id if a else None, date=p.date, type=p.type, quantity=p.quantity,
                        amount_eur=p.amount_eur, fee_eur=p.fee_eur, tax_withheld_eur=p.tax_withheld_eur,
                        foreign_tax_eur=p.foreign_tax_eur, realized_pnl_eur=p.realized_pnl_eur, external_id=p.external_id,
                        cost_eur=p.cost_eur, order_ref=p.order_ref)
        )
        b.last_import = date.today()
        added += 1
    session.commit()
    return added, dupes
