"""Financial independence: when the portfolio can pay for the living costs for good.

The capital requirement is the present value of all future living costs, less that of the pension. Living costs rise with
inflation, so what counts is the real net return, the return after tax and inflation:

    real net return     = (1 + return * (1 - tax)) / (1 + inflation) - 1
    capital requirement = yearly living costs / real net return - present value of the pension

A capital of this size pays the living costs and keeps its purchasing power. (Dividing by the return before inflation, as the
original sheet did, keeps only the amount: living costs outgrow it, and the money runs out.)

Everything is in money of the year it belongs to, and payments are made at the end of a year.

simulate() has the same return every year. outcomes() and path() play through many futures with good and bad years around it.
"""
import math
import random
from bisect import bisect_left
from dataclasses import asdict, dataclass, field, replace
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


@lru_cache(maxsize=4)
def _draws(years: int) -> list[list[float]]:
    """Standard normal numbers, one list per year. Always the same, so that a result only changes with the assumptions, and in
    pairs of opposites, so that the middle future has the expected return. Asking for more years adds to the end."""
    rng = random.Random(1)
    half = [[rng.gauss(0, 1) for _ in range(FUTURES // 2)] for _ in range(years)]
    return [row + [-z for z in row] for row in half]


@lru_cache(maxsize=4)
def _swings(years: int, volatility: float) -> list[list[float]]:
    """What each future multiplies the middle growth with, one list per year."""
    return [[math.exp(volatility * z) for z in row] for row in _draws(years)]


def _futures(s: Scenario, volatility: float):
    """The capital after tax in each future, for one year after the other."""
    start, savings = s.start_assets * (1 - s.shock), s.monthly_savings * 12
    assets, paid_in = [start] * FUTURES, start
    tax, middle = (0.0, 1 + s.net_return) if s.tax_yearly else (s.tax_on_yield, 1 + s.expected_return)
    for swing in [*_swings(s.horizon_years, volatility), None]:
        yield [a - (a - paid_in) * tax if a > paid_in else a for a in assets]
        if swing:
            assets = [a * middle * x + savings for a, x in zip(assets, swing)]
            paid_in += savings


def _share_enough(available: list[float], needed: float) -> float:
    """available: sorted"""
    return 1 - bisect_left(available, needed) / FUTURES


def _first_years(s: Scenario, enough: list[float]) -> dict[str, int | None]:
    return {str(c): next((s.start_year + t for t, share in enumerate(enough) if share >= c / 100), None) for c in CHANCES}


def outcomes(s: Scenario, volatility: float) -> Outcomes:
    """The same plan as simulate(), but the return is different every year.

    Growth in a year is (1 + expected return) * exp(volatility * z), so the expected return is what the middle future earns a year
    over a long time. A future counts for a year if its capital is enough in that year, not if it once was: it can fall again."""
    enough: list[float] = []
    bands: dict[str, list[float]] = {str(p): [] for p in BANDS}
    for t, available in enumerate(_futures(s, volatility)):
        available.sort()
        enough.append(_share_enough(available, capital_needed(s, s.start_year + t)))
        for p in BANDS:
            bands[str(p)].append(round(available[p * FUTURES // 100], 2))
    return Outcomes(volatility, FUTURES, _first_years(s, enough), [round(x, 4) for x in enough], bands)


LAST_AGE = 95  # the money has to last until then
MOST = 9.99  # a freedom level above this says nothing more


@dataclass
class Path:
    """The way to financial independence in many futures. A freedom level is the capital divided by the capital requirement."""

    steps: dict[str, dict]  # name -> monthly_cost, years (as in Outcomes), enough (for each year)
    levels: dict[str, list[float]]  # percentile -> freedom level, for each year
    lasts: list[float]  # share of the futures in which the money lasts until LAST_AGE if one stops working in that year


def path(s: Scenario, volatility: float, steps: dict[str, float]) -> Path:
    """steps: living costs a month that the capital should pay first, such as those for needs. They share the same futures."""
    of_step = {name: replace(s, monthly_spend=cost) for name, cost in steps.items()}
    enough: dict[str, list[float]] = {name: [] for name in steps}
    levels: dict[str, list[float]] = {str(p): [] for p in BANDS}
    lasts, to_last = [], _needed_to_last(s, volatility)
    for t, available in enumerate(_futures(s, volatility)):
        lasts.append(round(sum(a >= n for a, n in zip(available, to_last[t])) / FUTURES, 4))
        available.sort()
        for name, x in of_step.items():
            enough[name].append(round(_share_enough(available, capital_needed(x, s.start_year + t)), 4))
        needed = capital_needed(s, s.start_year + t)
        for p in BANDS:
            levels[str(p)].append(round(min(max(available[p * FUTURES // 100], 0.0) / needed, MOST), 4) if needed > 0 else MOST)
    return Path({name: {"monthly_cost": round(steps[name], 2), "years": _first_years(s, e), "enough": e} for name, e in enough.items()}, levels, lasts)


def _needed_to_last(s: Scenario, volatility: float) -> list[list[float]]:
    """For each year of the plan and each future: the capital that pays the living costs from then until LAST_AGE, and nothing more.

    Money is taken out all the time by then, so the return is taxed every year. A bad start counts, because every future keeps its
    own good and bad years after stopping work, too."""
    end = max(s.birth_year + LAST_AGE - s.start_year, 0)
    years = max(end, s.horizon_years)
    needed, line = [0.0] * FUTURES, [[0.0] * FUTURES] * (years + 1)
    swings = _swings(years, volatility)
    for t in range(end - 1, -1, -1):
        year = s.start_year + t
        out, middle = max(s.spending(year) - s.pension(year), 0.0) * (1 + s.inflation), 1 + s.net_return
        needed = line[t] = [(n + out) / (middle * x) for n, x in zip(needed, swings[t])]
    return line[: s.horizon_years + 1]


STEADY_YEARS = 60


def independent_after(s: Scenario, stop_saving: int | None = None) -> float | None:
    """Years until the capital is enough, with the same return every year and parts of a year. None: not within STEADY_YEARS.

    stop_saving: nothing more is saved from that year on, counted from the start."""
    return _independent_after(s, [capital_needed(s, s.start_year + t) for t in range(STEADY_YEARS + 1)], stop_saving)


def _independent_after(s: Scenario, needed: list[float], stop_saving: int | None) -> float | None:
    assets = paid_in = s.start_assets * (1 - s.shock)
    tax, growth = (0.0, 1 + s.net_return) if s.tax_yearly else (s.tax_on_yield, 1 + s.expected_return)
    before = 0.0
    for t, need in enumerate(needed):
        level = (assets - max(assets - paid_in, 0.0) * tax) / need if need > 0 else 1.0
        if level >= 1:
            return t - 1 + (1 - before) / (level - before) if t and level > before else float(t)
        before = level
        savings = s.monthly_savings * 12 if stop_saving is None or t < stop_saving else 0.0
        assets, paid_in = assets * growth + savings, paid_in + savings
    return None


def can_stop_saving(s: Scenario, goal_year: int) -> int | None:
    """The first year from which nothing more has to be saved to be independent in the goal year, with the same return every year."""
    needed, goal = [capital_needed(s, s.start_year + t) for t in range(STEADY_YEARS + 1)], goal_year - s.start_year
    for t in range(goal + 1):
        after = _independent_after(s, needed, t)
        if after is not None and after <= goal:
            return s.start_year + t
    return None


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
