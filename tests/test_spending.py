"""Real spending from bank files. All names, amounts and account numbers are made up."""
from datetime import date

import pytest
from test_integrations import HEADER, tr_row
from test_tax_cost import db  # noqa: F401  (fixture)

from app import expenses, spending
from app.importers.bank import ERSTE, TRADE_REPUBLIC, decode, money, parse
from app.importers.base import ImportError_
from app.models import BankAccount, BankBooking, SpendRule, User

TODAY = date(2026, 12, 28)
OWN, LANDLORD = "AT611904300234573201", "AT021100000123456789"
HEAD = "Buchungsdatum;Partnername;Partner IBAN;Betrag;Währung;Buchungs-Details;Eigene IBAN"


def george(*rows, head=HEAD, encoding="utf-16"):
    """rows: day, partner, iban, amount, text"""
    lines = [head] + [f'{d};"{p}";{i};"{a}";EUR;"{t}";{OWN}' for d, p, i, a, t in rows]
    return "\n".join(lines).encode(encoding)


def months(first, last, *rows):
    return [(f"{day}.{m:02d}.2026", *rest) for m in range(first, last + 1) for day, *rest in rows]


YEAR = george(*months(1, 12, ("02", "Hausverwaltung Muster", LANDLORD, "-1.150,00", "Miete"), ("05", "BILLA DANKT 0412", "", "-300,00", "K2 05.01. 17:33"),
                      ("20", "BILLA DANKT 1177", "", "-410,50", "K2"), ("22", "Kaffeehaus Muster", "", "-20,00", ""), ("25", "Arbeitgeber GmbH", "", "3.000,00", "Gehalt"),
                      ("26", "flatexDEGIRO Bank", "", "-500,00", "Sparplan"), ("27", "Alice Example", "", "-100,00", "Übertrag")))


@pytest.fixture
def home(db):  # noqa: F811
    db.get(User, 1).name = "Alice Example"
    start = date(2026, 1, 1)
    for name, stage, cost in (("Rent", "Need", 1150), ("Groceries", "Need", 620), ("Eating out", "Fun", 230)):
        expenses.add(db, name, stage, cost, "M", start)
    db.commit()
    return db


def put(db, raw):  # noqa: F811
    result = spending.store(db, parse(raw))
    db.commit()
    return result


def rows(db):  # noqa: F811
    return {r["position"]: r for r in spending.overview(db, TODAY)["rows"]}


def to(db, merchant, target, name=None):  # noqa: F811
    spending.choose(db, merchant, target, next((e.id for e in expenses._all(db) if e.position == name), None))
    db.commit()


# ---- files ----

@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-8", "utf-8-sig", "cp1252"])
def test_george_file_in_any_encoding(encoding):
    f = parse(george(("28.12.2026", "Bäckerei Müller", LANDLORD, "-1.234,56", "a;b"), ("27.12.2026", "X", "", "12", ""), encoding=encoding))
    assert (f.bank, f.iban, f.first_on, f.last_on) == (ERSTE, OWN, date(2026, 12, 27), date(2026, 12, 28))
    b = f.bookings[0]
    assert (b.date, b.amount_eur, b.partner, b.iban, b.text) == (date(2026, 12, 28), -1234.56, "Bäckerei Müller", LANDLORD, "a;b")


def test_george_columns_in_another_order_and_language():
    f = parse(b'Amount,Booking Date,Currency,Partner Name\n"-1,234.50",2026-12-28,EUR,Shop\n-5.00,2026-12-28,USD,Shop\n')
    assert [(b.date, b.amount_eur, b.partner) for b in f.bookings] == [(date(2026, 12, 28), -1234.5, "Shop")] and f.skipped == 1 and f.iban == ""


@pytest.mark.parametrize("text,value", [("-1.234,56", -1234.56), ("1,234.56", 1234.56), ("-1.500", -1500), ("−12,3", -12.3), ("12,00-", -12), ("€ 5", 5)])
def test_money(text, value):
    assert money(text) == pytest.approx(value)


@pytest.mark.parametrize("raw,words", [
    (b"Partnername;Betrag\nX;1,00", "no column Buchungsdatum"), (b"Buchungsdatum;Betrag\n01.01.2026;1,00", "no column Partnername"), (b"", "no bookings"),
    (b"Buchungsdatum;Betrag;Partnername\nsoon;1,00;X", "Line 2"),
    (b"Buchungsdatum;Betrag;Partnername;Eigene IBAN\n01.01.2026;1,00;X;AT611904300234573201\n01.01.2026;1,00;X;AT021100000123456789", "several accounts")])
def test_a_file_that_cant_be_read_says_why(raw, words):
    with pytest.raises(ImportError_, match=words):
        parse(raw)


def tr(day, kind, amount, name="", tid="t", mcc="", iban="", category="CASH"):
    cells = tr_row(day, category, kind, amount=amount, tid=tid).split(",")
    cells[-4:] = [f'"{tid}"', f'"{name}"', f'"{iban}"', '""', f'"{mcc}"'][-4:]
    return ",".join(cells)


def test_trade_republic_reads_payments_only():
    raw = "\n".join([HEADER, tr_row("2026-01-03", "TRADING", "BUY", "FUND", "MSCI World", "IE00B4L5Y983", "10", "100", "-1000", "-1", tid="b"),
                     tr("2026-02-03", "CARD_TRANSACTION", "-6.40", "Billa 77", "p", "5411"), tr("2026-02-04", "CARD_TRANSACTION", "2.00", "Billa 77", "r", "5411"),
                     tr("2026-02-05", "TRANSFER_DIRECT_DEBIT_INBOUND", "-30", "Stromfirma", "d"), tr("2026-02-06", "INTEREST_PAYMENT", "3", tid="i"),
                     tr("2026-02-07", "BENEFITS_SAVEBACK", "1", tid="s"), tr("2026-02-08", "CUSTOMER_INPAYMENT", "500", tid="c")]).encode()
    f = parse(raw)
    assert (f.bank, f.first_on, f.last_on) == (TRADE_REPUBLIC, date(2026, 1, 3), date(2026, 2, 8))
    assert [(b.external_id, b.amount_eur, b.partner, b.mcc) for b in f.bookings] == [("p", -6.4, "Billa 77", "5411"), ("r", 2, "Billa 77", "5411"), ("d", -30, "Stromfirma", "")]


@pytest.mark.parametrize("partner,text,name", [
    ("BILLA DANKT 0412", "", "BILLA"), ("Billa 1177 Wien", "", "BILLA"), ("PAYPAL *HOTEL", "", "PAYPAL HOTEL"), ("AMZN Mktp DE*AB12", "", "AMZN MKTP DE"),
    ("", "POS 12,50 K2 25.11. 17:33 HOFER DANKT 0021", "HOFER"), ("Max Mustermann", "x", "MAX MUSTERMANN"), ("", "123", "UNKNOWN")])
def test_merchant_is_the_same_for_every_branch(partner, text, name):
    assert spending.merchant(partner, text) == name


# ---- planned against real ----

def test_planned_against_real(home):
    assert put(home, YEAR) == {"bank": ERSTE, "added": 84, "duplicates": 0, "skipped": 0, "first_on": "2026-01-02", "last_on": "2026-12-27", "gap_days": 0}
    r = spending.overview(home, TODAY)
    assert r["period"] == {"first": "2026-01-01", "last": "2026-11-01", "months": 11}  # December isn't over
    real = {x["position"]: (x["planned_eur"], x["real_eur"], x["bookings"]) for x in r["rows"]}
    # rent by the word in the booking, groceries by the shop; the coffee house is open, eating out has no booking
    assert real == {"Rent": (1150, 1150, 11), "Groceries": (620, 710.5, 22), "Eating out": (230, None, 0)}
    assert (r["unsorted_eur"], r["other_eur"], r["planned_total_eur"], r["real_total_eur"]) == (20, 0, 2000, 1150 + 710.5 + 230 + 20)
    where = {m["merchant"]: m["target"] for m in r["merchants"]}
    assert where["KAFFEEHAUS MUSTER"] is None
    assert where["ARBEITGEBER"] == where["FLATEXDEGIRO BANK"] == where["ALICE EXAMPLE"] == "IGNORE"  # income, a broker, an own account


def test_choices_are_remembered(home):
    put(home, YEAR)
    to(home, "KAFFEEHAUS MUSTER", "EXPENSE", "Eating out")
    to(home, "BILLA", "OTHER")
    to(home, "ALICE EXAMPLE", "OTHER")
    r = spending.overview(home, TODAY)
    assert rows(home)["Eating out"]["real_eur"] == 20 and rows(home)["Groceries"]["real_eur"] is None
    assert (r["other_eur"], r["unsorted_eur"]) == (810.5, 0)
    to(home, "BILLA", "IGNORE")
    assert spending.overview(home, TODAY)["other_eur"] == 100
    to(home, "BILLA", None)  # the app decides again
    assert rows(home)["Groceries"]["real_eur"] == 710.5
    with pytest.raises(spending.SpendingError):
        spending.choose(home, "NOBODY", "OTHER", None)
    with pytest.raises(spending.SpendingError):
        spending.choose(home, "BILLA", "EXPENSE", 999)


def test_the_same_bookings_are_stored_once(home):
    """Files overlap, and the columns can differ. Two equal payments on one day are two payments."""
    first = [("03.11.2026", "Shop", "", "-5,00", ""), ("03.11.2026", "Shop", "", "-5,00", ""), ("04.11.2026", "Shop", "", "-7,00", "")]
    assert put(home, george(*first))["added"] == 3
    again = put(home, george(*reversed(first), ("05.11.2026", "Shop", "", "-5,00", "with text")))
    assert (again["added"], again["duplicates"]) == (1, 3)
    assert put(home, george(("30.12.2026", "Shop", "", "-1,00", "")))["gap_days"] == 55
    assert home.query(BankAccount).count() == 1


def test_a_refund_lowers_what_was_spent(home):
    put(home, george(*months(1, 11, ("02", "BILLA 1", "", "-100,00", ""), ("28", "BILLA 2", "", "40,00", "Storno"))))
    assert rows(home)["Groceries"]["real_eur"] == 60


def test_only_the_own_share_counts(home):
    rent = next(e for e in expenses._all(home) if e.position == "Rent")
    rent.share = 0.5
    home.commit()
    put(home, YEAR)
    assert (rows(home)["Rent"]["planned_eur"], rows(home)["Rent"]["real_eur"]) == (575, 575)
    rent.paid_whole = False  # the account only pays the own part
    home.commit()
    assert rows(home)["Rent"]["real_eur"] == 1150


def test_a_yearly_bill_in_a_short_period_is_a_twelfth_a_month(home):
    expenses.add(home, "Insurance", "Need", 600, "Y", date(2026, 1, 1))
    home.commit()
    put(home, george(("01.10.2026", "Shop", "", "-1,00", ""), ("15.10.2026", "UNIQA Muster", "", "-660,00", ""), ("30.11.2026", "Shop", "", "-1,00", "")))
    assert rows(home)["Insurance"]["real_eur"] == 55


def test_only_months_that_every_account_covers_count(home):
    put(home, YEAR)
    put(home, "\n".join([HEADER, tr("2026-09-10", "CARD_TRANSACTION", "-999", "Lidl", "a", "5411"), tr("2026-10-10", "CARD_TRANSACTION", "-50", "Lidl", "b", "5411"),
                         tr("2026-12-27", "CARD_TRANSACTION", "-10", "Lidl", "c", "5411")]).encode())
    r = spending.overview(home, TODAY)
    assert r["period"] == {"first": "2026-10-01", "last": "2026-11-01", "months": 2}
    assert rows(home)["Groceries"]["real_eur"] == 735.5


def test_no_full_month_yet(home):
    put(home, george(("10.12.2026", "BILLA", "", "-10,00", "")))
    r = spending.overview(home, TODAY)
    assert r["period"] is None and r["real_total_eur"] == r["planned_total_eur"] and r["merchants"][0]["bookings"] == 1


def test_a_shop_that_could_mean_two_expenses_stays_open(home):
    expenses.add(home, "Food at work", "Want", 100, "M", date(2026, 1, 1))
    home.commit()
    put(home, YEAR)
    assert next(m for m in spending.overview(home, TODAY)["merchants"] if m["merchant"] == "BILLA")["target"] is None


def test_use_the_real_numbers_and_undo(home):
    put(home, YEAR)
    to(home, "KAFFEEHAUS MUSTER", "OTHER")
    ids = {e.position: e.id for e in expenses._all(home)}
    changes = spending.use(home, list(ids.values()), True, TODAY)
    home.commit()
    now = {e.position: expenses.monthly(e, 2026 * 12 + 11) for e in expenses._all(home)}
    assert now == {"Rent": 1150, "Groceries": 710.5, "Eating out": 230, "Everything else": 20}
    r = spending.overview(home, TODAY)
    assert r["other_eur"] == 0 and rows(home)["Everything else"]["real_eur"] == 20 and r["planned_total_eur"] == r["real_total_eur"]
    assert [c["before"] for c in changes] == [None] * 3 and changes[-1]["new"]
    again = spending.use(home, [ids["Groceries"]], False, TODAY)
    assert again[0]["before"] == {"cost_eur": 710.5, "frequency": "M", "reason": "BANK", "start_on": "2026-12-01"}


# ---- the app ----

def test_over_the_api(client):
    e = client.post("/api/expenses", json={"position": "Groceries", "cost_eur": 100}).json()["id"]
    r = client.post("/api/spending/import", files={"file": ("umsatz.csv", YEAR)})
    assert r.status_code == 200 and r.json()["added"] == 84
    assert not any(d["name"] == "umsatz.csv" for d in client.get("/api/documents").json().get("documents", []))
    assert client.put("/api/spending/merchant", json={"merchant": "KAFFEEHAUS MUSTER", "target": "EXPENSE", "expense_id": e}).status_code == 200
    assert client.put("/api/spending/merchant", json={"merchant": "NOBODY", "target": "OTHER"}).status_code == 422
    assert client.put(f"/api/spending/expenses/{e}", json={"paid_whole": False}).json()["rows"][-1]["paid_whole"] is False
    assert client.post("/api/spending/import", files={"file": ("x.csv", b"a;b\n1;2")}).status_code == 422
    client.delete(f"/api/expenses/{e}")
    s = client.get("/api/spending").json()
    assert next(m for m in s["merchants"] if m["merchant"] == "KAFFEEHAUS MUSTER")["target"] is None  # its rule went with the expense
    assert client.delete(f"/api/spending/accounts/{s['accounts'][0]['id']}").json() == {"deleted": True}
    assert client.get("/api/spending").json()["bookings"] == 0


def test_another_person_sees_nothing(home):
    from app.db import user_session
    from sqlalchemy.orm import sessionmaker
    put(home, YEAR)
    to(home, "BILLA", "OTHER")
    home.add(User(name="Bob"))
    home.commit()
    with user_session(2, sessionmaker(bind=home.get_bind())) as bob:
        assert spending.overview(bob, TODAY)["bookings"] == 0
        assert put(bob, YEAR)["added"] == 84
        assert bob.query(SpendRule).count() == 0
        spending.remove_account(bob, bob.query(BankAccount).one())
        bob.commit()
    assert home.query(BankBooking).count() == 84


def test_utf16_without_a_mark():
    assert decode("Betrag;Ä".encode("utf-16-le")) == "Betrag;Ä"
