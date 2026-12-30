"""What the user can set for an asset, apart from its price feed (see app.price_offers)."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import portfolio
from app.models import Asset, AssetClass, PriceDay, Thing


class Invalid(ValueError):
    """A value that can't be saved."""


def _held(session: Session) -> set[str]:
    return {h["symbol"] for h in portfolio.holdings(session)}


def read(session: Session, asset: Asset) -> dict:
    days = list(session.scalars(select(PriceDay.date).where(PriceDay.asset_id == asset.id).order_by(PriceDay.date)))
    members = list(session.scalars(select(Asset).where(Asset.part_of == asset.symbol)))
    held = _held(session)
    others = session.scalars(select(Asset).where(Asset.symbol.in_(held), Asset.id != asset.id, Asset.part_of == "",
                                                Asset.id.not_in(select(Thing.asset_id))))
    choices = {a.symbol: a.name or a.symbol for a in others}
    if asset.part_of:  # also if that one was sold since
        lead = session.scalar(select(Asset).where(Asset.symbol == asset.part_of))
        choices.setdefault(asset.part_of, (lead.name if lead else "") or asset.part_of)
    return {
        "symbol": asset.symbol,
        "name": asset.name or asset.symbol,
        "asset_class": asset.shown_class,
        "classes": [c.value for c in AssetClass],
        "part_of": asset.part_of,
        "part_of_choices": [] if members else [{"symbol": s, "name": n} for s, n in sorted(choices.items(), key=lambda c: c[1].lower())],
        "members": [{"symbol": m.symbol, "name": m.name or m.symbol} for m in members],
        "expected_return": asset.own_return,
        "return_years": asset.return_years,
        "general_return": portfolio.general_return(portfolio.settings(session), asset),
        "price_feed": asset.price_feed,
        "backup_feed": asset.backup_feed,
        "price_source": asset.price_source,
        "prices_since": days[0].isoformat() if days else None,
        "price_days": len(days),
    }


def save(session: Session, asset: Asset, name: str, asset_class: str, part_of: str, expected_return: float | None) -> None:
    """Checks everything first. Doesn't commit."""
    name = " ".join(name.split())
    if not 0 < len(name) <= 128:
        raise Invalid("Enter a name of up to 128 characters.")
    if asset_class not in {c.value for c in AssetClass}:
        raise Invalid("Unknown asset class.")
    if expected_return is not None and not -0.5 <= expected_return <= 1:
        raise Invalid("The expected return must be between -50% and 100%.")
    if part_of and part_of != asset.part_of:
        lead = session.scalar(select(Asset).where(Asset.symbol == part_of))
        if lead is None or lead.id == asset.id:
            raise Invalid("Choose another asset to show it under.")
        if session.get(Thing, lead.id) or session.get(Thing, asset.id):
            raise Invalid("Things you own are always shown on their own.")
        if lead.part_of:
            raise Invalid(f"{lead.name or lead.symbol} is itself shown under another asset.")
        if session.scalar(select(Asset.id).where(Asset.part_of == asset.symbol).limit(1)):
            raise Invalid("Other assets are shown under this one. Move them first.")
    asset.name, asset.part_of, asset.own_return = name, part_of, expected_return
    if expected_return is not None:
        asset.return_years = None  # a number replaces the period chosen for the projection, see app.growth
    asset.own_class = "" if asset_class == asset.asset_class else asset_class
