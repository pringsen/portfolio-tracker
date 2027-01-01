import asyncio
import contextlib
import hashlib
import logging
import os
import re
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import parse_qs, quote

import httpx
from fastapi import Depends, FastAPI, Form, HTTPException, Query, Request, UploadFile
from fastapi import Path as PathParam
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, BeforeValidator, Field, StringConstraints, model_validator
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.sessions import SessionMiddleware

from app import asset_settings, auth, bitpanda_api, charts, cpi, dashboard, documents, expenses, growth, history, ingest, integrations, mcp_auth, mcp_server, performance, portfolio, price_history, price_offers, prices, settlement, spending, tax_cost, tax_plan, tax_return, things, transactions, wallets
from app.auth import user_db
from app.db import SessionLocal, current_user_id, engine, init_db, user_session
from app.importers import ImportError_, bank, parse_file
from app.importers.price_file import parse_price_file
from app.models import DEFAULT_SETTINGS, Asset, BankAccount, Broker, CoinNote, DeletedTransaction, Document, Drawing, Expense, Snapshot, SpendRule, Thing, Transaction, User, Wallet, utcnow

STATIC = Path(__file__).parent / "static"
SNAPSHOT_INTERVAL_S = int(os.environ.get("SNAPSHOT_INTERVAL_S", str(6 * 3600)))
PRICE_TICK_S = 15  # how often to check whether a price feed is due; the feeds have their own intervals
log = logging.getLogger("portfolio")
logging.getLogger("httpx").setLevel(logging.WARNING)  # it would log request URLs, with wallet addresses and API keys


def record_snapshot(session: Session) -> Snapshot:
    things.refresh(session)
    price_history.note_all(session)
    value = portfolio.net_worth(session)
    invested = session.scalar(
        select(func.coalesce(func.sum(Transaction.amount_eur), 0.0)).where(Transaction.type.in_(["DEPOSIT", "WITHDRAWAL"]))
    )
    snap = session.get(Snapshot, (current_user_id(session), date.today())) or Snapshot(date=date.today())
    snap.value_eur, snap.net_invested_eur = round(value, 2), round(invested or 0.0, 2)
    session.add(snap)
    session.commit()
    return snap


def scheduled_sync() -> None:
    """For every user: pull new broker data (if they set an API key), then record today's value."""
    with SessionLocal() as s:
        user_ids = list(s.scalars(select(User.id)))
    for uid in user_ids:
        with user_session(uid) as s:
            if bitpanda_api.api_key(s):
                try:
                    r = bitpanda_api.run_sync(s)
                    log.info("Bitpanda sync for user %s: %s new, %s duplicates", uid, r.added, r.duplicates)
                except Exception:  # keep the loop alive; the error is visible via the manual sync button
                    log.exception("Bitpanda sync failed for user %s", uid)
                    s.rollback()
            for wallet_id in list(s.scalars(select(Wallet.id))):
                try:
                    if wallet := s.get(Wallet, wallet_id):
                        wallets.sync(s, wallet)
                except wallets.WalletError as exc:  # also shown on the Accounts page
                    log.warning("Wallet sync for user %s: %s", uid, exc)
            if s.scalar(select(Transaction.id).limit(1)) is not None:
                record_snapshot(s)


async def snapshot_loop():
    while True:
        await asyncio.to_thread(scheduled_sync)
        await asyncio.sleep(SNAPSHOT_INTERVAL_S)


async def price_loop(feed: prices.Feed):
    while True:
        try:
            await asyncio.to_thread(feed.tick)
        except Exception:  # keep the loop alive; prices keep the time they are from
            log.exception("%s price update failed", feed.source)
        await asyncio.sleep(PRICE_TICK_S)


def live_prices_on() -> bool:
    return os.environ.get("LIVE_PRICES", "true").strip().lower() not in ("false", "0", "no", "off")


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    if auth.sign_in_ready():
        log.info("Google sign-in on; redirect URI %s/auth/callback", auth.public_url() or "<this host>")
    else:
        log.error("Nobody can sign in until these are set: %s (see README)", ", ".join(auth.missing_settings()))
    feeds = [prices.Kraken(), prices.KrakenDays(), prices.KrakenHours(), prices.Gold(), prices.GoldDays(), prices.GoldHours(), prices.Xetra(), prices.LangSchwarz(), prices.LangSchwarzDays(), cpi.Update()] if live_prices_on() else []
    tasks = [asyncio.create_task(loop) for loop in (snapshot_loop(), dashboard.keep_ready(), *map(price_loop, feeds))]
    async with mcp_server.running() as app.state.mcp_enabled:
        yield
    for task in tasks:
        task.cancel()
    for feed in feeds:
        feed.close()
    engine.dispose()  # the last connection to go moves the write-ahead log into the database


class Compressed(GZipMiddleware):
    """Everything but the MCP server, whose answers may be streams, and documents, which are mostly compressed already."""

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if path in ("/mcp", "/mcp/") or path.startswith("/api/documents/"):
            return await self.app(scope, receive, send)
        await super().__call__(scope, receive, send)


app = FastAPI(title="Portfolio Tracker", lifespan=lifespan)
app.add_middleware(
    SessionMiddleware,
    secret_key=auth.session_secret(),
    session_cookie="pt_session",
    max_age=auth.SESSION_DAYS * 24 * 3600,
    same_site="lax",
    https_only=auth.cookie_secure(),
)
app.add_middleware(Compressed, minimum_size=1000, compresslevel=5)
app.include_router(auth.router)
app.include_router(mcp_auth.router)
app.router.routes.extend(mcp_server.routes)


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/api/dashboard")
def get_dashboard(session: Session = Depends(user_db)):
    """Everything the pages start with, in one answer that is kept ready, see app.dashboard."""
    return Response(dashboard.read(session), media_type="application/json")


@app.get("/api/summary")
def get_summary(session: Session = Depends(user_db)):
    return portfolio.summary(session)


@app.get("/api/holdings")
def get_holdings(session: Session = Depends(user_db)):
    return portfolio.holdings(session)


@app.get("/api/freedom")
def get_freedom(
    expected_return: float | None = None,
    inflation: float | None = None,
    monthly_savings: float | None = None,
    monthly_spend: float | None = None,
    shock: float = 0.0,
    tax_yearly: bool = False,
    volatility: float | None = Query(None, ge=0, le=1),
    with_range: bool = True,
    session: Session = Depends(user_db),
):
    return portfolio.freedom(session, expected_return, inflation, monthly_savings, monthly_spend, shock, tax_yearly, volatility, with_range)


@app.get("/api/report/{year}")
def get_report(year: int, session: Session = Depends(user_db)):
    return portfolio.year_report(session, year)


def _text(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


async def _import(session: Session, file: UploadFile, broker: str = "Manual", provider: str | None = None) -> dict:
    raw = await file.read()
    try:
        fmt, parsed = parse_file(_text(raw), default_broker=broker)
    except ImportError_ as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if provider and fmt not in integrations.PROVIDERS[provider].formats:
        raise HTTPException(422, f"This is not a {integrations.PROVIDERS[provider].name} export (it looks like: {fmt}). Nothing was imported.")

    added, dupes = ingest.store(session, parsed)
    documents.keep_import(session, file.filename, raw, parsed)
    session.commit()
    settlement.reconcile(session)
    record_snapshot(session)
    return {"format": fmt, "added": added, "duplicates": dupes, "skipped": getattr(parsed, "skipped", {}),
            "notes": getattr(parsed, "notes", []),
            "warnings": settlement.warnings(session) if fmt in integrations.PROVIDERS["flatex"].formats else []}


@app.post("/api/import")
async def import_file(file: UploadFile, broker: str = "Manual", session: Session = Depends(user_db)):
    return await _import(session, file, broker)


# ---- Integrations ----
class IntegrationIn(BaseModel):
    api_key: str | None = None
    withholds_kest: bool | None = None


def _provider(provider: str) -> str:
    if provider not in integrations.PROVIDERS:
        raise HTTPException(404, "Unknown integration")
    return provider


@app.get("/api/integrations")
def list_integrations(session: Session = Depends(user_db)):
    return integrations.listing(session)


@app.put("/api/integrations/{provider}")
def save_integration(body: IntegrationIn, provider: str = Depends(_provider), session: Session = Depends(user_db)):
    """Add an integration, or change the parameters of one that is there."""
    try:
        integrations.save(session, provider, api_key=body.api_key, withholds_kest=body.withholds_kest)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return integrations.listing(session)


@app.delete("/api/integrations/{provider}")
def remove_integration(provider: str = Depends(_provider), session: Session = Depends(user_db)):
    """Disconnect. Transactions that were already imported stay."""
    integrations.remove(session, provider)
    return integrations.listing(session)


@app.post("/api/integrations/{provider}/import")
async def import_for_integration(file: UploadFile, provider: str = Depends(_provider), session: Session = Depends(user_db)):
    """Like /api/import, but refuses files of another broker."""
    if not integrations.PROVIDERS[provider].formats:
        raise HTTPException(400, f"{integrations.PROVIDERS[provider].name} does not take files")
    result = await _import(session, file, provider=provider)
    integrations.save(session, provider)
    return result


# ---- Bitcoin and Ethereum wallets ----
class WalletIn(BaseModel):
    chain: str
    address: str
    name: str = ""
    api_key: str = ""  # Etherscan, for Ethereum; empty: the saved one


class WalletPatch(BaseModel):
    name: str | None = None
    api_key: str | None = None


def _wallet(wallet_id: int, session: Session = Depends(user_db)) -> Wallet:
    wallet = session.scalar(select(Wallet).where(Wallet.id == wallet_id))  # filtered to this user's wallets
    if not wallet:
        raise HTTPException(404, "Unknown wallet")
    return wallet


@app.post("/api/wallets", status_code=201)
def add_wallet(body: WalletIn, session: Session = Depends(user_db)):
    """Save a wallet after a quick check. Its history comes with the first sync."""
    if body.chain not in wallets.CHAINS:
        raise HTTPException(404, "Unknown blockchain")
    try:
        return {"id": wallets.add(session, body.chain, body.address, body.name, body.api_key).id}
    except wallets.WalletError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.patch("/api/wallets/{wallet_id}")
def update_wallet(body: WalletPatch, wallet: Wallet = Depends(_wallet), session: Session = Depends(user_db)):
    try:
        wallets.update(session, wallet, body.name, body.api_key)
    except wallets.WalletError as exc:
        raise HTTPException(422, str(exc)) from exc
    return integrations.listing(session)


@app.post("/api/wallets/{wallet_id}/sync")
def sync_wallet(wallet: Wallet = Depends(_wallet), session: Session = Depends(user_db)):
    try:
        result = wallets.sync(session, wallet)
    except wallets.WalletError as exc:
        raise HTTPException(502, str(exc)) from exc
    record_snapshot(session)
    return result.__dict__


@app.delete("/api/wallets/{wallet_id}")
def remove_wallet(wallet: Wallet = Depends(_wallet), session: Session = Depends(user_db)):
    """Remove a wallet and the transactions that were read from its chain."""
    wallets.remove(session, wallet)
    record_snapshot(session)
    return integrations.listing(session)


@app.get("/api/bitpanda")
def bitpanda_status(session: Session = Depends(user_db)):
    cfg = portfolio.settings(session)
    return {
        "configured": bool(bitpanda_api.api_key(session)),
        "own_key": bool(cfg.get(bitpanda_api.KEY_SETTING)),
        "last_sync": cfg.get(bitpanda_api.LAST_SYNC_KEY),
    }


class KeyIn(BaseModel):
    api_key: str


@app.put("/api/bitpanda/key")
def bitpanda_set_key(body: KeyIn, session: Session = Depends(user_db)):
    """Store (or with an empty key, remove) the user's own Bitpanda API key."""
    integrations.set_bitpanda_key(session, body.api_key)
    return bitpanda_status(session)


class KeyTestIn(BaseModel):
    api_key: str = ""  # empty: test the key that is in use


@app.post("/api/bitpanda/test")
def bitpanda_test(body: KeyTestIn, session: Session = Depends(user_db)):
    """Check a key against Bitpanda without saving it or importing anything."""
    entered = body.api_key.strip()
    cfg = portfolio.settings(session)
    source = "entered" if entered else "saved" if cfg.get(bitpanda_api.KEY_SETTING) else "server"
    result = bitpanda_api.check_key(entered or bitpanda_api.api_key(session))
    if source != "entered":
        failed = " ".join(c["detail"] for c in result["checks"] if not c["ok"])
        bitpanda_api.record_state(session, result["ok"], failed or result["message"])
    return {**result, "key_source": source}


@app.post("/api/bitpanda/sync")
def bitpanda_sync(full: bool = False, session: Session = Depends(user_db)):
    """Pull operations and prices from the Bitpanda API. full=true re-reads the whole history."""
    try:
        result = bitpanda_api.run_sync(session, full=full)
    except bitpanda_api.BitpandaError as exc:
        raise HTTPException(status_code=502 if bitpanda_api.api_key(session) else 400, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Could not reach Bitpanda: {exc}") from exc
    record_snapshot(session)
    return result.__dict__


class PriceIn(BaseModel):
    price_eur: float


@app.put("/api/assets/{symbol}/price")
def set_price(symbol: str, body: PriceIn, session: Session = Depends(user_db)):
    asset = session.scalar(select(Asset).where(Asset.symbol == symbol))
    if not asset:
        raise HTTPException(404, "Unknown asset")
    if session.get(Thing, asset.id):
        raise HTTPException(409, "The value of this comes from what you entered under Things you own")
    now = utcnow()
    asset.price_eur, asset.price_date, asset.price_at, asset.price_source = body.price_eur, now.date(), now, "MANUAL"
    session.commit()
    record_snapshot(session)
    return {"symbol": symbol, "price_eur": asset.price_eur}


def _asset(symbol: str, session: Session = Depends(user_db)) -> Asset:
    asset = session.scalar(select(Asset).where(Asset.symbol == symbol))
    if not asset:
        raise HTTPException(404, "Unknown asset")
    return asset


# ---- Tax cost, and where coins came from ----
class CoinNoteIn(BaseModel):
    kind: Literal["LOST", "SENT", "COST"]
    to_id: int | None = None  # SENT: the transaction with which they arrived
    cost_eur: float = Field(0.0, ge=0, le=1e9)
    bought: date | None = None
    text: str = Field("", max_length=256)


def _transaction(transaction_id: int, session: Session = Depends(user_db)) -> Transaction:
    t = session.scalar(select(Transaction).where(Transaction.id == transaction_id))
    if not t:
        raise HTTPException(404, "Unknown transaction")
    return t


@app.get("/api/tax")
def get_tax(session: Session = Depends(user_db)):
    return tax_cost.overview(session)


@app.put("/api/transactions/{transaction_id}/note")
def put_coin_note(body: CoinNoteIn, t: Transaction = Depends(_transaction), session: Session = Depends(user_db)):
    """Coins that left were lost or arrived later, or coins of unknown origin had this cost."""
    try:
        tax_cost.set_note(session, t, body.kind, body.cost_eur, body.bought, body.to_id, body.text)
    except tax_cost.Invalid as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    return tax_cost.overview(session)


@app.delete("/api/transactions/{transaction_id}/note")
def delete_coin_note(t: Transaction = Depends(_transaction), session: Session = Depends(user_db)):
    if note := session.scalar(select(CoinNote).where(CoinNote.transaction_id == t.id)):
        session.delete(note)
        session.commit()
    return tax_cost.overview(session)


# ---- The tax return (form E 1kv) ----
TaxYearPath = Annotated[int, PathParam(ge=tax_return.FIRST_YEAR, le=2100)]


class TaxAnswersIn(BaseModel):
    """Only what is sent changes. null: not answered, or not filed."""
    sold_elsewhere: bool | None = None
    family_allowance: bool | None = None
    filed: bool | None = None


class TaxReportIn(BaseModel):
    figures: dict[str, Annotated[float, Field(ge=-1e9, le=1e9, allow_inf_nan=False)]]
    complete: bool = True  # a broker's tax report; false: single figures


class TaxKindIn(BaseModel):
    kind: Literal["", "SHARE", "FUND", "DERIVATIVE"]  # empty: let the app guess


def _tax_broker(broker_id: int, session: Session = Depends(user_db)) -> Broker:
    return _own_broker(session, broker_id)


@app.get("/api/tax-return/{year}")
def get_tax_return(year: TaxYearPath, session: Session = Depends(user_db)):
    return tax_return.overview(session, year)


@app.get("/api/tax-plan")
def get_tax_plan(session: Session = Depends(user_db)):
    """What selling before the end of this year would do to its tax."""
    return tax_plan.overview(session)


@app.put("/api/tax-return/{year}")
def put_tax_answers(year: TaxYearPath, body: TaxAnswersIn, session: Session = Depends(user_db)):
    values = body.model_dump(exclude_unset=True)
    if "filed" in values:
        values["filed_on"] = date.today() if values.pop("filed") else None
    tax_return.set_answers(session, year, values)
    session.commit()
    return tax_return.overview(session, year)


@app.put("/api/tax-return/{year}/brokers/{broker_id}")
def put_tax_report(year: TaxYearPath, body: TaxReportIn, broker: Broker = Depends(_tax_broker), session: Session = Depends(user_db)):
    """Figures from a broker's tax report, which replace those of the app."""
    try:
        tax_return.set_report(session, year, broker, body.figures, body.complete)
    except tax_return.Invalid as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    return tax_return.overview(session, year)


@app.delete("/api/tax-return/{year}/brokers/{broker_id}")
def delete_tax_report(year: TaxYearPath, broker: Broker = Depends(_tax_broker), session: Session = Depends(user_db)):
    tax_return.remove_report(session, year, broker)
    session.commit()
    return tax_return.overview(session, year)


@app.put("/api/assets/{symbol}/tax-kind")
def put_tax_kind(body: TaxKindIn, asset: Asset = Depends(_asset), session: Session = Depends(user_db)):
    asset.tax_kind = body.kind
    session.commit()
    return {"symbol": asset.symbol, "kind": tax_return.kind(asset)}


# ---- The list of transactions ----
Money = Annotated[float, Field(ge=-1e9, le=1e9, allow_inf_nan=False)]


class TransactionIn(BaseModel):
    date: date
    type: Literal["BUY", "SELL", "DIVIDEND", "INTEREST", "DEPOSIT", "WITHDRAWAL", "FEE", "TAX", "REBOOKING"]
    broker_id: int
    asset_id: int | None
    quantity: Annotated[float, Field(ge=-1e12, le=1e12, allow_inf_nan=False)]
    amount_eur: Money
    fee_eur: Money
    tax_withheld_eur: Money
    foreign_tax_eur: Money
    realized_pnl_eur: Money | None


@contextlib.contextmanager
def _changing_transactions(session: Session):
    try:
        yield
    except transactions.Invalid as exc:
        session.rollback()
        raise HTTPException(422, str(exc)) from exc


# ---- Original documents, see app.documents ----
def _document(document_id: int, session: Session = Depends(user_db)) -> Document:
    doc = session.scalar(select(Document).where(Document.id == document_id))  # filtered to this user's documents
    if not doc:
        raise HTTPException(404, "Unknown document")
    return doc


@app.get("/api/documents")
def list_documents(year: int | None = None, session: Session = Depends(user_db)):
    return documents.listing(session, year)


@app.post("/api/documents", status_code=201)
async def add_document(file: UploadFile, kind: str = Form(), broker_id: int | None = Form(None),
                       year: int | None = Form(None, ge=1990, le=2100), session: Session = Depends(user_db)):
    broker = _own_broker(session, broker_id) if broker_id is not None else None
    try:
        doc = documents.add(session, file.filename, await file.read(documents.MAX_BYTES + 1), kind, broker, year)
    except documents.AlreadyThere as exc:
        raise HTTPException(409, str(exc)) from exc
    except documents.Invalid as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    return documents.row(doc, {broker.id: broker.name} if broker else {})


@app.get("/api/documents/{document_id}/file")
def download_document(doc: Document = Depends(_document)):
    """Always as a download: a file from elsewhere must not run as a page of this app."""
    return Response(doc.content, media_type=documents.media_type(doc.name) or "application/octet-stream", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(doc.name, safe='')}", "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


@app.delete("/api/documents/{document_id}")
def delete_document(doc: Document = Depends(_document), session: Session = Depends(user_db)):
    session.delete(doc)
    session.commit()
    return {"deleted": True}


@app.get("/api/transactions")
def list_transactions(q: str = Query("", max_length=80), type: str | None = None, broker_id: int | None = None, year: int | None = Query(None, ge=1900, le=9998),
                      edited: bool = False, limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0), session: Session = Depends(user_db)):
    """Newest first. `total` counts everything that matches, not just this page."""
    return transactions.listing(session, q, type, broker_id, year, edited, limit, offset)


@app.get("/api/transactions/options")
def get_transaction_options(session: Session = Depends(user_db)):
    return transactions.options(session)


@app.get("/api/transactions/deleted")
def list_deleted_transactions(session: Session = Depends(user_db)):
    return transactions.deleted(session)


@app.post("/api/transactions/deleted/{deleted_id}/restore")
def restore_deleted_transaction(deleted_id: int, session: Session = Depends(user_db)):
    d = session.scalar(select(DeletedTransaction).where(DeletedTransaction.id == deleted_id))
    if not d:
        raise HTTPException(404, "Unknown transaction")
    with _changing_transactions(session):
        t = transactions.bring_back(session, d)
        session.commit()
    record_snapshot(session)
    return transactions.read(session, t)


@app.post("/api/transactions/{transaction_id}/preview")
def preview_transaction(body: TransactionIn | None = None, t: Transaction = Depends(_transaction), session: Session = Depends(user_db)):
    """What a change would do to cash, holdings and net worth. Without a body: what deleting it would do."""
    with _changing_transactions(session):
        return transactions.preview(session, t, body.model_dump() if body else None)


@app.put("/api/transactions/{transaction_id}")
def change_transaction(body: TransactionIn, t: Transaction = Depends(_transaction), session: Session = Depends(user_db)):
    with _changing_transactions(session):
        transactions.change(session, t, body.model_dump())
        session.commit()
    record_snapshot(session)
    return transactions.read(session, t)


@app.post("/api/transactions/{transaction_id}/undo")
def undo_transaction(t: Transaction = Depends(_transaction), session: Session = Depends(user_db)):
    """Put back the values from before the first edit."""
    transactions.undo(session, t)
    session.commit()
    record_snapshot(session)
    return transactions.read(session, t)


@app.delete("/api/transactions/{transaction_id}")
def delete_transaction(t: Transaction = Depends(_transaction), session: Session = Depends(user_db)):
    with _changing_transactions(session):
        gone = transactions.remove(session, t)
        session.commit()
    record_snapshot(session)
    return {"deleted_id": gone.id}


# ---- Performance and settings of an asset ----


@app.get("/api/performance")
def get_performance(session: Session = Depends(user_db)):
    """Every asset held, once, with its gain and return per period."""
    return performance.overview(session)


@app.get("/api/past")
def get_past(session: Session = Depends(user_db)):
    """Since the first transaction: value and money put in over time, gain per year and per asset."""
    return history.overview(session)


@app.get("/api/performance/{symbol}")
def get_performance_chart(symbol: str, period: Literal["1m", "3m", "ytd", "1y", "all"] = "ytd", session: Session = Depends(user_db)):
    found = performance.series(session, symbol, period)
    if found is None:
        raise HTTPException(404, "You don't hold this asset")
    return found


class AssetSettingsIn(BaseModel):
    name: str
    asset_class: str
    part_of: str = ""
    expected_return: float | None = None  # a fraction; empty: the one for the whole portfolio


@app.get("/api/assets/{symbol}/settings")
def get_asset_settings(asset: Asset = Depends(_asset), session: Session = Depends(user_db)):
    return asset_settings.read(session, asset)


@app.put("/api/assets/{symbol}/settings")
def put_asset_settings(body: AssetSettingsIn, asset: Asset = Depends(_asset), session: Session = Depends(user_db)):
    try:
        asset_settings.save(session, asset, body.name, body.asset_class, body.part_of, body.expected_return)
    except asset_settings.Invalid as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    return asset_settings.read(session, asset)


# ---- Things you own ----
Eur = Annotated[float, Field(ge=0, le=1e9, allow_inf_nan=False)]
Share = Annotated[float, Field(ge=0, lt=1, allow_inf_nan=False)]
Quantity = Annotated[float, Field(gt=0, le=1e6, allow_inf_nan=False)]


class GoldIn(BaseModel):
    kind: Literal["GOLD"]
    name: str
    cut: Share = 0.01  # how much less than the gold price a dealer pays
    in_plan: bool = True


class NewGoldIn(GoldIn):
    quantity: Quantity
    each_eur: Eur
    bought: date


class WearIn(BaseModel):
    kind: Literal["WEAR"]
    name: str
    in_plan: bool = False
    start_eur: Annotated[float, Field(gt=0, le=1e9, allow_inf_nan=False)]
    start_on: date
    method: Literal["LINE", "REST", "DATE"]
    rate: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)] = 0.0  # per year
    end_eur: Eur | None = None
    end_on: date | None = None


class BookingIn(BaseModel):
    type: Literal["BUY", "SELL"]
    quantity: Quantity
    each_eur: Eur
    date: date


class CorrectionIn(BaseModel):
    value_eur: Eur | None  # null: forget it
    on: date | None = None


def _thing(symbol: str, session: Session = Depends(user_db)) -> Thing:
    thing = session.scalar(select(Thing).join(Asset, Asset.id == Thing.asset_id).where(Asset.symbol == symbol))
    if not thing:
        raise HTTPException(404, "Unknown thing")
    return thing


@contextlib.contextmanager
def _changing_things(session: Session):
    try:
        yield
    except things.Invalid as exc:
        session.rollback()
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    record_snapshot(session)


def _gold_quote() -> prices.Quote | None:
    if not live_prices_on():
        return None
    try:
        return price_offers.kraken.fetch({prices.GOLD_TOKEN: datetime.min}).get(prices.GOLD_TOKEN)
    except prices.FeedError as exc:
        log.warning("No gold price: %s", exc)
        return None


@app.get("/api/things")
def get_things(session: Session = Depends(user_db)):
    """Gold coins and things that lose value, with what was entered about them."""
    return things.overview(session)


@app.get("/api/gold", dependencies=[Depends(user_db)])
def get_gold_price():
    """An ounce of gold in EUR now, or null."""
    quote = _gold_quote()
    return {"price_eur": quote.price_eur if quote else None}


@app.post("/api/things", status_code=201)
def add_thing(body: Annotated[NewGoldIn | WearIn, Field(discriminator="kind")], session: Session = Depends(user_db)):
    quote = _gold_quote() if body.kind == "GOLD" else None  # before anything is written, so that the database isn't locked meanwhile
    with _changing_things(session):
        fields = body.model_dump(exclude={"kind"})
        thing = things.add_gold(session, **fields, quote=quote) if body.kind == "GOLD" else things.add_wear(session, **fields)
        symbol = session.get(Asset, thing.asset_id).symbol
    return {"symbol": symbol}


@app.put("/api/things/{symbol}")
def change_thing(body: Annotated[GoldIn | WearIn, Field(discriminator="kind")], thing: Thing = Depends(_thing), session: Session = Depends(user_db)):
    if body.kind != thing.kind:
        raise HTTPException(422, "The kind of a thing can't be changed")
    with _changing_things(session):
        change = things.change_gold if body.kind == "GOLD" else things.change_wear
        change(session, thing, **body.model_dump(exclude={"kind"}))
    return things.overview(session)


@app.delete("/api/things/{symbol}")
def delete_thing(thing: Thing = Depends(_thing), session: Session = Depends(user_db)):
    with _changing_things(session):
        things.remove(session, thing)
    return {"deleted": True}


@app.put("/api/things/{symbol}/value")
def correct_thing(body: CorrectionIn, thing: Thing = Depends(_thing), session: Session = Depends(user_db)):
    """What a thing that loses value was really worth on a day."""
    with _changing_things(session):
        things.correct(session, thing, body.value_eur, body.on)
    return things.overview(session)


@app.post("/api/things/{symbol}/bookings", status_code=201)
def add_booking(body: BookingIn, thing: Thing = Depends(_thing), session: Session = Depends(user_db)):
    with _changing_things(session):
        things.book(session, thing, body.type, body.quantity, body.each_eur, body.date)
    return things.overview(session)


@app.put("/api/things/{symbol}/bookings/{booking_id}")
def change_booking(booking_id: int, body: BookingIn, thing: Thing = Depends(_thing), session: Session = Depends(user_db)):
    with _changing_things(session):
        things.book(session, thing, body.type, body.quantity, body.each_eur, body.date, booking_id)
    return things.overview(session)


@app.delete("/api/things/{symbol}/bookings/{booking_id}")
def delete_booking(booking_id: int, thing: Thing = Depends(_thing), session: Session = Depends(user_db)):
    with _changing_things(session):
        things.unbook(session, thing, booking_id)
    return things.overview(session)


# ---- Price feeds ----
INSTRUMENT = r"[0-9]{1,12}"


class FeedIn(BaseModel):
    feed: Literal["LS", "KRAKEN", "XETRA", "BITPANDA", "MANUAL"]
    backup: Literal["", "LS", "KRAKEN", "XETRA", "BITPANDA"] = ""
    instrument: str = Field("", pattern=f"^({INSTRUMENT})?$")  # of Lang & Schwarz
    price_eur: float | None = None  # if set by hand
    force: bool = False


def _live_only() -> None:
    if not live_prices_on():
        raise HTTPException(409, "Live prices are turned off on the server (LIVE_PRICES)")


@app.get("/api/assets/{symbol}/feeds")
def get_feeds(asset: Asset = Depends(_asset), session: Session = Depends(user_db)):
    """What each price feed has for an asset, and which one is chosen."""
    return price_offers.offers(session, asset, live_prices_on())


@app.put("/api/assets/{symbol}/feed")
def set_feed(body: FeedIn, asset: Asset = Depends(_asset), session: Session = Depends(user_db)):
    """409: the prices of the instrument don't look like the asset's; `force` uses it anyway."""
    if body.feed != "MANUAL":
        _live_only()
    try:
        price_offers.choose(session, asset, body.feed, body.backup, body.instrument, body.price_eur, body.force)
    except price_offers.CannotUse as exc:
        raise HTTPException(422, str(exc)) from exc
    except price_history.WrongAsset as exc:
        raise HTTPException(409, str(exc)) from exc
    except prices.FeedError as exc:
        raise HTTPException(502, f"{exc}. Nothing was changed.") from exc
    session.commit()
    record_snapshot(session)
    return {"symbol": asset.symbol, "feed": asset.price_feed, "price_eur": asset.price_eur}


@app.get("/api/feeds/ls/search", dependencies=[Depends(user_db), Depends(_live_only)])
def search_instruments(q: str = Query(min_length=2, max_length=80)):
    try:
        return price_offers.search(q)
    except prices.FeedError as exc:
        raise HTTPException(502, str(exc)) from exc


@app.get("/api/feeds/ls/{instrument}", dependencies=[Depends(user_db), Depends(_live_only)])
def get_instrument(instrument: str = PathParam(pattern=f"^{INSTRUMENT}$")):
    try:
        found = price_offers.chart(instrument)
    except prices.FeedError as exc:
        raise HTTPException(502, str(exc)) from exc
    if not found:
        raise HTTPException(404, "Lang & Schwarz has no price for this instrument")
    return found


# ---- Price history ----


@app.get("/api/prices/{symbol}")
def get_price_history(asset: Asset = Depends(_asset), session: Session = Depends(user_db)):
    return price_history.detail(session, asset)


@app.post("/api/prices/import")
async def import_prices(file: UploadFile, symbol: str | None = None, force: bool = False, session: Session = Depends(user_db)):
    """Fill gaps in the price history from a file. `symbol` says which asset it is if the file doesn't.

    409: the prices don't look like that asset's; `force` imports them anyway.
    """
    try:
        parsed = parse_price_file(_text(await file.read()), utcnow().date())
    except ImportError_ as exc:
        raise HTTPException(422, str(exc)) from exc
    assets = {a.symbol: a for a in session.scalars(select(Asset))}
    found = {}
    for named, days in parsed.prices.items():
        if named and symbol and named != symbol:
            raise HTTPException(422, f"This file is for {named}, not for {symbol}. Nothing was imported.")
        if not (named or symbol):
            raise HTTPException(422, "The file doesn't say which asset it is for. Choose the asset and upload it again.")
        if (key := named or symbol) not in assets:
            raise HTTPException(422, f"You have no asset {key}. Nothing was imported.")
        found[key] = days
    try:
        if not force:
            for key, days in found.items():
                price_history.check_same_asset(session, assets[key], days)
    except price_history.WrongAsset as exc:
        raise HTTPException(409, str(exc)) from exc
    out = [{"symbol": key, "name": assets[key].name or key, "added": price_history.fill(session, assets[key], days, price_history.IMPORT),
            "days": len(days), "first": min(days).isoformat(), "last": max(days).isoformat()} for key, days in found.items()]
    if parsed.candles:
        charts.save(session, assets[next(iter(found))], charts.DAY, charts.from_days(parsed.candles), price_history.IMPORT)
    session.commit()
    return {"format": parsed.format, "assets": out}


@app.delete("/api/prices/{symbol}/imported")
def delete_imported_prices(asset: Asset = Depends(_asset), session: Session = Depends(user_db)):
    removed = price_history.remove_imported(session, asset)
    session.commit()
    return {"removed": removed}


# ---- Charts ----
Point = tuple[Annotated[int, Field(ge=0, le=2**40)], Annotated[float, Field(gt=0, le=1e12)]]  # seconds since 1970, price


class DrawingIn(BaseModel):
    kind: Literal["LEVEL", "TREND", "MEASURE"]
    a: Point
    b: Point | None = None

    @model_validator(mode="after")
    def _points(self):
        if (self.kind == "LEVEL") != (self.b is None):
            raise ValueError("A level has one point, everything else has two")
        return self


@app.get("/api/charts")
def get_charts(session: Session = Depends(user_db)):
    """The assets that have a chart: price, changes and how far back the prices go."""
    hours = charts.with_hours(session)
    return [a | {"hours": a["id"] in hours} for a in price_history.overview(session)]


@app.get("/api/charts/{symbol}")
def get_chart(step: Literal["H", "D", "W", "M"] = "D", asset: Asset = Depends(_asset), session: Session = Depends(user_db)):
    return charts.chart(session, asset, step)


@app.post("/api/charts/{symbol}/drawings")
def add_drawing(body: DrawingIn, asset: Asset = Depends(_asset), session: Session = Depends(user_db)):
    try:
        drawing = charts.draw(session, asset, body.kind, body.a, body.b)
    except charts.TooMany as exc:
        raise HTTPException(409, str(exc)) from exc
    session.commit()
    return charts.as_json(drawing)


@app.delete("/api/charts/{symbol}/drawings/{drawing_id}")
def delete_drawing(drawing_id: int, asset: Asset = Depends(_asset), session: Session = Depends(user_db)):
    drawing = session.scalar(select(Drawing).where(Drawing.id == drawing_id, Drawing.asset_id == asset.id))
    if drawing:  # otherwise it was removed on another device
        session.delete(drawing)
        session.commit()
    return {"removed": drawing is not None}


# Settings people can edit, with the range a value must be in. Percentages are stored as fractions (0.10 = 10%).
SETTING_RANGES: dict[str, tuple[float, float]] = {
    "inflation": (-0.1, 0.5),
    "expected_return": (-0.5, 1.0),
    "cash_return": (-0.5, 1.0),
    "tax_on_yield": (0.0, 1.0),
    "kest_rate": (0.0, 1.0),
    "birth_year": (1900, date.today().year),
    "pension_start_year": (1950, 2120),
    "pension_monthly_net": (0, 1_000_000),
    "monthly_savings": (0, 10_000_000),
    "risk_free_rate": (-0.05, 0.5),
}
OPTIONAL_SETTINGS = {"pension_start_year"}  # may be left empty
assert set(SETTING_RANGES) == set(DEFAULT_SETTINGS)


@app.get("/api/settings")
def get_settings(session: Session = Depends(user_db)):
    cfg = portfolio.settings(session)
    return {k: cfg[k] for k in SETTING_RANGES}


def _clean_setting(key: str, value) -> str:
    if key not in SETTING_RANGES:
        raise HTTPException(400, f"Unknown setting '{key}'")
    text = str(value).strip().replace(",", ".")
    if not text and key in OPTIONAL_SETTINGS:
        return ""
    try:
        number = float(text)
    except ValueError:
        raise HTTPException(422, f"{key} must be a number, got '{value}'") from None
    lo, hi = SETTING_RANGES[key]
    if not lo <= number <= hi:
        raise HTTPException(422, f"{key} must be between {lo:g} and {hi:g}, got {number:g}")
    return str(int(number)) if key.endswith("_year") else text


@app.put("/api/settings")
def put_settings(values: dict[str, str | float | int], session: Session = Depends(user_db)):
    """Change some settings. Checks every value first and changes nothing if one is invalid."""
    clean = {k: _clean_setting(k, v) for k, v in values.items()}
    for k, v in clean.items():
        portfolio.set_setting(session, k, v)
    session.commit()
    return get_settings(session)


class ProfileIn(BaseModel):
    name: str


@app.put("/api/me")
def update_me(body: ProfileIn, session: Session = Depends(user_db)):
    name = body.name.strip()
    if not 0 < len(name) <= 128:
        raise HTTPException(422, "Name must be 1 to 128 characters")
    user = session.get(User, current_user_id(session))
    user.name = name
    session.commit()
    return {"name": user.name}


# ---- Brokers ----
BROKER_SOURCES = ("csv", "api", "manual")


def _broker_rows(session: Session) -> list[dict]:
    counts = dict(session.execute(select(Transaction.broker_id, func.count()).group_by(Transaction.broker_id)).all())
    values: dict[str, float] = {}
    for h in portfolio.holdings(session):
        values[h["broker"]] = values.get(h["broker"], 0.0) + h["value_eur"]
    accounts = {c["broker"]: c["balance_eur"] for c in portfolio.cash(session)}
    return [
        {"id": b.id, "name": b.name, "source": b.source, "withholds_kest": b.withholds_kest,
         "cash_eur": b.cash_eur, "cash_on": b.cash_on.isoformat() if b.cash_on else None, "cash_now_eur": accounts.get(b.name),
         "last_import": b.last_import.isoformat() if b.last_import else None,
         "transactions": counts.get(b.id, 0), "value_eur": round(values.get(b.name, 0.0) + max(accounts.get(b.name, 0.0), 0.0), 2)}
        for b in session.scalars(select(Broker).order_by(Broker.name))
    ]


class BrokerIn(BaseModel):
    name: str
    source: str = "manual"
    withholds_kest: bool = False


class BrokerPatch(BaseModel):
    name: str | None = None
    source: str | None = None
    withholds_kest: bool | None = None
    cash_eur: float | None = Field(None, ge=-1e9, le=1e9)  # balance of the cash account at the end of cash_on; null: not known
    cash_on: date | None = None


def _check_broker_fields(session: Session, name: str | None, source: str | None, broker_id: int | None = None) -> None:
    if name is not None:
        if not 0 < len(name) <= 64:
            raise HTTPException(422, "Broker name must be 1 to 64 characters")
        clash = session.scalar(select(Broker).where(func.lower(Broker.name) == name.lower()))
        if clash and clash.id != broker_id:
            raise HTTPException(409, f"You already have a broker called {clash.name}")
    if source is not None and source not in BROKER_SOURCES:
        raise HTTPException(422, f"Source must be one of {', '.join(BROKER_SOURCES)}")


@app.get("/api/brokers")
def list_brokers(session: Session = Depends(user_db)):
    return _broker_rows(session)


@app.post("/api/brokers", status_code=201)
def add_broker(body: BrokerIn, session: Session = Depends(user_db)):
    name = body.name.strip()
    _check_broker_fields(session, name, body.source)
    b = Broker(name=name, source=body.source, withholds_kest=body.withholds_kest)
    session.add(b)
    session.commit()
    return next(r for r in _broker_rows(session) if r["id"] == b.id)


def _own_broker(session: Session, broker_id: int) -> Broker:
    b = session.scalar(select(Broker).where(Broker.id == broker_id))  # filtered to this user's brokers
    if not b:
        raise HTTPException(404, "Unknown broker")
    return b


@app.patch("/api/brokers/{broker_id}")
def update_broker(broker_id: int, body: BrokerPatch, session: Session = Depends(user_db)):
    b = _own_broker(session, broker_id)
    name = body.name.strip() if body.name is not None else None
    _check_broker_fields(session, name, body.source, broker_id)
    if name is not None:
        b.name = name
    if body.source is not None:
        b.source = body.source
    if body.withholds_kest is not None:
        b.withholds_kest = body.withholds_kest
    if "cash_eur" in body.model_fields_set:
        if body.cash_eur is not None and (body.cash_on is None or body.cash_on > date.today()):
            raise HTTPException(422, "Enter the day of the statement. It can't be in the future")
        b.cash_eur, b.cash_on = body.cash_eur, body.cash_on if body.cash_eur is not None else None
    session.commit()
    return next(r for r in _broker_rows(session) if r["id"] == b.id)


@app.delete("/api/brokers/{broker_id}")
def delete_broker(broker_id: int, session: Session = Depends(user_db)):
    b = _own_broker(session, broker_id)
    n = session.scalar(select(func.count()).select_from(Transaction).where(Transaction.broker_id == b.id))
    if n:
        raise HTTPException(409, f"{b.name} has {n} transactions, so it can't be deleted")
    if n := transactions.moved_away(session, b):
        raise HTTPException(409, f"{n} transactions were imported for {b.name} and moved to another broker, so it can't be deleted")
    if session.scalar(select(Wallet.id).where(Wallet.broker_id == b.id)):
        raise HTTPException(409, f"{b.name} is a wallet. Remove it under Integrations")
    settlement.forget(session, b)
    transactions.forget_deleted(session, b)
    tax_return.forget(session, b)
    documents.forget(session, b)
    session.delete(b)
    session.commit()
    return {"deleted": True}


Stage = Annotated[Literal["Need", "Want", "Fun"], BeforeValidator(lambda v: "Fun" if v == "Nice to have" else v)]  # its name in the sheet
Frequency = Literal["M", "Q", "H", "Y"]
Euros = Annotated[float, Field(ge=0, le=10_000_000)]


class ExpenseEdit(BaseModel):
    position: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    category: Annotated[str, Field(max_length=32)] = ""
    share: Annotated[float, Field(gt=0, le=1)] = 1.0
    stage: Stage = "Need"


class ExpenseValueIn(BaseModel):
    cost_eur: Euros  # 0: the expense ends
    frequency: Frequency = "M"
    start_on: str | None = None  # YYYY-MM; empty: this month
    reason: Literal["PRICE", "CHOICE", "BANK"] = "PRICE"


class ExpenseIn(ExpenseEdit):
    cost_eur: Euros
    frequency: Frequency = "M"
    start_on: str | None = None


@contextlib.contextmanager
def _expense_errors():
    try:
        yield
    except expenses.ExpenseError as exc:
        raise HTTPException(422, str(exc)) from exc


def _month(text: str | None) -> date:
    return expenses.parse_month(text) if text else date.today().replace(day=1)


def _expense(session: Session, expense_id: int) -> Expense:
    if e := session.get(Expense, expense_id):
        return e
    raise HTTPException(404, "This expense doesn't exist")


def _inflation(session: Session) -> float:
    return float(portfolio.settings(session)["inflation"])


@app.get("/api/expenses")
def list_expenses(session: Session = Depends(user_db)):
    return expenses.listing(session, _inflation(session))


@app.get("/api/expenses/overview")
def expenses_overview(session: Session = Depends(user_db)):
    return expenses.overview(session, _inflation(session))


@app.post("/api/expenses")
def add_expense(body: ExpenseIn, session: Session = Depends(user_db)):
    with _expense_errors():
        e = expenses.add(session, body.position, body.stage, body.cost_eur, body.frequency, _month(body.start_on), body.share, body.category)
    session.commit()
    return {"id": e.id}


@app.post("/api/expenses/import")
async def import_expenses(file: UploadFile, start_on: str | None = None, session: Session = Depends(user_db)):
    text = _text(await file.read())
    with _expense_errors():
        result = expenses.import_csv(session, text, _month(start_on))
    session.commit()
    return result


@app.put("/api/expenses/{expense_id}")
def edit_expense(expense_id: int, body: ExpenseEdit, session: Session = Depends(user_db)):
    """Name, priority and share. They count for the whole history."""
    e = _expense(session, expense_id)
    e.position, e.category, e.stage, e.share = body.position, body.category, body.stage, body.share
    session.commit()
    return {"id": e.id}


@app.post("/api/expenses/{expense_id}/values")
def set_expense_value(expense_id: int, body: ExpenseValueIn, session: Session = Depends(user_db)):
    e = _expense(session, expense_id)
    with _expense_errors():
        expenses.set_value(session, e, body.cost_eur, body.frequency, _month(body.start_on), body.reason)
    session.commit()
    return {"id": e.id}


@app.delete("/api/expenses/{expense_id}/values/{value_id}")
def delete_expense_value(expense_id: int, value_id: int, session: Session = Depends(user_db)):
    e = _expense(session, expense_id)
    with _expense_errors():
        deleted = expenses.delete_value(session, e, value_id)
    session.commit()
    return {"deleted": deleted}


@app.delete("/api/expenses/{expense_id}")
def delete_expense(expense_id: int, session: Session = Depends(user_db)):
    e = session.get(Expense, expense_id)
    if e:
        session.execute(delete(SpendRule).where(SpendRule.expense_id == e.id))
        session.delete(e)
        session.commit()
    return {"deleted": bool(e)}


# ---- Real spending, from bank files ----
class SpendChoice(BaseModel):
    merchant: Annotated[str, Field(min_length=1, max_length=64)]
    target: Literal["EXPENSE", "OTHER", "IGNORE"] | None = None  # empty: the app decides
    expense_id: int | None = None


class SpendUse(BaseModel):
    expense_ids: Annotated[list[int], Field(max_length=500)] = []
    other: bool = False


class PaidWhole(BaseModel):
    paid_whole: bool


@contextlib.contextmanager
def _spending_errors():
    try:
        yield
    except (spending.SpendingError, expenses.ExpenseError, ImportError_) as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/spending")
def get_spending(session: Session = Depends(user_db)):
    return spending.overview(session)


@app.post("/api/spending/import")
async def import_bank_file(file: UploadFile, session: Session = Depends(user_db)):
    """The bookings are stored, the file isn't: it holds more about someone's life than the app needs."""
    raw = await file.read()
    with _spending_errors():
        result = spending.store(session, bank.parse(raw))
    session.commit()
    return result


@app.put("/api/spending/merchant")
def choose_spending(body: SpendChoice, session: Session = Depends(user_db)):
    with _spending_errors():
        spending.choose(session, body.merchant, body.target, body.expense_id)
    session.commit()
    return spending.overview(session)


@app.put("/api/spending/expenses/{expense_id}")
def set_paid_whole(expense_id: int, body: PaidWhole, session: Session = Depends(user_db)):
    _expense(session, expense_id).paid_whole = body.paid_whole
    session.commit()
    return spending.overview(session)


@app.post("/api/spending/use")
def use_real_spending(body: SpendUse, session: Session = Depends(user_db)):
    with _spending_errors():
        changes = spending.use(session, body.expense_ids, body.other)
    session.commit()
    return {"changes": changes}


@app.delete("/api/spending/accounts/{account_id}")
def remove_bank_account(account_id: int, session: Session = Depends(user_db)):
    """All its bookings go, too. What the person chose for each merchant stays."""
    if account := session.get(BankAccount, account_id):
        spending.remove_account(session, account)
        session.commit()
    return {"deleted": bool(account)}


Cut = Annotated[float, Query(ge=0, le=1)]


@app.get("/api/stress")
def get_stress_test(need: Cut = 0, want: Cut = 0, fun: Cut = 0, drop: Cut = 0, invest: bool = True, session: Session = Depends(user_db)):
    """Cut the costs of a priority by a fraction, and let the portfolio fall once."""
    return portfolio.stress_test(session, {"Need": need, "Want": want, "Fun": fun}, drop, invest)


@app.get("/api/scenario")
def get_scenario(
    need: Cut = 0, want: Cut = 0, fun: Cut = 0, invest: bool = True, until_independent: bool = False, goal_year: int | None = None,
    expected_return: float | None = Query(None, ge=-0.5, le=1), inflation: float | None = Query(None, ge=-0.1, le=0.5),
    monthly_savings: float | None = Query(None, ge=0, le=10_000_000), volatility: float | None = Query(None, ge=0, le=1),
    shock: Cut = 0, tax_yearly: bool = False, session: Session = Depends(user_db),
):
    """The way to independence, step by step, with some costs cut and next to life as today."""
    return portfolio.scenario(session, {"Need": need, "Want": want, "Fun": fun}, goal_year, invest, until_independent, volatility, monthly_savings,
                              expected_return=expected_return, inflation=inflation, shock=shock, tax_yearly=tax_yearly)


class ReturnChoice(BaseModel):
    symbol: str
    years: int | None = None  # expect what the asset brought a year in this period
    rate: float | None = Field(None, allow_inf_nan=False)  # or this, a fraction; neither: the return in the settings


@app.get("/api/growth")
def get_growth(session: Session = Depends(user_db)):
    """What each asset brought a year over fixed periods, and what the projection expects of it."""
    return growth.overview(session)


@app.put("/api/growth")
def put_growth(choices: Annotated[list[ReturnChoice], Field(max_length=1000)], session: Session = Depends(user_db)):
    try:
        growth.choose(session, {c.symbol: (c.years, c.rate) for c in choices})
    except growth.Invalid as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    return growth.overview(session)


# After an update, a page must never run with scripts or styles that the browser (or a proxy such as Cloudflare) cached
# from the previous version. So pages link to /static/<file>?v=<hash of its content>. Under that address the content never
# changes and browsers may keep it; everything else must be revalidated.
NO_CACHE = {"Cache-Control": "no-cache"}
MENU = "<!--menu-->"  # where a page has it: the same menu, menu.html, on all pages
KEEP = {"Cache-Control": "public, max-age=31536000, immutable"}


def digest(name: str) -> str:
    return hashlib.sha256((STATIC / name).read_bytes()).hexdigest()[:10]


class RevalidatedStatic(StaticFiles):
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        asked = parse_qs(scope["query_string"].decode("latin-1")).get("v")
        response.headers.update(KEEP if asked and response.status_code in (200, 304) and asked == [digest(path)] else NO_CACHE)
        return response


def page(name: str, path: str = "") -> HTMLResponse:
    """A page with the menu, in which `path` is marked as the open page, and with links to this version of its files."""
    def versioned(m: re.Match) -> str:
        return f'"/static/{m[1]}?v={digest(m[1])}"'

    html = (STATIC / name).read_text("utf-8")
    if MENU in html:
        menu = (STATIC / "menu.html").read_text("utf-8")
        logo, links = menu.split("</a>", 1)  # the logo also links to a page, but is no entry of the menu
        html = html.replace(MENU, logo + "</a>" + links.replace(f'href="{path}"', f'href="{path}" aria-current="page"'))
    html = re.sub(r'"/static/([\w.-]+)"', versioned, html)
    return HTMLResponse(html, headers=NO_CACHE)


app.mount("/static", RevalidatedStatic(directory=STATIC), name="static")


@app.get("/login")
def login_page():
    return page("login.html")


def own_page(name: str):
    """Sends a page to people who are signed in, and everyone else to the sign-in page."""
    def show(request: Request):
        if not request.session.get("uid"):
            return RedirectResponse("/login", status_code=303)
        return page(name, request.url.path)
    return show


for path, name in {"/settings": "settings.html", "/accounts": "accounts.html", "/charts": "charts.html"}.items():
    app.get(path)(own_page(name))
for path in ("/", "/performance", "/expenses", "/projection", "/tax-return", "/transactions"):
    app.get(path)(own_page("index.html"))


@app.get("/past")
@app.get("/future")
@app.get("/prices")
@app.get("/report")
def renamed(request: Request):
    """Bookmarks from before the pages had their present names."""
    return RedirectResponse({"/past": "/performance", "/future": "/projection", "/prices": "/charts", "/report": "/performance"}[request.url.path], status_code=308)
