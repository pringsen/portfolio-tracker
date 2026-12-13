"""Data model, mirroring the tabs of the original 'Assets PNL' sheet."""
from datetime import date
from enum import Enum

from sqlalchemy import Date, Float, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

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


class Broker(Base):
    __tablename__ = "brokers"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    source: Mapped[str] = mapped_column(String(32), default="csv")  # csv | api | manual
    withholds_kest: Mapped[bool] = mapped_column(default=True)  # Austrian "steuereinfach" broker
    last_import: Mapped[date | None] = mapped_column(Date, nullable=True)


class Asset(Base):
    __tablename__ = "assets"
    id: Mapped[int] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), unique=True)  # ISIN or ticker
    name: Mapped[str] = mapped_column(String(128), default="")
    asset_class: Mapped[str] = mapped_column(String(16), default=AssetClass.STOCKS.value)
    price_source: Mapped[str] = mapped_column(String(16), default="MANUAL")  # MANUAL | YAHOO | LS
    price_ticker: Mapped[str] = mapped_column(String(32), default="")
    price_eur: Mapped[float] = mapped_column(Float, default=0.0)
    price_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    expected_return: Mapped[float] = mapped_column(Float, default=0.0)  # p.a., used for projections


class Transaction(Base):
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
    broker: Mapped[Broker] = relationship()
    asset: Mapped[Asset | None] = relationship()


class Snapshot(Base):
    """Daily total portfolio value, for charts and monthly returns."""

    __tablename__ = "snapshots"
    date: Mapped[date] = mapped_column(Date, primary_key=True)
    value_eur: Mapped[float] = mapped_column(Float)
    net_invested_eur: Mapped[float] = mapped_column(Float, default=0.0)


class Expense(Base):
    __tablename__ = "expenses"
    id: Mapped[int] = mapped_column(primary_key=True)
    position: Mapped[str] = mapped_column(String(64))
    category: Mapped[str] = mapped_column(String(32))
    cost_eur: Mapped[float] = mapped_column(Float)
    frequency: Mapped[str] = mapped_column(String(1), default="M")  # M | Y
    share: Mapped[float] = mapped_column(Float, default=1.0)  # your part, 0..1
    stage: Mapped[str] = mapped_column(String(16), default="Need")  # Need | Want | Nice to have

    @property
    def monthly_share_eur(self) -> float:
        monthly = self.cost_eur if self.frequency == "M" else self.cost_eur / 12
        return monthly * self.share


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(256))


DEFAULT_SETTINGS = {
    "inflation": "0.0333",  # Austria CPI assumption
    "expected_return": "0.10",
    "tax_on_yield": "0.257",
    "kest_rate": "0.275",
    "birth_year": "1984",
    "pension_start_year": "2044",
    "pension_monthly_net": "2746.35",
    "monthly_savings": "0",
}
