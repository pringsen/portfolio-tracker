"""Choosing the price feed of an asset: what each feed has for it, and saving the choice."""
from __future__ import annotations

import math
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import price_choice, price_history, prices
from app.models import Asset, PriceDay, Thing, utcnow
from app.price_choice import BITPANDA, KRAKEN, LS, MANUAL, XETRA


class CannotUse(ValueError):
    """The chosen feed can't price this asset."""


# Shared by all requests, so that Kraken's list of pairs isn't read each time
kraken = prices.Kraken()
lang_schwarz = prices.LangSchwarz()


def _at(at: datetime) -> str:
    return at.isoformat(timespec="seconds") + "Z"


def _instrument(i: prices.Instrument) -> dict:
    return {"id": i.id, "name": i.name, "isin": i.isin, "wkn": i.wkn, "kind": i.kind}


def _chart(c: prices.Chart) -> dict:
    return {"instrument": _instrument(c.instrument), "price_eur": c.quote.price_eur, "price_at": _at(c.quote.at), "days": len(c.days),
            "since": min(c.days).isoformat() if c.days else None}


def search(text: str) -> list[dict]:
    return [_instrument(i) for i in lang_schwarz.search(text)[:20]]


def chart(instrument: str) -> dict | None:
    c = lang_schwarz.chart(instrument)
    return _chart(c) if c else None


def _seen(session: Session, asset: Asset, source: str) -> dict | None:
    """The last price that the app got from a source it can't ask at once."""
    if asset.price_source == source:
        return {"price_eur": asset.price_eur, "price_at": _at(asset.price_at) if asset.price_at else None,
                "price_date": asset.price_date.isoformat() if asset.price_date else None}
    row = session.scalar(select(PriceDay).where(PriceDay.asset_id == asset.id, PriceDay.source == source).order_by(PriceDay.date.desc()).limit(1))
    return {"price_eur": row.price_eur, "price_at": None, "price_date": row.date.isoformat()} if row else None


def _kraken_quote(asset: Asset) -> prices.Quote | None:
    return kraken.fetch({asset.symbol: datetime.min}).get(asset.symbol)


def _why_not(session: Session, asset: Asset, feed: str) -> str | None:
    """Why a feed can never have a price for the asset, as far as that is known without asking it."""
    if feed == KRAKEN and not kraken.covers(asset):
        return "Coins only"
    if feed == XETRA and not prices.ISIN.fullmatch(asset.symbol):
        return "Stocks and ETFs only"
    if feed == BITPANDA and not _seen(session, asset, BITPANDA):
        return "Only what you hold there"
    return None


def offers(session: Session, asset: Asset, live: bool = True) -> dict:
    """What each feed has for the asset. `live` is whether the app may ask the feeds at all."""
    out, missing = [], []

    def add(feed: str, more: dict | None) -> None:
        out.append({"feed": feed, "price_eur": None, "price_at": None, "price_date": None, **(more or {})})

    for feed in (LS, KRAKEN, XETRA, BITPANDA):
        why = _why_not(session, asset, feed)
        if not why and not live and feed != BITPANDA:
            why = "Live prices are turned off on the server"
        if why:
            missing.append({"feed": feed, "why": why})
        elif feed == LS:
            try:
                instrument = asset.price_ticker
                if not instrument and prices.ISIN.fullmatch(asset.symbol):
                    instrument = next((i.id for i in lang_schwarz.search(asset.symbol) if i.isin == asset.symbol), "")
                add(LS, chart(instrument) if instrument else None)
            except prices.FeedError as exc:
                add(LS, {"problem": str(exc)})
        elif feed == KRAKEN:
            try:
                quote = _kraken_quote(asset)
            except prices.FeedError as exc:
                missing.append({"feed": KRAKEN, "why": str(exc)})
                continue
            if quote:
                add(KRAKEN, {"price_eur": quote.price_eur, "price_at": _at(quote.at)})
            else:
                missing.append({"feed": KRAKEN, "why": "Doesn't trade it in EUR"})
        else:
            add(feed, _seen(session, asset, feed))
    add(MANUAL, {"price_eur": asset.price_eur, "price_at": _at(asset.price_at) if asset.price_at else None,
                 "price_date": asset.price_date.isoformat() if asset.price_date else None})
    return {"symbol": asset.symbol, "name": asset.name or asset.symbol, "feed": asset.price_feed, "backup": asset.backup_feed,
            "price_eur": asset.price_eur, "price_source": asset.price_source, "offers": out, "missing": missing}


def choose(session: Session, asset: Asset, feed: str, backup: str = "", instrument: str = "", price_eur: float | None = None,
           force: bool = False) -> None:
    """Save which feed sets the asset's price, and take over the price it has now. Doesn't commit.

    Raises CannotUse, prices.FeedError if the feed doesn't answer, or price_history.WrongAsset if an instrument of Lang & Schwarz
    has another ISIN and prices far from those the app knows (not with `force`).
    """
    if session.get(Thing, asset.id):
        raise CannotUse("The value of this comes from what you entered under Things you own.")
    if feed == MANUAL:
        backup = ""
        if price_eur is None or not math.isfinite(price_eur) or price_eur <= 0:
            raise CannotUse("Enter a price above 0.")
    if backup == feed:
        raise CannotUse("The backup must be another feed.")
    for f in filter(None, (feed, backup)):
        if f != MANUAL and (why := _why_not(session, asset, f)):
            raise CannotUse(f"This feed has no price for {asset.name or asset.symbol}: {why}.")

    # Ask first and write later, so that the database isn't locked while a feed takes its time
    quote = found = None
    if feed == KRAKEN and not (quote := _kraken_quote(asset)):
        raise CannotUse(f"Kraken doesn't trade {asset.symbol} in EUR.")
    if LS in (feed, backup):
        if not instrument:
            raise CannotUse("Choose an instrument of Lang & Schwarz.")
        if not (found := lang_schwarz.chart(instrument)):
            raise CannotUse("Lang & Schwarz has no price for this instrument.")
        if feed == LS:
            quote = found.quote
    if found:
        if not force and found.instrument.isin != asset.symbol:
            price_history.check_same_asset(session, asset, found.days, "Lang & Schwarz")
            if asset.price_eur > 0 and not 0.5 <= found.quote.price_eur / asset.price_eur <= 2:
                raise price_history.WrongAsset(f"Lang & Schwarz has a price of €{found.quote.price_eur:,.6g}, but {asset.name or asset.symbol} "
                                               f"was last at €{asset.price_eur:,.6g}. Is this the right instrument?")
        if instrument != asset.price_ticker:
            price_history.remove_lang_schwarz(session, asset)  # those of the instrument it had before
        asset.price_ticker = instrument
    asset.price_feed, asset.backup_feed = feed, backup
    if feed == LS:
        price_history.fill(session, asset, found.days, price_history.LS_DAY, replace=True)
    if feed == MANUAL:
        quote = prices.Quote(price_eur, utcnow())
    if quote:
        price_choice.set_price(asset, quote.price_eur, quote.at, feed)
        price_history.note(session, asset)
