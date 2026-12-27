"""Austrian consumer price index (VPI, all items) by month, published by Statistik Austria.

Source: https://www.statistik.at/fileadmin/pages/214/2_Verbraucherpreisindizes_ab_1990.pdf and the monthly press releases.
Statistik Austria starts a new series every five years. They are joined here at the yearly average of the new base year, so
everything is on the base 2020 = 100. The indices are published with one decimal, so a rate of change can differ from the
published one by 0.1 percentage points. Months after the last published one are continued with the assumed inflation.

New months come from the open data of Statistik Austria once a day (Update) and are kept in DATA_DIR.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import time
from datetime import date

import httpx

from app.db import DATA_DIR

log = logging.getLogger(__name__)

FIRST_YEAR = 2016
# Base -> what 100 of that series is on the base 2020, and the published months by year
_SERIES: list[tuple[float, dict[int, list[float]]]] = [
    (100 / 1.082, {  # 2015 = 100; the average of 2020 was 108.2
        2016: [99.8, 99.9, 100.7, 100.7, 101.0, 101.1, 100.7, 100.5, 101.2, 101.5, 101.6, 102.1],
        2017: [101.8, 102.1, 102.6, 102.8, 102.9, 103.0, 102.7, 102.6, 103.6, 103.7, 103.9, 104.3],
        2018: [103.6, 103.9, 104.5, 104.7, 104.9, 105.1, 104.9, 104.9, 105.7, 106.0, 106.2, 106.3],
        2019: [105.5, 105.5, 106.4, 106.5, 106.7, 106.8, 106.4, 106.5, 107.0, 107.2, 107.4, 108.1],
        2020: [107.6, 107.8, 108.1, 108.1, 107.4, 108.0, 108.2, 108.0, 108.5, 108.6, 108.8, 109.4],
    }),
    (100.0, {  # 2020 = 100
        2021: [100.3, 100.8, 101.9, 101.8, 102.1, 102.6, 102.9, 103.0, 103.5, 104.1, 104.8, 105.4],
        2022: [105.3, 106.6, 108.8, 109.1, 110.0, 111.5, 112.6, 112.6, 114.5, 115.6, 115.9, 116.1],
        2023: [117.1, 118.2, 118.8, 119.6, 119.8, 120.4, 120.5, 120.9, 121.4, 121.8, 122.1, 122.6],
        2024: [122.5, 123.1, 123.7, 123.8, 123.8, 124.0, 124.0, 123.7, 123.6, 124.0, 124.4, 125.1],
        2025: [126.4, 127.1, 127.4, 127.6, 127.4, 128.1, 128.5, 128.8, 128.5, 129.0, 129.4, 129.8],
    }),
    (128.2, {  # 2025 = 100; the average of 2025 was 128.2
        2026: [100.6, 101.4, 102.6, 103.0, 103.1, 103.1, 103.1, 103.7, 103.9, 104.2, 104.0],
    }),
]


def month_no(day: date) -> int:
    """Months are counted, so that they can be subtracted."""
    return day.year * 12 + day.month - 1


def month_start(no: int) -> date:
    return date(no // 12, no % 12 + 1, 1)


PUBLISHED: dict[int, float] = {
    year * 12 + i: value * base / 100 for base, years in _SERIES for year, values in years.items() for i, value in enumerate(values)
}
FIRST, LAST = min(PUBLISHED), max(PUBLISHED)
RATE = 0.031  # the published inflation over the twelve months to LAST; the rounded indices would give 3.0 %


def index(no: int, inflation: float) -> float:
    """The index in a month. After the last published month it grows by the assumed yearly inflation."""
    if no <= LAST:
        return PUBLISHED[max(no, FIRST)]
    return PUBLISHED[LAST] * (1 + inflation) ** ((no - LAST) / 12)


def last_12_months() -> float:
    """Inflation over the twelve months to the last published one, as published."""
    return RATE


# ---- new months ----

BASE_YEAR, BASE = 2025, 128.2  # the series in use, until about 2030
URL = "https://data.statistik.gv.at/data/OGD_vpi25c18_VPI_2025COICOP18_1.csv"  # all items and groups by month, CC BY 4.0
DAY_S = 24 * 3600


def parse(text: str) -> tuple[dict[int, float], float]:
    """The index of all items by month on the base 2020, and the inflation over the last twelve months."""
    found: dict[int, tuple[float, float]] = {}
    for row in csv.DictReader(io.StringIO(text), delimiter=";"):
        when = (row.get("C-VPIZR-0") or "").removeprefix("VPIZR-")
        if row.get("C-VPICOICOP18_5-0") == "VPICOICOP18-0" and len(when) == 6:  # four digits: the average of a year
            number = [float(row[c].replace(",", ".")) for c in ("F-VPIMZBM", "F-VPIPZVJM")]
            found[int(when[:4]) * 12 + int(when[4:]) - 1] = (number[0] * BASE / 100, number[1] / 100)
    start = (BASE_YEAR + 1) * 12
    if not found or sorted(found) != list(range(start, start + len(found))):
        raise ValueError("months are missing")
    before = PUBLISHED[start - 1]
    for no in sorted(found):
        if not 0.9 < found[no][0] / before < 1.1:
            raise ValueError(f"the index jumps in {month_start(no):%m/%Y}")
        before = found[no][0]
    return {no: value for no, (value, _) in found.items()}, found[max(found)][1]


def use(months: dict[int, float], rate: float) -> bool:
    """Take over published months, unless the app already knows later ones."""
    global LAST, RATE
    if max(months) < LAST:
        return False
    PUBLISHED.update(months)
    LAST, RATE = max(months), rate
    return True


def _file():
    return DATA_DIR / "cpi.json"


def load() -> None:
    """The months fetched before the last restart."""
    try:
        saved = json.loads(_file().read_text())
        use({int(no): float(value) for no, value in saved["months"].items()}, float(saved["rate"]))
    except FileNotFoundError:
        pass
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
        log.warning("Stored price index not used: %s", exc)


class Update:
    """Asks for new months once a day. Runs in the same loop as the price sources."""

    source = "Price index"

    def __init__(self, transport: httpx.BaseTransport | None = None):
        self.client = httpx.Client(timeout=30, transport=transport)
        self.next_at = 0.0
        load()

    def tick(self) -> None:
        if time.monotonic() < self.next_at:
            return
        self.next_at = time.monotonic() + DAY_S / 4  # sooner after a failure
        r = self.client.get(URL)
        r.raise_for_status()
        months, rate = parse(r.text)
        if use(months, rate):
            _file().write_text(json.dumps({"months": months, "rate": rate}))
        self.next_at = time.monotonic() + DAY_S

    def close(self) -> None:
        self.client.close()
