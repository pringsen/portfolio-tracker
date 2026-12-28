"""Financial independence: when the portfolio can pay for the living costs for good.

The capital requirement is the present value of all future living costs, less that of the pension. Living costs rise with
inflation, so what counts is the real net return, the return after tax and inflation:

    real net return     = (1 + return * (1 - tax)) / (1 + inflation) - 1
    capital requirement = yearly living costs / real net return - present value of the pension

A capital of this size pays the living costs and keeps its purchasing power. (Dividing by the return before inflation, as the
original sheet did, keeps only the amount: living costs outgrow it, and the money runs out.)

Everything is in money of the year it belongs to, and payments are made at the end of a year.

simulate() has the same return every year. outcomes() plays through many futures with good and bad years around it.
"""
import math
import random
from dataclasses import asdict, dataclass, field
from functools import lru_cache


@dataclass
class Scenario:
    start_assets: float
    monthly_spend: float
    expected_return: float = 0.10  # nominal, before tax
    inflation: float = 0.0333
    tax_on_yield: float = 0.257
    monthly_savings: float = 0.0
    start_year: int = 2026
    birth_year: int = 1984
    pension_start_year: int | None = 2044
    pension_monthly_net: float = 0.0  # in money of the year in which it starts
    shock: float = 0.0  # one-off drop at start, e.g. 0.3 for -30%
    horizon_years: int = 40
    tax_yearly: bool = False  # while saving: tax the return every year, instead of the gain when it is needed

    @property
    def net_return(self) -> float:
        return self.expected_return * (1 - self.tax_on_yield)

    @property
    def real_net_return(self) -> float:
        return (1 + self.net_return) / (1 + self.inflation) - 1

    def spending(self, year: int) -> float:
        return self.monthly_spend * 12 * (1 + self.inflation) ** (year - self.start_year)

    def pension(self, year: int) -> float:
        if not self.pension_start_year or year < self.pension_start_year:
            return 0.0
        return self.pension_monthly_net * 12 * (1 + self.inflation) ** (year - self.pension_start_year)


@dataclass
class YearRow:
    year: int
    age: int
    assets: float  # market value
    available: float  # after the tax on gains that weren't taxed yet
    capital_needed: float | None  # None: no capital is enough
    monthly_cost: float
    monthly_income_net: float  # what the capital can pay for good, after tax and without losing purchasing power
    funded_ratio: float  # available / capital_needed


@dataclass
class Result:
    freedom_year: int | None
    freedom_age: int | None
    years_to_freedom: int | None
    funded_ratio_today: float
    expense_coverage_today: float
    monthly_gap_today: float
    capital_needed_today: float | None
    net_return: float
    real_net_return: float
    rows: list[YearRow] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def capital_needed(s: Scenario, year: int) -> float:
    """What must be there at the start of a year to pay every later year. Infinite if the real net return isn't positive."""

    def for_good(y: int) -> float:
        need = max(s.spending(y) - s.pension(y), 0.0)
        if need == 0:
            return 0.0
        return need / s.real_net_return if s.real_net_return > 1e-9 else float("inf")

    if not s.pension_start_year or year >= s.pension_start_year:
        return for_good(year)
    # Year by year back from the start of the pension. A pension above the living costs doesn't pay for the years before it.
    capital = for_good(s.pension_start_year)
    for y in range(s.pension_start_year - 1, year - 1, -1):
        capital = (capital + s.spending(y) * (1 + s.inflation)) / (1 + s.net_return)
    return capital


def simulate(s: Scenario) -> Result:
    assets = paid_in = s.start_assets * (1 - s.shock)  # gains until today count as taxed; the app shows their tax separately
    rows: list[YearRow] = []
    freedom_t: int | None = None

    for t in range(s.horizon_years + 1):
        year = s.start_year + t
        needed, spending = capital_needed(s, year), s.spending(year)
        available = assets - max(assets - paid_in, 0.0) * (0.0 if s.tax_yearly else s.tax_on_yield)
        ratio = 0.0 if needed == float("inf") else available / needed if needed > 0 else 1.0
        rows.append(
            YearRow(
                year=year,
                age=year - s.birth_year,
                assets=round(assets, 2),
                available=round(available, 2),
                capital_needed=None if needed == float("inf") else round(needed, 2),
                monthly_cost=round(spending / 12, 2),
                monthly_income_net=round(max(available * s.real_net_return, 0.0) / 12, 2),
                funded_ratio=round(ratio, 4),
            )
        )
        if freedom_t is None and available >= needed:
            freedom_t = t
        savings = s.monthly_savings * 12
        assets = assets * (1 + (s.net_return if s.tax_yearly else s.expected_return)) + savings
        paid_in += savings

    first, pension = rows[0], s.pension(s.start_year) / 12
    income = first.monthly_income_net + pension
    return Result(
        freedom_year=None if freedom_t is None else s.start_year + freedom_t,
        freedom_age=None if freedom_t is None else s.start_year + freedom_t - s.birth_year,
        years_to_freedom=freedom_t,
        funded_ratio_today=first.funded_ratio,
        expense_coverage_today=round(income / first.monthly_cost, 4) if first.monthly_cost else 1.0,
        monthly_gap_today=round(max(first.monthly_cost - income, 0.0), 2),
        capital_needed_today=first.capital_needed,
        net_return=round(s.net_return, 6),
        real_net_return=round(s.real_net_return, 6),
        rows=rows,
    )


FUTURES = 2000
CHANCES = (25, 50, 70, 90)  # percent of the futures
BANDS = (10, 25, 50, 75, 90)  # percentiles


@dataclass
class Outcomes:
    volatility: float
    futures: int
    years: dict[str, int | None]  # chance in percent -> first year in which the capital is enough in that many futures
    enough: list[float]  # share of the futures in which the capital is enough, for each year
    bands: dict[str, list[float]]  # percentile -> capital after tax, for each year


@lru_cache(maxsize=2)
def _draws(years: int) -> list[list[float]]:
    """Standard normal numbers, one list per year. Always the same, so that a result only changes with the assumptions, and in
    pairs of opposites, so that the middle future has the expected return."""
    rng = random.Random(1)
    half = [[rng.gauss(0, 1) for _ in range(FUTURES // 2)] for _ in range(years)]
    return [row + [-z for z in row] for row in half]


def outcomes(s: Scenario, volatility: float) -> Outcomes:
    """The same plan as simulate(), but the return is different every year.

    Growth in a year is (1 + expected return) * exp(volatility * z), so the expected return is what the middle future earns a year
    over a long time. A future counts for a year if its capital is enough in that year, not if it once was: it can fall again."""
    start = s.start_assets * (1 - s.shock)
    assets, paid_in, savings = [start] * FUTURES, start, s.monthly_savings * 12
    enough: list[float] = []
    bands: dict[str, list[float]] = {str(p): [] for p in BANDS}
    draws = _draws(s.horizon_years)
    for t in range(s.horizon_years + 1):
        tax = 0.0 if s.tax_yearly else s.tax_on_yield
        available = sorted([a - (a - paid_in) * tax if a > paid_in else a for a in assets])
        needed = capital_needed(s, s.start_year + t)
        enough.append(sum(a >= needed for a in available) / FUTURES)
        for p in BANDS:
            bands[str(p)].append(round(available[p * FUTURES // 100], 2))
        if t == s.horizon_years:
            break
        middle = 1 + (s.net_return if s.tax_yearly else s.expected_return)
        assets = [a * middle * math.exp(volatility * z) + savings for a, z in zip(assets, draws[t])]
        paid_in += savings
    first = {str(c): next((s.start_year + t for t, share in enumerate(enough) if share >= c / 100), None) for c in CHANCES}
    return Outcomes(volatility, FUTURES, first, [round(x, 4) for x in enough], bands)


RUNWAY_YEARS = 60  # money that lasts this long is not followed any further


@dataclass
class Runway:
    months: int | None  # whole months that can be paid; None: more than RUNWAY_YEARS
    left: list[float]  # what is left at the start and after each quarter of a year


def runway(s: Scenario) -> Runway:
    """How long the capital pays the living costs if no income comes in, apart from the pension once it starts.

    The return is taxed every year here, because money is taken out all the time. Costs rise once a year."""
    left, growth = s.start_assets * (1 - s.shock), (1 + s.net_return) ** (1 / 12)
    line = [round(max(left, 0.0), 2)]
    for month in range(RUNWAY_YEARS * 12):
        year = s.start_year + month // 12
        left = left * growth - max(s.spending(year) - s.pension(year), 0.0) / 12
        if left < 0:
            return Runway(month, [*line, 0.0])
        if month % 3 == 2:
            line.append(round(left, 2))
    return Runway(None, line)
