"""Which source may set the price of an asset.

By default (no feed chosen) every source may, and the newest price wins. If the user chose a feed for an asset, only that one
sets its price, and a second one as a backup once the price is more than a day older than what the backup has.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta

from app.models import Asset

KRAKEN, XETRA, LS, BITPANDA, MANUAL = "KRAKEN", "XETRA", "LS", "BITPANDA", "MANUAL"
PLAN = "PLAN"  # worked out from a schedule, see app.things. Not a feed that can be chosen
BACKUP_AFTER = timedelta(days=1)


def known_since(asset: Asset) -> datetime:
    """The time that the asset's price is from. Of a trade only the day is known: any quote of that day counts as newer."""
    if asset.price_at:
        return asset.price_at
    return datetime.combine(asset.price_date, time.min) if asset.price_date else datetime.min


def must_be_after(asset: Asset, source: str) -> datetime | None:
    """How new a price from `source` must be to replace the asset's price. None if the source isn't to set it at all."""
    known = known_since(asset)
    if not asset.price_feed:
        return known
    if source == asset.price_feed:
        # A price of the backup gives way even if it is a bit newer. Otherwise a feed with rare or late prices would never get its turn back.
        return known - BACKUP_AFTER if asset.price_at and asset.price_source == asset.backup_feed else known
    if source == asset.backup_feed:
        return known + BACKUP_AFTER
    return None


def may_set(asset: Asset, source: str, at: datetime) -> bool:
    after = must_be_after(asset, source)
    return after is not None and at > after


def set_price(asset: Asset, price_eur: float, at: datetime, source: str) -> None:
    asset.price_eur, asset.price_at, asset.price_date, asset.price_source = price_eur, at, at.date(), source
