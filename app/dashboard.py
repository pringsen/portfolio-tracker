"""Everything the pages start with, worked out ahead and kept in memory, so that they open without waiting.

An answer is only used while nothing was written since (db.data_version) and on the day it was made for, because periods,
schedules and the tax year depend on the day. After a change, for example of a price, it is made again in the background for
everyone who used the app lately. If a page asks before that is done, it is made right away: nobody gets old figures.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import defaultdict
from datetime import date
from typing import NamedTuple

from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app import history, performance, portfolio, tax_cost, things
from app.db import current_user_id, data_version, user_session
from app.models import DEFAULT_SETTINGS

LATELY_S = 3 * 24 * 3600  # keep answers ready for people who opened the app within this time
SETTLE_S = 1.0  # wait for a pause in the changes, so that an import doesn't start this over and over
NO_EXPENSES = 3000  # a month; the projection's placeholder until there are expenses, as in static/past.js
log = logging.getLogger("portfolio")


class Ready(NamedTuple):
    state: tuple[int, date]
    body: bytes


_ready: dict[int, Ready] = {}  # by user
_seen: dict[int, float] = {}
_locks: dict[int, threading.Lock] = defaultdict(threading.Lock)


def _state() -> tuple[int, date]:
    return data_version(), date.today()


def build(session: Session) -> dict:
    summary = portfolio.summary(session)
    cfg = portfolio.settings(session)
    spending = int(summary["monthly_cost_eur"] + 0.5) or NO_EXPENSES
    return {
        "settings": {k: cfg[k] for k in DEFAULT_SETTINGS},  # not all of them: API keys are there, too
        "summary": summary,
        "tax": tax_cost.overview(session),
        "past": history.overview(session),
        "plan": portfolio.freedom(session, monthly_spend=spending),
        "performance": performance.overview(session),
        "things": things.overview(session),
    }


def _current(session: Session) -> bytes:
    user = current_user_id(session)
    with _locks[user]:  # so that a page and the background don't both work on it
        state = _state()  # before reading anything: a change in the meantime makes this answer an old one
        there = _ready.get(user)
        if there is None or there.state != state:
            there = _ready[user] = Ready(state, JSONResponse(jsonable_encoder(build(session))).body)
        return there.body


def read(session: Session) -> bytes:
    """The answer as JSON, for a page."""
    _seen[current_user_id(session)] = time.monotonic()
    return _current(session)


def refresh() -> None:
    """Make old answers again for everyone who used the app lately, and forget those of the others."""
    for user, at in list(_seen.items()):
        if time.monotonic() - at > LATELY_S:
            _seen.pop(user, None)
            _ready.pop(user, None)
            continue
        try:
            with user_session(user) as s:
                _current(s)
        except Exception:  # a page that asks will show the error
            log.exception("Could not prepare the pages of user %s", user)


async def keep_ready() -> None:
    done = None
    while True:
        await asyncio.sleep(SETTLE_S)
        state = _state()
        if state == done:
            continue
        await asyncio.sleep(SETTLE_S)
        if _state() == state:
            await asyncio.to_thread(refresh)
            done = state
