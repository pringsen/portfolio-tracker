"""Database setup. All data lives in one SQLite file under DATA_DIR (a TrueNAS dataset).

Every row of a user-owned table carries a user_id. A session opened with `user_session(user_id)` only ever sees that
user's rows (a filter is added to every ORM query) and stamps new rows with that user, so the rest of the code can
query as if there were only one user.
"""
import logging
import os
import threading
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import TypeVar

from sqlalchemy import Engine, create_engine, event, inspect, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import DeclarativeBase, ORMExecuteState, Session, sessionmaker, with_loader_criteria
from sqlalchemy.schema import CreateColumn

DATA_DIR = Path(os.environ.get("DATA_DIR", "./data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DATABASE_URL = os.environ.get("DATABASE_URL", f"sqlite:///{DATA_DIR / 'portfolio.db'}")

engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {})
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
log = logging.getLogger("portfolio")
T = TypeVar("T")


class Base(DeclarativeBase):
    pass


class NoUserError(RuntimeError):
    """A user-owned row was written from a session that is not tied to a user."""


def user_session(user_id: int, factory: sessionmaker = SessionLocal) -> Session:
    s = factory()
    scope(s, user_id)
    return s


def scope(session: Session, user_id: int) -> Session:
    session.info["user_id"] = user_id
    _forget(session)
    return session


def current_user_id(session: Session) -> int:
    try:
        return session.info["user_id"]
    except KeyError:
        raise NoUserError("This session is not tied to a user") from None


@event.listens_for(Session, "do_orm_execute")
def _filter_by_user(state: ORMExecuteState) -> None:
    uid = state.session.info.get("user_id")
    if uid is None or state.is_column_load or state.is_relationship_load:
        return
    if not (state.is_select or state.is_update or state.is_delete):
        return
    from app.models import USER_OWNED

    for model in USER_OWNED:
        state.statement = state.statement.options(
            with_loader_criteria(model, lambda cls: cls.user_id == uid, include_aliases=True)
        )


# ---- Results that are worked out once ----
_version, _version_lock = 0, threading.Lock()


def data_version() -> int:
    """Changes with every commit that wrote something. Read it before the data: then what is worked out from older data is never taken for current."""
    return _version


def once(session: Session, name: str, make: Callable[[], T]) -> T:
    """The result of `make`, worked out only once per session until the session writes something. Callers must not change it."""
    if session.autoflush and (session.new or session.dirty or session.deleted):
        session.flush()  # as a query would do; it forgets the results
    known = session.info.setdefault("once", {})
    if name not in known:
        known[name] = make()
    return known[name]


def _forget(session: Session, *_) -> None:
    session.info.pop("once", None)


def _wrote(session: Session, *_) -> None:
    session.info["wrote"] = True
    _forget(session)


@event.listens_for(Session, "do_orm_execute")
def _note_statement(state: ORMExecuteState) -> None:
    if not state.is_select:
        _wrote(state.session)


@event.listens_for(Session, "after_commit")
def _note_commit(session: Session) -> None:
    global _version
    _forget(session)
    if session.info.pop("wrote", False):
        with _version_lock:
            _version += 1


event.listen(Session, "after_flush", _wrote)
event.listen(Session, "after_soft_rollback", _forget)


@event.listens_for(Session, "before_flush")
def _stamp_user(session: Session, _ctx, _instances) -> None:
    from app.models import USER_OWNED

    uid = session.info.get("user_id")
    for obj in session.new:
        if isinstance(obj, USER_OWNED):
            if obj.user_id is None:
                if uid is None:
                    raise NoUserError(f"New {type(obj).__name__} has no user and the session has none")
                obj.user_id = uid
            elif uid is not None and obj.user_id != uid:
                raise NoUserError(f"New {type(obj).__name__} belongs to user {obj.user_id}, session is user {uid}")


def get_session():
    """Unscoped session, for code that is not about one user (auth, health)."""
    with SessionLocal() as session:
        yield session


def init_db() -> None:
    from app import models  # noqa: F401  (registers tables)

    migrate_to_users(engine)
    Base.metadata.create_all(engine)
    add_missing_columns(engine)
    migrate_expense_values(engine)
    use_write_ahead_log(engine)


def use_write_ahead_log(engine: Engine) -> None:
    """Let feeds save prices while a page is being read, instead of making one wait for the other. SQLite remembers this in the file."""
    if engine.dialect.name != "sqlite":
        return
    try:
        with engine.connect() as conn:
            mode = conn.execute(text("PRAGMA journal_mode=WAL")).scalar()
    except OperationalError as exc:  # it also works without
        mode = exc
    if mode not in ("wal", "memory"):
        log.warning("The database doesn't use a write-ahead log: %s", mode)


def add_missing_columns(engine: Engine) -> None:
    """Add columns that the models gained after a table was created. They must be nullable or have a server default."""
    insp = inspect(engine)
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            there = {c["name"] for c in insp.get_columns(table.name)}
            for column in table.columns:
                if column.name not in there:
                    log.warning("Adding column %s.%s", table.name, column.name)
                    ddl = CreateColumn(column).compile(dialect=engine.dialect)
                    conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN {ddl}'))


def migrate_expense_values(engine: Engine) -> None:
    """Expenses used to have a single amount without a date. It becomes their first value, from this month on."""
    if "cost_eur" not in {c["name"] for c in inspect(engine).get_columns("expenses")}:
        return
    log.warning("Moving the amounts of expenses to their history")
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO expense_values (user_id, expense_id, start_on, cost_eur, frequency, reason) "
            "SELECT user_id, id, :month, cost_eur, CASE frequency WHEN 'M' THEN 'M' ELSE 'Y' END, 'PRICE' FROM expenses"
        ), {"month": date.today().replace(day=1).isoformat()})
        conn.execute(text("UPDATE expenses SET stage = 'Fun' WHERE stage = 'Nice to have'"))
        conn.execute(text("UPDATE expenses SET stage = 'Need' WHERE stage NOT IN ('Need', 'Want', 'Fun')"))
        for column in ("cost_eur", "frequency"):
            conn.execute(text(f"ALTER TABLE expenses DROP COLUMN {column}"))


# Tables from before sign-in existed, in an order that respects foreign keys.
_LEGACY_TABLES = ["brokers", "assets", "transactions", "snapshots", "expenses", "settings"]


def migrate_to_users(engine: Engine) -> None:
    """Move a database from the single-user version (no users table) to per-user tables.

    All existing rows go to one "owner" user without a Google account yet. The first sign-in of OWNER_EMAIL
    (or the first sign-in at all, if OWNER_EMAIL is not set) takes that user over, see app.auth.
    """
    if engine.dialect.name != "sqlite":
        return
    insp = inspect(engine)
    if not insp.has_table("brokers") or "user_id" in {c["name"] for c in insp.get_columns("brokers")}:
        return
    from app.models import User

    old = [t for t in _LEGACY_TABLES if insp.has_table(t)]
    log.warning("Migrating database to per-user tables (%s); existing data goes to the owner account", ", ".join(old))
    columns = {t: [c["name"] for c in insp.get_columns(t)] for t in old}
    indexes = [i["name"] for t in old for i in insp.get_indexes(t)]  # names are global in SQLite, would clash
    with engine.begin() as conn:
        conn.execute(text("PRAGMA legacy_alter_table=ON"))
        for t in old:
            conn.execute(text(f'ALTER TABLE "{t}" RENAME TO "{t}_v1"'))
        for name in indexes:
            conn.execute(text(f'DROP INDEX IF EXISTS "{name}"'))
        Base.metadata.create_all(conn)
        owner_id = conn.execute(
            User.__table__.insert().values(name="Owner", is_owner=True, created_at=text("CURRENT_TIMESTAMP"))
        ).inserted_primary_key[0]
        if "expenses" in old:  # these columns moved to another table later, see migrate_expense_values
            conn.execute(text("ALTER TABLE expenses ADD COLUMN cost_eur FLOAT"))
            conn.execute(text("ALTER TABLE expenses ADD COLUMN frequency VARCHAR(1)"))
        for t in old:
            cols = ", ".join(f'"{c}"' for c in columns[t])
            conn.execute(text(f'INSERT INTO "{t}" ({cols}, user_id) SELECT {cols}, :uid FROM "{t}_v1"'), {"uid": owner_id})
        for t in reversed(old):
            conn.execute(text(f'DROP TABLE "{t}_v1"'))
        conn.execute(text("PRAGMA legacy_alter_table=OFF"))
