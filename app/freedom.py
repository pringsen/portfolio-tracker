"""Financial-freedom simulation, matching the 'Financial Projection' tab of the original sheet.

Freedom is reached in the first year where the after-tax yield of the portfolio covers
living costs (grown with inflation) minus any pension income:

    assets * return * (1 - tax_on_yield) >= spend_year - pension_year
"""
from dataclasses import asdict, dataclass, field


@dataclass
class Scenario:
    start_assets: float
    monthly_spend: float
    expected_return: float = 0.10
    inflation: float = 0.0333
    tax_on_yield: float = 0.257
    monthly_savings: float = 0.0
    start_year: int = 2026
    birth_year: int = 1984
    pension_start_year: int | None = 2044
    pension_monthly_net: float = 0.0
    shock: float = 0.0  # one-off drop at start, e.g. 0.3 for -30%
    horizon_years: int = 24


@dataclass
class YearRow:
    year: int
    age: int
    assets: float
    capital_needed: float
    monthly_cost: float
    monthly_yield_net: float
    freedom_level: float


@dataclass
class Result:
    freedom_year: int | None
    freedom_age: int | None
    years_to_freedom: int | None
    freedom_level_today: float
    monthly_gap_today: float
    capital_needed_today: float
    rows: list[YearRow] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def simulate(s: Scenario) -> Result:
    net_yield = s.expected_return * (1 - s.tax_on_yield)
    assets = s.start_assets * (1 - s.shock)
    rows: list[YearRow] = []
    freedom_t: int | None = None

    for t in range(s.horizon_years + 1):
        year = s.start_year + t
        growth = (1 + s.inflation) ** t
        spend_year = s.monthly_spend * 12 * growth
        pension = 0.0
        if s.pension_start_year and year >= s.pension_start_year:
            pension = s.pension_monthly_net * 12 * (1 + s.inflation) ** (year - s.pension_start_year)
        need_income = max(spend_year - pension, 0.0)
        capital_needed = need_income / net_yield if net_yield > 0 else float("inf")
        yearly_yield = assets * net_yield
        level = (yearly_yield + pension) / spend_year if spend_year else 1.0
        rows.append(
            YearRow(
                year=year,
                age=year - s.birth_year,
                assets=round(assets, 2),
                capital_needed=round(capital_needed, 2) if capital_needed != float("inf") else -1,
                monthly_cost=round(spend_year / 12, 2),
                monthly_yield_net=round(yearly_yield / 12, 2),
                freedom_level=round(level, 4),
            )
        )
        if freedom_t is None and assets >= capital_needed:
            freedom_t = t
        assets = assets * (1 + s.expected_return) + s.monthly_savings * 12

    first = rows[0]
    return Result(
        freedom_year=None if freedom_t is None else s.start_year + freedom_t,
        freedom_age=None if freedom_t is None else s.start_year + freedom_t - s.birth_year,
        years_to_freedom=freedom_t,
        freedom_level_today=first.freedom_level,
        monthly_gap_today=round(max(first.monthly_cost - first.monthly_yield_net, 0.0), 2),
        capital_needed_today=round(s.monthly_spend * 12 / net_yield, 2) if net_yield > 0 else -1,
        rows=rows,
    )
