import asyncio
import contextlib
import logging
import os
from datetime import date
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import bitpanda_api, ingest, portfolio
from app.db import SessionLocal, get_session, init_db
from app.freedom import Scenario, simulate
from app.importers import ImportError_, parse_file
from app.models import Asset, Expense, Setting, Snapshot, Transaction

STATIC = Path(__file__).parent / "static"
SNAPSHOT_INTERVAL_S = int(os.environ.get("SNAPSHOT_INTERVAL_S", str(6 * 3600)))
log = logging.getLogger("portfolio")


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


def scheduled_sync() -> None:
    """Pull new broker data (if an API key is configured), then record today's value."""
    with SessionLocal() as s:
        if bitpanda_api.api_key():
            try:
                r = bitpanda_api.run_sync(s)
                log.info("Bitpanda sync: %s new, %s duplicates", r.added, r.duplicates)
            except Exception:  # keep the loop alive; the error is visible via the manual sync button
                log.exception("Bitpanda sync failed")
                s.rollback()
        record_snapshot(s)


async def snapshot_loop():
    while True:
        await asyncio.to_thread(scheduled_sync)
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

    added, dupes = ingest.store(session, parsed)
    record_snapshot(session)
    return {"format": fmt, "added": added, "duplicates": dupes}


@app.get("/api/bitpanda")
def bitpanda_status(session: Session = Depends(get_session)):
    last = portfolio.settings(session).get(bitpanda_api.LAST_SYNC_KEY)
    return {"configured": bool(bitpanda_api.api_key()), "last_sync": last}


@app.post("/api/bitpanda/sync")
def bitpanda_sync(full: bool = False, session: Session = Depends(get_session)):
    """Pull operations and prices from the Bitpanda API. full=true re-reads the whole history."""
    try:
        result = bitpanda_api.run_sync(session, full=full)
    except bitpanda_api.BitpandaError as exc:
        raise HTTPException(status_code=502 if bitpanda_api.api_key() else 400, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Could not reach Bitpanda: {exc}") from exc
    record_snapshot(session)
    return result.__dict__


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
