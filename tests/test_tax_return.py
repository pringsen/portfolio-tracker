"""The numbers for the tax return (form E 1kv). All figures are made up."""
from datetime import date

import pytest
from test_tax_cost import book, db  # noqa: F401  (fixture)

from app import ingest, tax_cost, tax_return
from app.importers.base import ParsedTx
from app.models import Asset, Broker, TaxReport

TODAY = date(2026, 12, 26)
FUND, ETP = "IE0000000001", "XS0000000001"


def ret(db, year=2026):
    return tax_return.overview(db, year, TODAY)


def numbers(db, year=2026):
    return {f["field"]: f["enter_eur"] for f in ret(db, year)["fields"]}


def bank(db, *rows):
    """(date, type, symbol, quantity, amount, KESt)"""
    ingest.store(db, [ParsedTx("Bank", date.fromisoformat(d), kind, f"b{n}", symbol=symbol, name={FUND: "World UCITS ETF", ETP: "Bitcoin ETP"}.get(symbol, symbol),
                               asset_class="STOCKS", quantity=q, amount_eur=eur, tax_withheld_eur=kest)
                      for n, (d, kind, symbol, q, eur, kest) in enumerate(rows)])
    return db.query(Broker).filter_by(name="Bank").one()


@pytest.fixture
def year(db):  # noqa: F811
    """A loss of 1,000, then tax on deemed distributions of 3,000 less that loss, a gain of 400 and a payment after tax."""
    return bank(db, ("2025-01-01", "BUY", FUND, 100, -10_000, 0), ("2025-01-01", "BUY", ETP, 100, -5_000, 0), ("2026-02-01", "SELL", ETP, 50, 1_500, 0),
                ("2026-06-01", "TAX", FUND, 0, -550, 550), ("2026-07-01", "SELL", FUND, 10, 1_400, 110), ("2026-10-01", "DIVIDEND", FUND, 0, 72.5, 0))


def test_every_booking_goes_to_its_field(db, year):  # noqa: F811
    assert numbers(db) == {"981": 400, "895": 1_000, "897": None, "936": 3_000, "899": 660}
    r = ret(db)
    assert r["totals"]["result_eur"] == 2_400 and r["totals"]["tax_eur"] == 660 and r["totals"]["balance_eur"] == 0
    assert [(o["kind"], o["field"], o["net_eur"]) for o in r["open"]] == [("payment", "897", 72.5)]
    assert not r["must_file"] and r["file_by"] == "2031-12-31"
    [deemed] = next(f for f in r["fields"] if f["field"] == "936")["items"]
    assert (deemed["tax_eur"], deemed["offset_eur"]) == (550, 1_000)
    assert ret(db, 2025)["fields"] == [] and r["years"] == [2026, 2025]


def test_the_portfolio_page_agrees(db, year):  # noqa: F811
    """KESt on deemed distributions without their income looked like a large refund."""
    y = tax_cost.overview(db, TODAY)["year"]
    assert (y["deemed_eur"], y["withheld_eur"], y["balance_eur"]) == (3_000, 660, 0)


def by_hand(db, broker, **figures):  # noqa: F811
    tax_return.remove_report(db, 2026, broker)
    db.flush()
    tax_return.set_report(db, 2026, broker, {k.strip("_"): v for k, v in figures.items()}, complete=False)
    db.commit()


def test_kest_and_taxed_part_of_a_payment_tell_each_other(db, year):  # noqa: F811
    """Not all of the 72.5 paid out is taxed, so the tax is less than 27.5 % of the amount before tax."""
    by_hand(db, year, _899=671)
    r = ret(db)
    assert (numbers(db)["897"], numbers(db)["899"]) == (40, 671) and r["totals"]["balance_eur"] == 0 and r["open"] == []
    assert next(f for f in r["fields"] if f["field"] == "897")["brokers"][0]["derived"]
    by_hand(db, year, _897=40)
    assert numbers(db)["899"] == 671 and ret(db)["totals"]["balance_eur"] == 0
    by_hand(db, year, _899=660)  # as much as the app already knows: that doesn't explain the payment
    assert numbers(db)["897"] is None and [o["kind"] for o in ret(db)["open"]] == ["payment"]


def test_losses_that_are_left_lower_the_tax_on_a_payment(db):  # noqa: F811
    b = bank(db, ("2025-01-01", "BUY", ETP, 10, -1_000, 0), ("2026-02-01", "SELL", ETP, 10, 700, 0), ("2026-03-01", "DIVIDEND", FUND, 0, 445, 0))
    by_hand(db, b, _897=500)
    assert numbers(db)["899"] == 55 and ret(db)["totals"]["balance_eur"] == 0
    by_hand(db, b, _899=55)
    assert numbers(db)["897"] == 500


def test_order_fees_count_for_coins_only(db):  # noqa: F811
    for symbol, asset_class in (("BTC", "CRYPTO"), ("ACME", "STOCKS")):
        ingest.store(db, [ParsedTx("Bank", date(2025, 1, 1), "BUY", symbol + "1", symbol=symbol, asset_class=asset_class, quantity=1, amount_eur=-1_000, fee_eur=5, order_ref=symbol + "1"),
                          ParsedTx("Bank", date(2026, 1, 1), "SELL", symbol + "2", symbol=symbol, asset_class=asset_class, quantity=1, amount_eur=800, fee_eur=4, order_ref=symbol + "2")])
    n = numbers(db)
    assert (n["175"], n["891"]) == (209, 200)
    [sale] = next(f for f in ret(db)["fields"] if f["field"] == "175")["items"]
    assert (sale["received_eur"], sale["cost_eur"]) == (796, 1_005)


def test_a_broker_report_replaces_the_figures(db, year):  # noqa: F811
    tax_return.set_report(db, 2026, year, {"981": 400, "891": -1_000, "936": 2_990, "897": 100, "899": 684.75}, complete=True)
    db.commit()
    r = ret(db)
    assert {f["field"]: f["enter_eur"] for f in r["fields"] if f["enter_eur"]} == {"981": 400, "891": 1_000, "936": 2_990, "897": 100, "899": 684.75}
    assert next(f for f in r["fields"] if f["field"] == "895")["enter_eur"] == 0  # not in the report, so it is zero
    cell = next(f for f in r["fields"] if f["field"] == "936")["brokers"][0]
    assert (cell["app_eur"], cell["report_eur"]) == (3_000, 2_990) and r["open"] == [] and r["totals"]["balance_eur"] == 0
    with pytest.raises(tax_return.Invalid):
        tax_return.set_report(db, 2026, year, {"897": 1}, complete=False)
    with pytest.raises(tax_return.Invalid):
        tax_return.set_report(db, 2026, year, {"123": 1}, complete=True)
    tax_return.remove_report(db, 2026, year)
    db.commit()
    assert numbers(db)["936"] == 3_000


def test_losses_on_coins_come_back_with_the_return(db, year):  # noqa: F811
    """A broker keeps them apart from securities, so its KESt is too high."""
    book(db, ("2025-01-01", "BUY", "BTC", 1, -900), ("2026-05-01", "SELL", "BTC", 1, 500), broker="Bank")
    assert numbers(db)["175"] == 400 and numbers(db)["936"] == 3_000
    assert ret(db)["totals"]["balance_eur"] == -110


def test_income_without_kest_must_be_declared(db):  # noqa: F811
    b = bank(db, ("2025-01-01", "BUY", "ACME", 10, -1_000, 0), ("2026-02-01", "SELL", "ACME", 5, 900, 0), ("2026-03-01", "DIVIDEND", "ACME", 0, 100, 0), ("2026-03-01", "INTEREST", None, 0, 40, 0))
    b.withholds_kest = False
    db.commit()
    r = ret(db)
    assert numbers(db) == {"994": 400, "863": 100, "861": 40}
    assert r["must_file"] and r["file_by"] == "2027-06-30" and r["totals"]["balance_eur"] == 147.5  # 27.5 % and 25 %


def test_foreign_tax_counts_up_to_15_percent(db):  # noqa: F811
    b = bank(db, ("2025-01-01", "BUY", "ACME", 10, -1_000, 0))
    ingest.store(db, [ParsedTx("Bank", date(2026, 3, 1), "DIVIDEND", "f", symbol="ACME", asset_class="STOCKS", amount_eur=100, foreign_tax_eur=30)])
    b.withholds_kest = False
    db.commit()
    assert numbers(db)["998"] == 15 and ret(db)["totals"]["balance_eur"] == 12.5


def test_missing_kest_of_a_broker_is_reported(db):  # noqa: F811
    book(db, ("2025-01-01", "BUY", "BTC", 1, -1_000), ("2026-05-01", "SELL", "BTC", 0.5, 900), ("2026-06-01", "SELL", "BTC", 0.1, 50), ("2026-07-01", "BUY", "ETH", 1, -400), ("2026-07-02", "SELL", "ETH", 1, 500), ("2026-07-02", "BUY", "BTC", 0.01, -500))
    r = ret(db)
    assert numbers(db) == {"173": 400, "175": 50, "899": None}  # the swap of ETH isn't in there
    assert [o["kind"] for o in r["open"]] == ["kest"]
    tax_return.set_report(db, 2026, db.query(Broker).one(), {"899": 96.25}, complete=False)
    db.commit()
    assert ret(db)["open"] == [] and ret(db)["totals"]["balance_eur"] == 0


@pytest.mark.parametrize("symbol,name,shown,kind", [
    ("IE00BK5BQT80", "Vang.Ftse A.-W. U.Etf", "", "FUND"), ("DE0000000001", "Ishares Some Index (De)", "", "FUND"), ("US0378331005", "Apple Inc.", "", "SHARE"),
    ("XS0000000002", "Ishares Something O.E.Z. Btc", "", "DERIVATIVE"), ("DE000LS9AAA1", "Lus Wikifolio", "", "DERIVATIVE"), ("XS0000000009", "Some Security", "CRYPTO", "DERIVATIVE")])
def test_kind_is_guessed_and_can_be_corrected(symbol, name, shown, kind):
    a = Asset(symbol=symbol, name=name, asset_class="STOCKS", own_class=shown, tax_kind="")
    assert tax_return.kind(a) == kind
    a.tax_kind = "SHARE"
    assert tax_return.kind(a) == "SHARE"


def test_routes(client):
    head = "Date,Asset,Platform,Type,Quantity,Fee,Fee Currency,Price,Price Currency,FX Rate,Value EUR,Comment\n"
    client.post("/api/import", files={"file": ("t.csv", head + "01.01.2025,BTC,ReturnTest,buy,1,0,EUR,1000,EUR,1,1000,\n01.02.2026,BTC,ReturnTest,sell,0.5,0,EUR,1000,EUR,1,800,\n")}).raise_for_status()
    r = client.get("/api/tax-return/2026").json()
    b = next(b for b in r["brokers"] if b["name"] == "ReturnTest")
    url = f"/api/tax-return/2026/brokers/{b['id']}"
    r = client.put(url, json={"figures": {"173": 300, "899": 82.5}}).json()
    assert next(f for f in r["fields"] if f["field"] == "899")["brokers"][0]["report_eur"] == 82.5
    assert client.put(url, json={"figures": {}}).status_code == 422
    assert client.put("/api/tax-return/2026/brokers/999999", json={"figures": {"173": 1}}).status_code == 404
    assert client.get("/api/tax-return/1999").status_code == 422
    assert client.put("/api/tax-return/2026", json={"family_allowance": True}).json()["answers"] == {"sold_elsewhere": None, "family_allowance": True}
    r = client.put("/api/tax-return/2026", json={"filed": True}).json()
    assert r["filed_on"] and r["answers"]["family_allowance"] is True
    assert client.put("/api/tax-return/2026", json={"filed": False}).json()["filed_on"] is None
    client.delete(url).raise_for_status()
    assert client.put("/api/assets/BTC/tax-kind", json={"kind": "FUND"}).json()["kind"] == "FUND"
    assert client.put("/api/assets/BTC/tax-kind", json={"kind": ""}).status_code == 200


def test_reports_go_with_their_broker(client):
    b = client.post("/api/brokers", json={"name": "Short-lived", "withholds_kest": True}).json()
    client.put(f"/api/tax-return/2026/brokers/{b['id']}", json={"figures": {"862": 10}}).raise_for_status()
    assert client.delete(f"/api/brokers/{b['id']}").status_code == 200
    from app.db import SessionLocal
    with SessionLocal() as s:
        assert s.query(TaxReport).filter_by(broker_id=b["id"]).count() == 0
