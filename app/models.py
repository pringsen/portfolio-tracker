"""Data model, mirroring the tabs of the original 'Assets PNL' sheet."""
from datetime import date, datetime, timezone
from enum import Enum

from sqlalchemy import Date, DateTime, Float, ForeignKey, Integer, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, declared_attr, mapped_column, relationship

from app.db import Base


class AssetClass(str, Enum):
    STOCKS = "STOCKS"
    METALS = "METALS"
    CRYPTO = "CRYPTO"
    CASH = "CASH"
    FIXED = "FIXED ASSET"


class TxType(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    DIVIDEND = "DIVIDEND"
    INTEREST = "INTEREST"
    DEPOSIT = "DEPOSIT"
    WITHDRAWAL = "WITHDRAWAL"
    FEE = "FEE"
    TAX = "TAX"
    REBOOKING = "REBOOKING"  # a tax lot booked out (quantity < 0) or in again at another cost; units held don't change


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(Base):
    """A person who signs in with Google. Every other table belongs to exactly one user."""

    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    google_sub: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)  # Google's stable user id
    email: Mapped[str | None] = mapped_column(String(254), nullable=True)
    name: Mapped[str] = mapped_column(String(128), default="")
    picture: Mapped[str] = mapped_column(String(512), default="")
    is_owner: Mapped[bool] = mapped_column(default=False)  # owns the data from before sign-in existed, may use BITPANDA_API_KEY
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_login: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class UserOwned:
    """Mixin for per-user rows. Queries are filtered and new rows are stamped automatically, see app.db."""

    @declared_attr
    def user_id(cls) -> Mapped[int]:
        return mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)


class Broker(UserOwned, Base):
    __tablename__ = "brokers"
    __table_args__ = (UniqueConstraint("user_id", "name", name="uq_broker_user_name"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(32), default="csv")  # csv | api | manual
    withholds_kest: Mapped[bool] = mapped_column(default=True)  # Austrian "steuereinfach" broker
    last_import: Mapped[date | None] = mapped_column(Date, nullable=True)
    # Cash account: what a statement said at the end of a day; bookings after it are added. See app.portfolio.cash
    cash_eur: Mapped[float | None] = mapped_column(Float, nullable=True)
    cash_on: Mapped[date | None] = mapped_column(Date, nullable=True)


class Asset(UserOwned, Base):
    __tablename__ = "assets"
    __table_args__ = (UniqueConstraint("user_id", "symbol", name="uq_asset_user_symbol"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32))  # ISIN or ticker
    name: Mapped[str] = mapped_column(String(128), default="")
    asset_class: Mapped[str] = mapped_column(String(16), default=AssetClass.STOCKS.value)
    price_source: Mapped[str] = mapped_column(String(16), default="MANUAL")  # where price_eur is from: MANUAL | TRADE | BITPANDA | KRAKEN | XETRA | LS | PLAN (a schedule, see Thing)
    price_ticker: Mapped[str] = mapped_column(String(32), default="")  # Lang & Schwarz' number for the asset, if that is a feed of it; gold coins: see prices.Gold
    price_feed: Mapped[str] = mapped_column(String(16), default="", server_default="")  # the feed the user chose, see app.price_choice; empty: any
    backup_feed: Mapped[str] = mapped_column(String(16), default="", server_default="")
    price_eur: Mapped[float] = mapped_column(Float, default=0.0)
    price_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    price_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # UTC; empty if only the day is known
    expected_return: Mapped[float] = mapped_column(Float, default=0.0)  # not used; databases of earlier versions require a value
    # What the user set for the asset, see app.asset_settings
    own_class: Mapped[str] = mapped_column(String(16), default="", server_default="")  # shown instead of asset_class, which feeds and syncs rely on
    own_return: Mapped[float | None] = mapped_column(Float, nullable=True)  # expected per year; empty: as in the settings
    return_years: Mapped[int | None] = mapped_column(Integer, nullable=True)  # expect what it brought in this many years instead, see app.growth
    tax_kind: Mapped[str] = mapped_column(String(16), default="", server_default="")  # SHARE | FUND | DERIVATIVE; empty: guessed, see app.tax_return
    part_of: Mapped[str] = mapped_column(String(32), default="", server_default="")  # symbol of the asset it is shown under

    @property
    def shown_class(self) -> str:
        return self.own_class or self.asset_class


class Thing(UserOwned, Base):
    """What the user entered about something owned outside of any broker, see app.things. Its price is in the asset."""

    __tablename__ = "things"
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(8))  # GOLD (coins of one ounce) | WEAR (loses value on a schedule)
    in_plan: Mapped[bool] = mapped_column(default=True)  # whether the freedom plan may count on it
    cut: Mapped[float] = mapped_column(Float, default=0.0)  # GOLD: how much less than the gold price a dealer pays, as a fraction
    # WEAR: the same amount each year (LINE), a share of what is left (REST), or down to a value by a day (DATE)
    method: Mapped[str] = mapped_column(String(8), default="")
    start_eur: Mapped[float] = mapped_column(Float, default=0.0)
    start_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    rate: Mapped[float] = mapped_column(Float, default=0.0)  # per year; LINE: of the value at the start
    end_eur: Mapped[float | None] = mapped_column(Float, nullable=True)  # DATE
    end_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    fixed_eur: Mapped[float | None] = mapped_column(Float, nullable=True)  # what it was really worth on fixed_on, if the user corrected it
    fixed_on: Mapped[date | None] = mapped_column(Date, nullable=True)


class PriceDay(UserOwned, Base):
    """What an asset cost at the end of a day, see app.price_history. Kept when the asset is sold."""

    __tablename__ = "price_days"
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"), primary_key=True)
    date: Mapped[date] = mapped_column(Date, primary_key=True)
    price_eur: Mapped[float] = mapped_column(Float)
    source: Mapped[str] = mapped_column(String(16))  # a price_source of Asset, KRAKEN_DAY or LS_DAY (closing price) or IMPORT (a file)


class Candle(UserOwned, Base):
    """First, highest, lowest and last price of an hour, a day or a week, for the Charts page, see app.charts."""

    __tablename__ = "candles"
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"), primary_key=True)
    step: Mapped[str] = mapped_column(String(1), primary_key=True)  # H | D | W
    start: Mapped[datetime] = mapped_column(DateTime, primary_key=True)  # UTC; of a day or week: midnight
    open: Mapped[float] = mapped_column(Float)
    high: Mapped[float] = mapped_column(Float)
    low: Mapped[float] = mapped_column(Float)
    close: Mapped[float] = mapped_column(Float)
    volume: Mapped[float | None] = mapped_column(Float, nullable=True)  # units traded there
    source: Mapped[str] = mapped_column(String(16))  # KRAKEN | LS | IMPORT


class Drawing(UserOwned, Base):
    """Something the user drew into the chart of an asset."""

    __tablename__ = "drawings"
    id: Mapped[int] = mapped_column(primary_key=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(8))  # LEVEL (one price) | TREND | MEASURE (between two points)
    from_time: Mapped[int] = mapped_column(Integer)  # seconds since 1970
    from_price: Mapped[float] = mapped_column(Float)
    to_time: Mapped[int | None] = mapped_column(Integer, nullable=True)
    to_price: Mapped[float | None] = mapped_column(Float, nullable=True)


class Transaction(UserOwned, Base):
    __tablename__ = "transactions"
    __table_args__ = (UniqueConstraint("broker_id", "external_id", name="uq_tx_external"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    broker_id: Mapped[int] = mapped_column(ForeignKey("brokers.id"))
    asset_id: Mapped[int | None] = mapped_column(ForeignKey("assets.id"), nullable=True)
    date: Mapped[date] = mapped_column(Date)
    type: Mapped[str] = mapped_column(String(16))
    quantity: Mapped[float] = mapped_column(Float, default=0.0)
    amount_eur: Mapped[float] = mapped_column(Float, default=0.0)  # cash effect, signed (+ inflow to account)
    fee_eur: Mapped[float] = mapped_column(Float, default=0.0)
    tax_withheld_eur: Mapped[float] = mapped_column(Float, default=0.0)
    foreign_tax_eur: Mapped[float] = mapped_column(Float, default=0.0)
    realized_pnl_eur: Mapped[float | None] = mapped_column(Float, nullable=True)  # for SELL, if known
    external_id: Mapped[str] = mapped_column(String(128))  # dedupe key from the broker file
    cost_eur: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")  # REBOOKING: signed change of cost; BUY: see app.wallets
    order_ref: Mapped[str | None] = mapped_column(String(32), nullable=True)  # the broker's order number
    # fee and tax were split by app.settlement from one combined amount
    tax_estimated: Mapped[bool] = mapped_column(default=False, server_default="0")
    # Edits by hand, see app.transactions
    imported: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON: what each edited field was before; empty: never edited
    origin_broker_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # the broker it was imported for, if it was moved to another
    broker: Mapped[Broker] = relationship()
    asset: Mapped[Asset | None] = relationship()


class DeletedTransaction(UserOwned, Base):
    """A transaction the user deleted. Keeps imports from bringing it back, and lets the user do so. See app.transactions."""

    __tablename__ = "deleted_transactions"
    id: Mapped[int] = mapped_column(primary_key=True)
    broker_id: Mapped[int] = mapped_column(ForeignKey("brokers.id"), index=True)  # the one it was imported for
    external_id: Mapped[str] = mapped_column(String(128))
    booking_external_id: Mapped[str | None] = mapped_column(String(128), nullable=True)  # of the OrderSettlement that went with it
    date: Mapped[date] = mapped_column(Date)
    data: Mapped[str] = mapped_column(Text)  # JSON: everything needed to bring it back


class Wallet(UserOwned, Base):
    """A Bitcoin or Ethereum wallet that is read from the blockchain, see app.wallets. Public data only, never a private key."""

    __tablename__ = "wallets"
    __table_args__ = (UniqueConstraint("user_id", "chain", "address", name="uq_wallet_user_address"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    broker_id: Mapped[int] = mapped_column(ForeignKey("brokers.id"), unique=True)
    chain: Mapped[str] = mapped_column(String(16))  # a key of wallets.CHAINS
    address: Mapped[str] = mapped_column(String(128))  # address or extended public key
    cursor: Mapped[str] = mapped_column(Text, default="{}")  # JSON: how far the chain was read
    problem: Mapped[str] = mapped_column(String(256), default="")  # why the last sync failed, empty if it worked
    differs: Mapped[bool] = mapped_column(default=False)  # the balance on the chain is not what the transactions add up to
    last_sync: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    broker: Mapped[Broker] = relationship()


class CoinOrigin(UserOwned, Base):
    """Where coins that arrived in a wallet had been before: one payment that funded the arriving transaction.

    Read once from the blockchain, see app.wallets. An arrival that can't be traced has one row without a quantity.
    """

    __tablename__ = "coin_origins"
    id: Mapped[int] = mapped_column(primary_key=True)
    transaction_id: Mapped[int] = mapped_column(ForeignKey("transactions.id", ondelete="CASCADE"), index=True)
    date: Mapped[date] = mapped_column(Date)
    quantity: Mapped[float] = mapped_column(Float, default=0.0)
    ref: Mapped[str] = mapped_column(String(80), default="")  # txid:n of that payment


class CoinNote(UserOwned, Base):
    """What the user knows about coins that left or arrived and that no data shows, see app.tax_cost."""

    __tablename__ = "coin_notes"
    transaction_id: Mapped[int] = mapped_column(ForeignKey("transactions.id", ondelete="CASCADE"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(8))  # coins that left: LOST or SENT; coins that arrived: COST
    to_id: Mapped[int | None] = mapped_column(ForeignKey("transactions.id", ondelete="CASCADE"), nullable=True)  # SENT: the BUY they arrived with
    cost_eur: Mapped[float] = mapped_column(Float, default=0.0)  # COST: what they were bought for
    bought: Mapped[date | None] = mapped_column(Date, nullable=True)  # COST: when
    text: Mapped[str] = mapped_column(String(256), default="")


class TaxYear(UserOwned, Base):
    """What the user answered about the tax return of a year, and whether it was filed. See app.tax_return."""

    __tablename__ = "tax_years"
    __table_args__ = (UniqueConstraint("user_id", "year", name="uq_tax_year"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    year: Mapped[int] = mapped_column(Integer)
    sold_elsewhere: Mapped[bool | None] = mapped_column(nullable=True)  # empty: not answered
    family_allowance: Mapped[bool | None] = mapped_column(nullable=True)
    filed_on: Mapped[date | None] = mapped_column(Date, nullable=True)


class TaxReport(UserOwned, Base):
    """Figures for the tax return that the user entered for a broker and year."""

    __tablename__ = "tax_reports"
    __table_args__ = (UniqueConstraint("broker_id", "year", name="uq_tax_report"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    broker_id: Mapped[int] = mapped_column(ForeignKey("brokers.id"))
    year: Mapped[int] = mapped_column(Integer)
    figures: Mapped[str] = mapped_column(Text)  # JSON: field of the form -> amount
    complete: Mapped[bool] = mapped_column(default=True)  # the broker's tax report; otherwise single figures
    updated_on: Mapped[date] = mapped_column(Date)


class Document(UserOwned, Base):
    """An original file: one that was imported, or one the user added as evidence. See app.documents."""

    __tablename__ = "documents"
    __table_args__ = (UniqueConstraint("user_id", "sha256", name="uq_document_file"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    broker_id: Mapped[int | None] = mapped_column(ForeignKey("brokers.id"), nullable=True)
    kind: Mapped[str] = mapped_column(String(16))  # documents.IMPORT or a key of documents.KINDS
    name: Mapped[str] = mapped_column(String(200))
    first_year: Mapped[int | None] = mapped_column(Integer, nullable=True)  # the years it covers; empty: not about certain years
    last_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    added_on: Mapped[date] = mapped_column(Date)
    content: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)  # unchanged; only loaded to download it


class OrderSettlement(UserOwned, Base):
    """What an order moved on the cash account. Not a transaction: the trade already is one. See app.settlement."""

    __tablename__ = "order_settlements"
    __table_args__ = (UniqueConstraint("broker_id", "external_id", name="uq_settlement_external"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    broker_id: Mapped[int] = mapped_column(ForeignKey("brokers.id"))
    order_ref: Mapped[str] = mapped_column(String(32))
    symbol: Mapped[str] = mapped_column(String(32), default="")
    date: Mapped[date] = mapped_column(Date)
    amount_eur: Mapped[float] = mapped_column(Float)  # after fee and tax
    external_id: Mapped[str] = mapped_column(String(128))


class Snapshot(Base):
    """Daily total portfolio value, for charts and monthly returns."""

    __tablename__ = "snapshots"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    date: Mapped[date] = mapped_column(Date, primary_key=True)
    value_eur: Mapped[float] = mapped_column(Float)
    net_invested_eur: Mapped[float] = mapped_column(Float, default=0.0)


class Expense(UserOwned, Base):
    """A living cost. What it costs, and since when, is in its values. See app.expenses."""

    __tablename__ = "expenses"
    id: Mapped[int] = mapped_column(primary_key=True)
    position: Mapped[str] = mapped_column(String(64))
    category: Mapped[str] = mapped_column(String(32))
    share: Mapped[float] = mapped_column(Float, default=1.0)  # your part, 0..1
    stage: Mapped[str] = mapped_column(String(16), default="Need")  # Need | Want | Fun
    paid_whole: Mapped[bool] = mapped_column(default=True, server_default="1")  # the bank account pays the whole amount, not only your part
    values: Mapped[list["ExpenseValue"]] = relationship(order_by="ExpenseValue.start_on", cascade="all, delete-orphan")


class ExpenseValue(UserOwned, Base):
    """What an expense costs from a month on. 0: it ended."""

    __tablename__ = "expense_values"
    __table_args__ = (UniqueConstraint("expense_id", "start_on", name="uq_expense_month"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    expense_id: Mapped[int] = mapped_column(ForeignKey("expenses.id", ondelete="CASCADE"), index=True)
    start_on: Mapped[date] = mapped_column(Date)  # the first day of a month
    cost_eur: Mapped[float] = mapped_column(Float)  # the whole amount, not only your part
    frequency: Mapped[str] = mapped_column(String(1), default="M")  # M | Q | H | Y
    reason: Mapped[str] = mapped_column(String(8), default="PRICE")  # why it changed: PRICE | CHOICE | BANK


class BankAccount(UserOwned, Base):
    """An account whose bookings show what is really spent, and the time its files cover. See app.spending."""

    __tablename__ = "bank_accounts"
    __table_args__ = (UniqueConstraint("user_id", "bank", "iban", name="uq_bank_account"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    bank: Mapped[str] = mapped_column(String(32))
    iban: Mapped[str] = mapped_column(String(34), default="")  # empty: the file doesn't say
    first_on: Mapped[date] = mapped_column(Date)
    last_on: Mapped[date] = mapped_column(Date)


class BankBooking(UserOwned, Base):
    """A booking on such an account. The file itself isn't stored."""

    __tablename__ = "bank_bookings"
    __table_args__ = (UniqueConstraint("account_id", "external_id", name="uq_bank_booking"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("bank_accounts.id", ondelete="CASCADE"), index=True)
    external_id: Mapped[str] = mapped_column(String(64))
    date: Mapped[date] = mapped_column(Date)
    amount_eur: Mapped[float] = mapped_column(Float)  # money out is negative
    partner: Mapped[str] = mapped_column(String(140), default="")
    iban: Mapped[str] = mapped_column(String(34), default="")
    text: Mapped[str] = mapped_column(String(200), default="")
    mcc: Mapped[str] = mapped_column(String(4), default="")  # merchant category code
    merchant: Mapped[str] = mapped_column(String(64), index=True)  # who was paid, the same for all branches of a shop


class SpendRule(UserOwned, Base):
    """Where the person wants the bookings of a merchant."""

    __tablename__ = "spend_rules"
    __table_args__ = (UniqueConstraint("user_id", "merchant", name="uq_spend_rule"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    merchant: Mapped[str] = mapped_column(String(64))
    target: Mapped[str] = mapped_column(String(8))  # EXPENSE | OTHER | IGNORE
    expense_id: Mapped[int | None] = mapped_column(ForeignKey("expenses.id", ondelete="CASCADE"), nullable=True)


class Setting(Base):
    __tablename__ = "settings"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(256))


class McpClient(Base):
    """An app (Claude) that registered itself to connect over MCP. Not tied to a user until one approves it."""

    __tablename__ = "mcp_clients"
    client_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    data: Mapped[str] = mapped_column(Text)  # the registration, as JSON
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class McpConnection(UserOwned, Base):
    """A user's approval for one MCP client, with the hashes of its current tokens."""

    __tablename__ = "mcp_connections"
    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[str] = mapped_column(ForeignKey("mcp_clients.client_id"))
    name: Mapped[str] = mapped_column(String(64))
    access_hash: Mapped[str] = mapped_column(String(64), unique=True)
    access_expires: Mapped[datetime] = mapped_column(DateTime)
    refresh_hash: Mapped[str] = mapped_column(String(64), unique=True)
    refresh_expires: Mapped[datetime] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_used: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


# Tables whose rows belong to one user: filtered by user in every query (see app.db.scoped_to)
USER_OWNED = (Broker, Asset, Thing, PriceDay, Candle, Drawing, Transaction, DeletedTransaction, Wallet, CoinOrigin, CoinNote, TaxYear, TaxReport, Document, OrderSettlement, Snapshot, Expense, ExpenseValue, BankAccount, BankBooking, SpendRule,
              Setting, McpConnection)

DEFAULT_SETTINGS = {
    "inflation": "0.0333",  # Austria CPI assumption
    "expected_return": "0.10",
    "cash_return": "0",  # of cash accounts and stablecoins
    "tax_on_yield": "0.257",
    "kest_rate": "0.275",
    "birth_year": "1984",
    "pension_start_year": "2044",
    "pension_monthly_net": "2746.35",
    "monthly_savings": "0",
    "risk_free_rate": "0.02",  # for the Sharpe ratio
}
