"""MCP server at <PUBLIC_URL>/mcp: lets Claude read the signed-in person's portfolio. Every tool is read-only."""
import contextlib
import logging
from datetime import date
from typing import Annotated, Any, Literal

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload
from starlette.responses import JSONResponse
from starlette.routing import Route

from app import auth, expenses, history, mcp_auth, portfolio, spending, tax_cost, tax_plan, tax_return
from app.db import user_session
from app.models import Asset, Broker, Snapshot, Transaction

log = logging.getLogger("portfolio")

INSTRUCTIONS = """The signed-in person's own portfolio tracker (Austria, all amounts in EUR). Read-only.
Start with get_portfolio_summary. Rates, returns and weights are fractions (0.10 = 10 %).
Prices: coins are updated every minute, ETFs and stocks about 15 minutes after a trade on Xetra, or every 5 minutes
if mapped to Lang & Schwarz (LS). price_at (UTC) or, if only the day
is known, price_date says when a price is from; it can be old if there was no trade or no source. The net worth includes cash accounts the app knows, loans as negative.
For the numbers of the Austrian tax return (E 1kv) use get_tax_return. Tax figures are estimates, not tax advice."""

MAX_TRANSACTIONS = 500


def _db() -> Session:
    """A session that only sees the data of the person whose token was sent."""
    token = get_access_token()
    if token is None or token.subject is None:
        raise ToolError("Not signed in")
    return user_session(int(token.subject))


# ---- tools ----

def get_portfolio_summary() -> dict[str, Any]:
    """Net worth, split by asset class and broker (both with cash accounts, without loans), unrealised gain of the holdings (without cash and loans), monthly expenses, and when each broker last had new data."""
    with _db() as s:
        result = portfolio.summary(s)
        snapshots = result.pop("history")
        rows = portfolio.holdings(s)
        cost = sum(r["cost_eur"] for r in rows)
        return {**result, "cost_eur": round(cost, 2), "unrealized_eur": round(result["assets_eur"] - cost, 2),
                "positions": len(rows), "last_snapshot": snapshots[-1]["date"] if snapshots else None}


def get_holdings(
    broker: Annotated[str | None, Field(description="Only this broker, e.g. Flatex")] = None,
    asset_class: Annotated[str | None, Field(description="Only this class: STOCKS, METALS, CRYPTO, CASH or FIXED ASSET")] = None,
) -> dict[str, Any]:
    """Current positions, largest first: quantity, price and when it is from, value, cost, unrealised gain, and weight among all positions.
    Cash accounts are no positions: they are in get_portfolio_summary.
    An asset held at two brokers is two rows."""
    with _db() as s:
        rows = [r for r in portfolio.holdings(s)
                if (not broker or r["broker"].lower() == broker.lower())
                and (not asset_class or r["asset_class"].lower() == asset_class.lower())]
        return {"holdings": rows, "total_value_eur": round(sum(r["value_eur"] for r in rows), 2)}


def list_transactions(
    broker: Annotated[str | None, Field(description="Only this broker, e.g. Bitpanda")] = None,
    symbol: Annotated[str | None, Field(description="Only this asset: its ISIN or ticker as in get_holdings, or a part of its name")] = None,
    type: Literal["BUY", "SELL", "DIVIDEND", "INTEREST", "DEPOSIT", "WITHDRAWAL", "FEE", "TAX", "REBOOKING"] | None = None,
    start: Annotated[date | None, Field(description="First day, YYYY-MM-DD")] = None,
    end: Annotated[date | None, Field(description="Last day, YYYY-MM-DD")] = None,
    limit: Annotated[int, Field(ge=1, le=MAX_TRANSACTIONS)] = 100,
    offset: Annotated[int, Field(ge=0)] = 0,
) -> dict[str, Any]:
    """Transactions, newest first. amount_eur is the effect on cash: negative for a buy, positive for a sale or income.
    total says how many match, and sum_amount_eur adds up all of them, not just this page.
    tax_estimated: fee and tax come from one combined amount, so their split is an estimate. REBOOKING rows are no trades:
    the broker changed the tax cost of units already held."""
    where = []
    if broker:
        where.append(Transaction.broker_id.in_(select(Broker.id).where(func.lower(Broker.name) == broker.lower())))
    if symbol:
        where.append(Transaction.asset_id.in_(select(Asset.id).where(
            (func.lower(Asset.symbol) == symbol.lower()) | Asset.name.icontains(symbol, autoescape=True))))
    if type:
        where.append(Transaction.type == type)
    if start:
        where.append(Transaction.date >= start)
    if end:
        where.append(Transaction.date <= end)
    with _db() as s:
        total, amount = s.execute(select(func.count(Transaction.id), func.coalesce(func.sum(Transaction.amount_eur), 0.0)).where(*where)).one()
        rows = s.scalars(
            select(Transaction).where(*where).order_by(Transaction.date.desc(), Transaction.id.desc()).limit(limit).offset(offset)
            .options(joinedload(Transaction.broker), joinedload(Transaction.asset)))
        return {"total": total, "sum_amount_eur": round(amount, 2), "transactions": [
            {"date": t.date.isoformat(), "type": t.type, "broker": t.broker.name,
             "symbol": t.asset.symbol if t.asset else None, "name": (t.asset.name or t.asset.symbol) if t.asset else None,
             "quantity": t.quantity, "amount_eur": t.amount_eur, "fee_eur": t.fee_eur, "tax_withheld_eur": t.tax_withheld_eur,
             "foreign_tax_eur": t.foreign_tax_eur, "realized_pnl_eur": t.realized_pnl_eur,
             "tax_estimated": t.tax_estimated}
            for t in rows]}


def get_value_history(
    start: Annotated[date | None, Field(description="First day, YYYY-MM-DD")] = None,
    end: Annotated[date | None, Field(description="Last day, YYYY-MM-DD")] = None,
    interval: Literal["day", "week", "month"] = "month",
) -> dict[str, Any]:
    """Portfolio value over time with the net amount paid in until then, one point (the last known) per day, week or month.
    A rise in value that matches a rise in net_invested_eur is a deposit, not a gain."""
    period = {"day": date.isoformat, "week": lambda d: d.isocalendar()[:2], "month": lambda d: (d.year, d.month)}[interval]
    query = select(Snapshot).order_by(Snapshot.date)
    if start:
        query = query.where(Snapshot.date >= start)
    if end:
        query = query.where(Snapshot.date <= end)
    with _db() as s:
        points = {period(p.date): p for p in s.scalars(query)}
        return {"points": [{"date": p.date.isoformat(), "value_eur": p.value_eur, "net_invested_eur": p.net_invested_eur}
                           for p in points.values()]}


def get_year_report(year: Annotated[int, Field(ge=1990, le=2100)]) -> dict[str, Any]:
    """One calendar year: opening and closing net worth, net contributions, gain or loss, time-weighted return, income, fees,
    and the totals of the tax return (from 2022; get_tax_return has the fields and what is still open).
    The opening and closing values are rebuilt from the transactions. tax.balance_eur: negative is a refund.
    Also time-weighted returns per month as fractions, all years."""
    with _db() as s:
        report, past = portfolio.year_report(s, year), history.overview(s)
        if year >= tax_return.FIRST_YEAR:
            ret = tax_return.overview(s, year)
            report["tax"] = {**ret["totals"], "open_points": len(ret["open"])}
        years = {y["year"]: y for y in past.get("years", [])}
        if this := years.get(year):
            report |= {"start_value_eur": years[year - 1]["end_value_eur"] if year - 1 in years else 0, "end_value_eur": this["end_value_eur"],
                       "net_contributions_eur": this["put_in_eur"], "gain_eur": this["gain_eur"], "time_weighted_return": this["time_weighted"]}
        return {**report, "monthly_returns": past.get("monthly", {})}


def get_tax_return(year: Annotated[int, Field(ge=tax_return.FIRST_YEAR, le=2100)]) -> dict[str, Any]:
    """The numbers to enter in the Austrian tax return for income from capital (form E 1kv), one entry per field of the form with
    its number (Kennzahl). enter_eur is what goes in the field, losses without a minus; null or open: something is still missing.
    Each field has the figure per broker, the broker's own tax report if the person entered it (it replaces the app's figure) and
    the sales or payments behind it. totals has the tax and the balance: negative is a refund. open lists what is still missing:
    always mention it, and that this is an estimate, not tax advice. must_file: income without KESt has to be declared.
    Only income from capital, no salary or deductions."""
    with _db() as s:
        return tax_return.overview(s, year)


def get_year_end_tax_plan() -> dict[str, Any]:
    """What selling before 31 December would do to this year's Austrian tax on income from capital. mode LOSSES: there is income to
    tax, and positions lists those at a loss; useful_eur is the loss that still saves tax. mode GAINS: losses are left that expire,
    and that much gain can be taken without tax; can_save_eur is then the tax such gains would cost in another year.
    sell_eur is a proposal that uses it with the fewest sales, 0 if a position isn't needed. gain_per_eur: taxed gain (negative: loss)
    for every euro sold after tax_free_first_eur. settled_by: the safe last day for shares and funds, as settlement takes two trading days.
    An estimate without order fees, not tax advice. Always say that buying the same asset back right away only to save tax can be
    questioned by the tax office, and mention open points."""
    with _db() as s:
        return tax_plan.overview(s)


def get_tax_costs() -> dict[str, Any]:
    """What each holding cost for the tax office (Austria) next to the cost used for performance, with the lots of coins and how
    each cost is known (booked, traced, known, reward, assumed). Also the tax realised this year, the tax if everything were sold
    today, and coins that left for or arrived from an unknown place. An estimate, not tax advice."""
    with _db() as s:
        return tax_cost.overview(s)


def simulate_freedom(
    expected_return: Annotated[float | None, Field(ge=-0.5, le=1, description="Yearly return as a fraction, 0.07 = 7 %")] = None,
    inflation: Annotated[float | None, Field(ge=-0.1, le=0.5, description="Yearly inflation as a fraction")] = None,
    monthly_savings: Annotated[float | None, Field(ge=0, le=10_000_000, description="EUR added every month")] = None,
    monthly_spend: Annotated[float | None, Field(ge=0, le=10_000_000, description="Living costs per month in today's EUR")] = None,
    shock: Annotated[float, Field(ge=0, le=1, description="One-off loss right now, 0.3 = the portfolio drops 30 %")] = 0.0,
    tax_yearly: bool = False,
    volatility: Annotated[float | None, Field(ge=0, le=1, description="How strongly the value varies in a year, as a fraction. Left out: from today's mix of assets")] = None,
) -> dict[str, Any]:
    """When the portfolio can pay the living costs for good (financial independence), with a projection for each year.
    capital_needed keeps its purchasing power: it is worked out with the real net return and the present value of the pension.
    Anything left out uses the saved assumptions, which come back under scenario, so call it without arguments for the base case.
    Nothing is saved. tax_yearly taxes the return every year while saving, instead of the gain at the end. freedom_year is null if it is not reached within the projection.
    freedom_year and rows have the same return every year. range plays through many futures with good and bad years: years gives the
    first year in which the capital is enough in 25, 50, 70 and 90 % of them (null: not within the projection), enough that share for
    each year. Tell the person the range, not one date. It doesn't cover a bad start after stopping work."""
    with _db() as s:
        result = portfolio.freedom(s, expected_return, inflation, monthly_savings, monthly_spend, shock, tax_yearly, volatility)
        del result["range"]["bands"]
        return result


def list_expenses() -> dict[str, Any]:
    """Living costs: each item with its cost today, frequency (M month, Q quarter, H half-year, Y year), the person's own share and
    whether it is a Need, a Want or Fun. values is the history; a cost of 0 means it ended, reason says if the price changed or
    the person chose to. inflation_only_eur is the monthly cost if it had only followed Austrian consumer prices since its first value;
    own_inflation compares the same expenses with 12 months ago, next to cpi. Amounts with monthly, share or only are per month
    and the person's share, cost_eur is the whole amount. With no expenses, results of simulate_freedom mean nothing unless monthly_spend is given."""
    with _db() as s:
        result = expenses.overview(s, float(portfolio.settings(s)["inflation"]))
        del result["months"]
        for e in result["expenses"]:
            del e["spent"], e["model"]
        return result


def get_real_spending() -> dict[str, Any]:
    """What was really spent a month, from imported bank files, next to the planned expenses. Averages over period (full months only)
    and the person's own share. real_eur is null if no booking was found for an expense: it then counts as planned in real_total_eur.
    other_eur is spending without an expense, unsorted_eur what the person hasn't assigned yet; both count in real_total_eur."""
    with _db() as s:
        result = spending.overview(s)
        return {k: result[k] for k in ("period", "rows", "other_eur", "unsorted_eur", "planned_total_eur", "real_total_eur")}


TOOLS = {
    get_portfolio_summary: "Portfolio summary",
    get_holdings: "Holdings",
    list_transactions: "Transactions",
    get_value_history: "Value history",
    get_year_report: "Year and tax report",
    get_tax_return: "Tax return",
    get_year_end_tax_plan: "Year-end tax plan",
    get_tax_costs: "Tax costs",
    simulate_freedom: "Financial independence",
    list_expenses: "Expenses",
    get_real_spending: "Real spending",
}


# ---- serving it inside the main app ----

def _build():
    server = MCPServer(
        "portfolio-tracker",
        title="Portfolio Tracker",
        instructions=INSTRUCTIONS,
        log_level=None,
        auth_server_provider=mcp_auth.provider,
        auth=AuthSettings(
            issuer_url=auth.public_url(),
            resource_server_url=mcp_auth.mcp_url(),
            validate_token_resource=True,
            required_scopes=[mcp_auth.SCOPE],
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=[mcp_auth.SCOPE], default_scopes=[mcp_auth.SCOPE]),
            revocation_options=RevocationOptions(enabled=True),
        ),
    )
    for fn, title in TOOLS.items():
        server.add_tool(fn, title=title, annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    app = server.streamable_http_app(
        streamable_http_path=mcp_auth.MCP_PATH,
        stateless_http=True,  # nothing to lose when the container restarts
        json_response=True,
        # The Host/Origin check protects servers that trust the browser or the local network. This one accepts nothing
        # without a bearer token, and behind a reverse proxy the Host header is not always the public one.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    return server, app


class _Endpoint:
    """Passes requests on to the MCP app, which is built at startup, when PUBLIC_URL is known."""

    app = None

    async def __call__(self, scope, receive, send):
        app = self.app or JSONResponse({"detail": "MCP is off: PUBLIC_URL must be set to an https:// address"}, status_code=503)
        await app(scope, receive, send)


_endpoint = _Endpoint()
routes = [
    Route(path, _endpoint)
    for path in (mcp_auth.MCP_PATH, "/authorize", "/token", "/register", "/revoke", "/.well-known/oauth-authorization-server",
                 "/.well-known/oauth-protected-resource" + mcp_auth.MCP_PATH)
]


@contextlib.asynccontextmanager
async def running():
    """Serve MCP while the app runs. Yields whether it is on."""
    try:
        server, _endpoint.app = _build()
    except ValueError as exc:  # no PUBLIC_URL, or plain http, which OAuth does not allow
        log.warning("MCP server is off: PUBLIC_URL must be an https:// address (%s)", str(exc).splitlines()[0])
        _endpoint.app = None
        yield False
        return
    async with server.session_manager.run():
        yield True
    _endpoint.app = None
