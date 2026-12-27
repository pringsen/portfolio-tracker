"""The brokers a user has connected, as shown under Settings → Integrations.

Bitpanda is connected through its API: the integration is the saved key (or the owner's BITPANDA_API_KEY).
Trade Republic and Flatex have no API for private customers, so they are fed with their official CSV exports: the
integration is an on/off setting. Without that setting, a broker that already has imported transactions counts as on.
Bitcoin and Ethereum wallets are read from the blockchain. One can add several, so each is an entry of its own, see
app.wallets.
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import bitpanda_api, documents, portfolio, settlement, wallets
from app.importers import flatex, trade_republic
from app.models import Broker, Transaction


@dataclass(frozen=True)
class Provider:
    name: str  # also the broker name that imports use
    formats: tuple[str, ...] = ()  # file formats it accepts (see importers.parse_file); none: connected by API key


PROVIDERS = {
    "bitpanda": Provider(bitpanda_api.BROKER),
    "trade-republic": Provider(trade_republic.BROKER, ("trade-republic",)),
    "flatex": Provider(flatex.BROKER, ("flatex-depot", "flatex-konto")),
}


def _setting_key(provider: str) -> str:
    return f"integration_{provider}"  # "on" | "off"


def _broker(session: Session, provider: str) -> Broker | None:
    return session.scalar(select(Broker).where(func.lower(Broker.name) == PROVIDERS[provider].name.lower()))


def _transactions(session: Session, broker: Broker | None) -> int:
    if broker is None:
        return 0
    return session.scalar(select(func.count()).select_from(Transaction).where(Transaction.broker_id == broker.id))


def _bitpanda(session: Session, cfg: dict[str, str]) -> dict | None:
    key = bitpanda_api.api_key(session)
    if not key:
        return None
    state = cfg.get(bitpanda_api.STATE_SETTING, "")
    problem = state.removeprefix("error: ") if state.startswith("error: ") else ""
    return {
        "status": "error" if problem else "active" if state == "ok" else "unchecked",
        "problem": problem,
        "own_key": bool(cfg.get(bitpanda_api.KEY_SETTING)),
        "key_hint": key[-4:] if len(key) >= 16 else "",
        "last_sync": cfg.get(bitpanda_api.LAST_SYNC_KEY),
        "mismatches": [s for s in cfg.get(bitpanda_api.MISMATCH_SETTING, "").split(",") if s],
    }


def listing(session: Session) -> dict:
    """All providers one can add, and the integrations that are there."""
    cfg = portfolio.settings(session)
    rows = []
    for pid, p in PROVIDERS.items():
        broker = _broker(session, pid)
        count = _transactions(session, broker)
        if pid == "bitpanda":
            row = _bitpanda(session, cfg)
        else:
            on = cfg.get(_setting_key(pid), "on" if count else "off") == "on"
            row = {"status": "active" if count else "empty"} if on else None
            if row and broker:
                row["warnings"] = settlement.warnings(session, broker.id)
        if row is not None:
            rows.append({"id": pid, "name": p.name, "kind": "csv" if p.formats else "api", "transactions": count,
                         "last_import": broker.last_import.isoformat() if broker and broker.last_import else None,
                         "withholds_kest": broker.withholds_kest if broker else True, **row})
    providers = [{"id": pid, "name": p.name, "kind": "csv" if p.formats else "api"} for pid, p in PROVIDERS.items()]
    chains = [{"id": cid, "name": f"{c.name} wallet", "kind": "wallet",
               "has_key": cid == "ethereum" and bool(cfg.get(wallets.ETHERSCAN_KEY))} for cid, c in wallets.CHAINS.items()]
    return {"integrations": rows + wallets.listing(session), "providers": providers + chains}


def set_bitpanda_key(session: Session, key: str) -> None:
    portfolio.set_setting(session, bitpanda_api.KEY_SETTING, key.strip())
    portfolio.set_setting(session, bitpanda_api.STATE_SETTING, "")  # says nothing about the new key
    portfolio.set_setting(session, bitpanda_api.MISMATCH_SETTING, "")
    session.commit()


def save(session: Session, provider: str, api_key: str | None = None, withholds_kest: bool | None = None) -> None:
    p = PROVIDERS[provider]
    if not p.formats:
        if not (api_key or "").strip():
            raise ValueError(f"{p.name} needs an API key")
        set_bitpanda_key(session, api_key)
        return
    broker = _broker(session, provider)
    if broker is None:
        broker = Broker(name=p.name, source="csv")
        session.add(broker)
    broker.name = p.name  # imports look the broker up by its exact name
    if withholds_kest is not None:
        broker.withholds_kest = withholds_kest
    portfolio.set_setting(session, _setting_key(provider), "on")
    session.commit()


def remove(session: Session, provider: str) -> None:
    if not PROVIDERS[provider].formats:
        set_bitpanda_key(session, "")
        return
    broker = _broker(session, provider)
    if broker and not _transactions(session, broker):
        settlement.forget(session, broker)
        documents.forget(session, broker)
        session.delete(broker)
    portfolio.set_setting(session, _setting_key(provider), "off")
    session.commit()
