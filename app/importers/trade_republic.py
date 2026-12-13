"""Trade Republic CSV export.

Trade Republic's transaction export format has not been mapped yet (no sample file available).
Until it is, export your Trade Republic history in the generic sheet format (see generic.py).
"""
from app.importers.base import ImportError_


def matches(header: list[str]) -> bool:
    joined = ";".join(header).lower()
    return "trade republic" in joined


def parse(rows: list[list[str]]):
    raise ImportError_("Trade Republic CSV is not mapped yet. Send a sample export (with amounts removed) to add it.")
