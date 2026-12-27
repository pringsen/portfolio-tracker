"""Austrian consumer price index (VPI, all items) by month, published by Statistik Austria.

Source: https://www.statistik.at/fileadmin/pages/214/2_Verbraucherpreisindizes_ab_1990.pdf and the monthly press releases.
Statistik Austria starts a new series every five years. They are joined here at the yearly average of the new base year, so
everything is on the base 2020 = 100. The indices are published with one decimal, so a rate of change can differ from the
published one by 0.1 percentage points. Months after the last published one are continued with the assumed inflation.
"""
from __future__ import annotations

from datetime import date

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


def index(no: int, inflation: float) -> float:
    """The index in a month. After the last published month it grows by the assumed yearly inflation."""
    if no <= LAST:
        return PUBLISHED[max(no, FIRST)]
    return PUBLISHED[LAST] * (1 + inflation) ** ((no - LAST) / 12)


def last_12_months() -> float:
    """Inflation over the twelve months to the last published one."""
    return PUBLISHED[LAST] / PUBLISHED[LAST - 12] - 1
