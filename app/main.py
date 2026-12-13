import asyncio
import contextlib
import os
from datetime import date
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import portfolio
from app.db import SessionLocal, get_session, init_db
from app.freedom import Scenario, simulate
from app.importers import ImportError_, parse_file
from app.models import Asset, Broker, Expense, Setting, Snapshot, Transaction

STATIC = Path(__file__).parent / "static"
SNAPSHOT_INTERVAL_S = int(os.environ.get("SNAPSHOT_INTERVAL_S", str(6 * 3600)))


def record_snapshot(session: Session) -> Snapshot:
    value = sum(h["value_eur"] for h in portfolio.holdings(session))
    invested = session.scalar(
        select(func.coalesce(func.sum(Transaction.amount_eur), 0.0)).where(Transaction.type.in_(["DEPOSIT", "WITHDRAWAL"]))
    )
    snap = session.get(Snapshot, date.today()) or Snapshot(date=date.today())
    snap.value_eur, snap.net_invested_eur = round(value, 2), round(invested or 0.0, 2)
    session.add(snap)
    session.commit()
    return snap


async def snapshot_loop():
    while True:
        with SessionLocal() as s:
            record_snapshot(s)
        await asyncio.sleep(SNAPSHOT_INTERVAL_S)


@contextlib.asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    if os.environ.get("SEED_DEMO", "").lower() in {"1", "true", "yes"}:
        from app.seed import seed_demo

        with SessionLocal() as s:
            seed_demo(s)
    task = asyncio.create_task(snapshot_loop())
    yield
    task.cancel()


app = FastAPI(title="Portfolio Tracker", lifespan=lifespan)


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/api/summary")
def get_summary(session: Session = Depends(get_session)):
    return portfolio.summary(session)


@app.get("/api/holdings")
def get_holdings(session: Session = Depends(get_session)):
    return portfolio.holdings(session)


@app.get("/api/freedom")
def get_freedom(
    expected_return: float | None = None,
    inflation: float | None = None,
    monthly_savings: float | None = None,
    monthly_spend: float | None = None,
    shock: float = 0.0,
    session: Session = Depends(get_session),
):
    cfg = portfolio.settings(session)
    net_worth = portfolio.summary(session)["net_worth_eur"]
    spend = monthly_spend if monthly_spend is not None else portfolio.monthly_cost(session)
    scenario = Scenario(
        start_assets=net_worth,
        monthly_spend=spend,
        expected_return=expected_return if expected_return is not None else float(cfg["expected_return"]),
        inflation=inflation if inflation is not None else float(cfg["inflation"]),
        tax_on_yield=float(cfg["tax_on_yield"]),
        monthly_savings=monthly_savings if monthly_savings is not None else float(cfg["monthly_savings"]),
        start_year=date.today().year,
        birth_year=int(cfg["birth_year"]),
        pension_start_year=int(cfg["pension_start_year"]) if cfg["pension_start_year"] else None,
        pension_monthly_net=float(cfg["pension_monthly_net"]),
        shock=shock,
    )
    return {"scenario": scenario.__dict__, **simulate(scenario).to_dict()}


@app.get("/api/report/{year}")
def get_report(year: int, session: Session = Depends(get_session)):
    return portfolio.year_report(session, year)


@app.post("/api/import")
async def import_file(file: UploadFile, broker: str = "Manual", session: Session = Depends(get_session)):
    raw = await file.read()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    try:
        fmt, parsed = parse_file(text, default_broker=broker)
    except ImportError_ as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    brokers = {b.name: b for b in session.scalars(select(Broker))}
    assets = {a.symbol: a for a in session.scalars(select(Asset))}
    added = dupes = 0
    for p in parsed:
        b = brokers.get(p.broker)
        if b is None:
            b = brokers[p.broker] = Broker(name=p.broker, source="manual" if p.broker == "Manual" else "csv")
            session.add(b)
            session.flush()
        a = None
        if p.symbol:
            a = assets.get(p.symbol)
            if a is None:
                a = assets[p.symbol] = Asset(symbol=p.symbol, name=p.name, asset_class=p.asset_class or "STOCKS")
                session.add(a)
                session.flush()
            if p.quantity and abs(p.amount_eur) and (a.price_date is None or p.date >= a.price_date):
                a.price_eur, a.price_date = abs(p.amount_eur) / p.quantity, p.date  # last trade price until a feed is set
        exists = session.scalar(select(Transaction.id).where(Transaction.broker_id == b.id, Transaction.external_id == p.external_id))
        if exists:
            dupes += 1
            continue
        session.add(
            Transaction(broker_id=b.id, asset_id=a.id if a else None, date=p.date, type=p.type, quantity=p.quantity,
                        amount_eur=p.amount_eur, fee_eur=p.fee_eur, tax_withheld_eur=p.tax_withheld_eur,
                        foreign_tax_eur=p.foreign_tax_eur, realized_pnl_eur=p.realized_pnl_eur, external_id=p.external_id)
        )
        b.last_import = date.today()
        added += 1
    session.commit()
    record_snapshot(session)
    return {"format": fmt, "added": added, "duplicates": dupes}


class PriceIn(BaseModel):
    price_eur: float


@app.put("/api/assets/{symbol}/price")
def set_price(symbol: str, body: PriceIn, session: Session = Depends(get_session)):
    asset = session.scalar(select(Asset).where(Asset.symbol == symbol))
    if not asset:
        raise HTTPException(404, "Unknown asset")
    asset.price_eur, asset.price_date = body.price_eur, date.today()
    session.commit()
    record_snapshot(session)
    return {"symbol": symbol, "price_eur": asset.price_eur}


@app.get("/api/settings")
def get_settings(session: Session = Depends(get_session)):
    return portfolio.settings(session)


@app.put("/api/settings")
def put_settings(values: dict[str, str], session: Session = Depends(get_session)):
    for k, v in values.items():
        session.merge(Setting(key=k, value=str(v)))
    session.commit()
    return portfolio.settings(session)


class ExpenseIn(BaseModel):
    position: str
    category: str
    cost_eur: float
    frequency: str = "M"
    share: float = 1.0
    stage: str = "Need"


@app.get("/api/expenses")
def list_expenses(session: Session = Depends(get_session)):
    return [
        {**{c: getattr(e, c) for c in ("id", "position", "category", "cost_eur", "frequency", "share", "stage")},
         "monthly_share_eur": round(e.monthly_share_eur, 2)}
        for e in session.scalars(select(Expense).order_by(Expense.category))
    ]


@app.post("/api/expenses")
def add_expense(body: ExpenseIn, session: Session = Depends(get_session)):
    e = Expense(**body.model_dump())
    session.add(e)
    session.commit()
    return {"id": e.id}


@app.delete("/api/expenses/{expense_id}")
def delete_expense(expense_id: int, session: Session = Depends(get_session)):
    e = session.get(Expense, expense_id)
    if e:
        session.delete(e)
        session.commit()
    return {"deleted": bool(e)}


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")
