"""The original documents behind the bookings: every imported file, and what the user adds, such as tax reports as PDF.

They are the evidence if the tax office asks, so they are stored byte for byte, in the database, where the backup already is.
The SHA-256 of a file shows that it is unchanged, and keeps the same file from being stored twice.
"""
from __future__ import annotations

import hashlib
from datetime import date

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.importers.base import ParsedTx
from app.models import Broker, Document

IMPORT = "IMPORT"  # read by the app
KINDS = {  # what the user can add
    "REPORT": "Tax report",
    "CONFIRMATION": "Trade confirmation",
    "STATEMENT": "Account statement",
    "OTHER": "Other evidence",
}
MAX_BYTES = 20_000_000
MEDIA_TYPES = {"pdf": "application/pdf", "csv": "text/csv", "txt": "text/plain", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
               "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "eml": "message/rfc822", "zip": "application/zip"}


class Invalid(ValueError):
    """Shown to the user."""


class AlreadyThere(Invalid):
    pass


def _name(name: str | None) -> str:
    """Without folders and control characters. The end stays, because it says what kind of file it is."""
    name = "".join(c for c in (name or "").replace("\\", "/").rpartition("/")[2] if c.isprintable()).strip()
    return name[-200:] or "document"


def media_type(name: str) -> str | None:
    return MEDIA_TYPES.get(name.rpartition(".")[2].lower())


def _same(session: Session, digest: str) -> Document | None:
    return session.scalar(select(Document).where(Document.sha256 == digest))


def add(session: Session, name: str | None, content: bytes, kind: str, broker: Broker | None = None, year: int | None = None) -> Document:
    """A document from the user, about one year or, without one, about several. Doesn't commit."""
    name = _name(name)
    if kind not in KINDS:
        raise Invalid("Choose what kind of document it is.")
    if not content:
        raise Invalid(f"{name} is empty.")
    if len(content) > MAX_BYTES:
        raise Invalid(f"{name} is larger than {MAX_BYTES // 1_000_000} MB.")
    if media_type(name) is None:
        raise Invalid(f"{name} can't be stored. Use one of these: {', '.join(k.upper() for k in MEDIA_TYPES if k != 'jpeg')}.")
    digest = hashlib.sha256(content).hexdigest()
    if there := _same(session, digest):
        raise AlreadyThere(f"{name} is already stored, as {there.name}.")
    return _store(session, name, content, digest, kind, broker, year, year)


def keep_import(session: Session, name: str | None, content: bytes, parsed: list[ParsedTx]) -> None:
    """The file behind an import, unless it is already there. Doesn't commit."""
    digest = hashlib.sha256(content).hexdigest()
    if not parsed or _same(session, digest):
        return
    brokers = {p.broker for p in parsed}
    broker = session.scalar(select(Broker).where(Broker.name == brokers.pop())) if len(brokers) == 1 else None
    days = [p.date for p in parsed]
    _store(session, _name(name), content, digest, IMPORT, broker, min(days).year, max(days).year)


def _store(session: Session, name: str, content: bytes, digest: str, kind: str, broker: Broker | None, first: int | None, last: int | None) -> Document:
    doc = Document(name=name, kind=kind, broker_id=broker.id if broker else None, first_year=first, last_year=last,
                   size=len(content), sha256=digest, content=content, added_on=date.today())
    session.add(doc)
    session.flush()
    return doc


def row(doc: Document, names: dict[int, str]) -> dict:
    return {"id": doc.id, "name": doc.name, "kind": doc.kind, "broker_id": doc.broker_id, "broker": names.get(doc.broker_id),
            "first_year": doc.first_year, "last_year": doc.last_year, "size": doc.size, "sha256": doc.sha256, "added_on": doc.added_on.isoformat()}


def listing(session: Session, year: int | None = None) -> dict:
    """All documents, or those that cover a year or aren't about a certain one. Newest first."""
    query = select(Document).order_by(Document.added_on.desc(), Document.id.desc())
    if year is not None:
        query = query.where(or_(Document.first_year.is_(None), (Document.first_year <= year) & (Document.last_year >= year)))
    names = {b.id: b.name for b in session.scalars(select(Broker))}
    return {"documents": [row(d, names) for d in session.scalars(query)], "kinds": KINDS,
            "brokers": [{"id": key, "name": name} for key, name in sorted(names.items(), key=lambda b: b[1].lower())]}


def forget(session: Session, broker: Broker) -> None:
    """The broker is being deleted. Its documents stay: they may still be needed as evidence."""
    for doc in session.scalars(select(Document).where(Document.broker_id == broker.id)):
        doc.broker_id = None
