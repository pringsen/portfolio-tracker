"""flatex exports with made-up figures, in the layout of the real files."""
from datetime import date

import pytest
from conftest import sign_in
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import sessionmaker

from app import history, portfolio, settlement
from app.db import Base, add_missing_columns, user_session
from app.importers import parse_file
from app.ingest import store
from app.models import Broker, OrderSettlement, Transaction, User

FUND, OTHER = "IE0000000001", "US0000000002"
DEPOT_HEAD = "Buchungstag;Valuta;Bezeichnung;ISIN;Nominal (Stk.);;Betrag;;Kurs;;Devisenkurs;TA.-Nr.;Buchungsinformation"
KONTO_HEAD = "Buchungstag;Valuta;Empfänger;Zahlungspfl.;TA.Nr.;Buchungsinformationen;Betrag;"


def depot(*rows):
    """rows: (date, isin, quantity, amount, booking number, text[, currency, rate])"""
    lines = []
    for d, isin, qty, amount, ta, info, *fx in rows:
        ccy, rate = fx or ("EUR", "1,000")
        lines.append(f"{d};{d};SOME FUND;{isin};{qty};Stück;{amount};{ccy};1,00;{ccy};{rate};{ta};{info}")
    return "\n".join([DEPOT_HEAD, *lines])


def konto(*rows):
    return "\n".join([KONTO_HEAD, *(f"{d};{d};;;{ta};{info};{amount};EUR" for d, ta, info, amount in rows)])


BUY = ("10.01.2025", FUND, "1.000", "10.000,00", 101, f"Ausführung ORDER Kauf {FUND} 9001")
OUT = [("01.06.2025", FUND, "-600", "-6.000,00", 201, f"Thesaurierung transparenter Fonds {FUND}"),
       ("01.06.2025", FUND, "-400", "-4.000,00", 202, f"Thesaurierung transparenter Fonds {FUND}")]
IN = [("01.06.2025", FUND, "600", "6.600,00", 203, f"Thesaurierung transparenter Fonds {FUND}"),
      ("01.06.2025", FUND, "400", "4.400,00", 204, f"Thesaurierung transparenter Fonds {FUND}")]
SELL = ("01.09.2025", FUND, "-500", "-6.500,00", 301, f"Ausführung ORDER Verkauf {FUND} 9002")
KONTO = konto(
    ("10.01.2025", 105, f"Ausführung ORDER Kauf {FUND} 9001", "-10.012,00"),
    ("01.06.2025", 205, f"Thesaurierung transparenterFonds {FUND}", "-100,00"),
    ("01.09.2025", 305, f"Ausführung ORDER Verkauf {FUND} 9002", "6.213,00"),  # gain 1,000: KESt 275 + fee 12
)


@pytest.fixture
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 't.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as s:
        user = User(name="x")
        s.add(user)
        s.commit()
    with user_session(user.id, factory) as s:
        yield s


def load(session, *files):
    for f in files:
        store(session, parse_file(f)[1])
        settlement.reconcile(session)


def trade(session, kind):
    return session.scalar(select(Transaction).where(Transaction.type == kind))


def test_german_thousands_and_spreadsheet_decimals():
    assert parse_file(depot(BUY))[1][0].quantity == 1000
    sheet = depot(("10.01.2025", FUND, "2.125", "21.25", 1, "Ausführung ORDER Kauf X 1", "€", "1.00"))
    tx = parse_file(sheet)[1][0]
    assert (tx.quantity, tx.amount_eur) == (2.125, -21.25)


def test_rebooking_changes_cost_not_units(session):
    load(session, depot(BUY, *OUT, *IN))
    h, = portfolio.holdings(session)
    assert (h["quantity"], h["cost_eur"], h["price_eur"]) == (1000, 11000, 10)


@pytest.mark.parametrize("konto_first", [True, False])
def test_fee_and_kest_from_both_files(session, konto_first):
    files = [depot(BUY, *OUT, *IN, SELL), KONTO]
    load(session, *(reversed(files) if konto_first else files))
    assert settlement.warnings(session) == []
    buy, sell = trade(session, "BUY"), trade(session, "SELL")
    assert (buy.fee_eur, buy.tax_estimated) == (12, False)
    assert (sell.fee_eur, sell.tax_withheld_eur, sell.realized_pnl_eur, sell.tax_estimated) == (12, 275, 1000, True)
    r = portfolio.year_report(session, 2025)
    assert (r["fees_eur"], r["tax"]["kest_withheld_eur"], r["tax"]["realized_gains_eur"]) == (24, 375, 1000)
    assert r["tax"]["estimated_split_sales"] == 1 and r["net_deposits_eur"] == 0
    load(session, *files)  # importing again changes nothing
    assert portfolio.year_report(session, 2025) == r


@pytest.mark.parametrize("deducted, gain, paid, expected", [
    (287, 1000, 0, (12, 275)),  # KESt on the whole gain
    (12, 1000, 0, (12, 0)),  # gain offset by earlier losses
    (12, -1000, 0, (12, 0)),  # loss, nothing to pay back
    (-263, -1000, 500, (12, -275)),  # loss, KESt paid back
    (-88, -1000, 100, (12, -100)),  # no more is paid back than was paid this year
    (112, 1000, 0, (7, 105)),  # partly offset: the usual fee, the rest is tax
    (112, None, 0, (7, 105)),  # cost unknown
])
def test_split(deducted, gain, paid, expected):
    assert settlement.split(deducted, gain, paid, 0.275, 7) == expected


def test_cut_off_export_warns_and_an_overlapping_one_completes_it(session):
    load(session, depot(BUY, *OUT, IN[0]), KONTO)
    h, = portfolio.holdings(session)
    assert (h["quantity"], h["cost_eur"]) == (1000, 10000)
    rebooking, orders = settlement.warnings(session)
    assert "01.06.2025" in rebooking and "1 order on 01.09.2025 is in the Kontoumsätze" in orders
    load(session, depot(OUT[1], *IN, SELL))
    h, = portfolio.holdings(session)
    assert (h["quantity"], h["cost_eur"]) == (500, 5500)
    assert settlement.warnings(session) == []


def test_partly_covered_order_gets_no_fee(session):
    second = ("10.01.2025", FUND, "5", "50,00", 111, f"Ausführung ORDER Kauf {FUND} 9001")
    load(session, depot(BUY, second), KONTO)
    assert trade(session, "BUY").fee_eur == 0
    assert any("in the Depotumsätze but missing or incomplete" in w for w in settlement.warnings(session))


def test_account_bookings():
    _, txs = parse_file(konto(
        ("01.02.2025", 1, "", "1.000,00"),
        ("01.02.2025", 2, f"Kauf {FUND} 9001", "300,00"),  # the reference of a transfer, not an order
        ("01.03.2025", 3, f"Erträgnisausschüttung {FUND}", "40,00"),
        ("01.04.2025", 4, "Zinsabschluss  01.01.2025 -31.03.2025", "-30,00"),
        ("01.04.2025", 5, "Zinsabschluss  01.01.2025 -31.03.2025", "0,00"),
        ("01.05.2025", 6, f"Zinszahlung {OTHER}", "20,00"),
    ))
    assert [(t.type, t.amount_eur, t.fee_eur, t.symbol) for t in txs] == [
        ("DEPOSIT", 1000, 0, None), ("DEPOSIT", 300, 0, None), ("DIVIDEND", 40, 0, FUND), ("FEE", -30, 30, None),
        ("INTEREST", 20, 0, OTHER)]


def test_foreign_currency_transfer_uses_closest_rate():
    _, txs = parse_file(depot(("01.02.2025", OTHER, "10", "1.100,00", 1, "WP-Einbuchung", "USD", "1,000"),
                              ("01.03.2025", OTHER, "-10", "-1.210,00", 2, f"Ausführung ORDER Verkauf {OTHER} 1", "USD", "1,100")))
    assert [round(t.amount_eur, 2) for t in txs] == [-1000, 1100] and len(txs.notes) == 1
    assert "counted as EUR" in parse_file(depot(("01.02.2025", OTHER, "10", "1.100,00", 1, "WP-Einbuchung", "USD", "1,000")))[1].notes[0]


def test_transferred_securities_are_no_cash(session):
    moved_in = ("05.01.2025", OTHER, "10", "3.000,00", 90, "WP-Einbuchung")
    moved_out = ("05.02.2025", OTHER, "-4", "-1.200,00", 91, "WP-Ausbuchung")
    load(session, depot(BUY), KONTO)
    balance, before = portfolio.cash(session)[0]["balance_eur"], history.overview(session, date(2025, 12, 31))
    assert balance == -10012 - 100 + 6213
    load(session, depot(moved_in, moved_out))
    assert portfolio.cash(session)[0]["balance_eur"] == balance
    after = history.overview(session, date(2025, 12, 31))
    assert after["put_in_eur"] == before["put_in_eur"] + 1800  # the securities count as put in, not as a gain
    assert after["gain_eur"] == before["gain_eur"]
    # A balance entered by hand gives the same, and later bookings are added to it.
    broker = session.scalar(select(Broker))
    broker.cash_eur, broker.cash_on = balance, date(2025, 12, 24)
    session.commit()
    assert portfolio.cash(session)[0]["balance_eur"] == balance
    assert history.overview(session, date(2025, 12, 31)) == after
    load(session, konto(("28.12.2025", 400, "", "500,00")), depot(("29.12.2025", OTHER, "1", "300,00", 401, "WP-Einbuchung")))
    assert portfolio.cash(session)[0]["balance_eur"] == balance + 500


def test_unknown_depot_rows_are_reported():
    _, txs = parse_file(depot(BUY, ("01.02.2025", FUND, "3.000", "0,00", 9, f"Aktiensplit {FUND}")))
    assert len(txs) == 1 and txs.skipped == {"Aktiensplit": 1}


def test_api_reports_what_is_missing(client, google, monkeypatch):
    monkeypatch.setenv("ALLOWED_EMAILS", "flatex@example.com")
    sign_in(client, google, "flatex@example.com")  # an account of its own, so other tests see no Flatex data

    def upload(content):
        return client.post("/api/integrations/flatex/import", files={"file": ("f.csv", content.encode("cp1252"))}).json()

    r = upload(konto(("10.01.2031", 990105, f"Ausführung ORDER Kauf {FUND} 990001", "-10.012,00")))
    assert r["added"] == 1 and len(r["warnings"]) == 1
    r = upload(depot(("10.01.2031", FUND, "1.000", "10.000,00", 990101, f"Ausführung ORDER Kauf {FUND} 990001")))
    assert r["warnings"] == []
    flatex, = client.get("/api/integrations").json()["integrations"]
    assert flatex["transactions"] == 1 and flatex["warnings"] == []


def test_forget_drops_the_settlements_of_a_broker(session):
    load(session, KONTO)
    settlement.forget(session, session.scalar(select(Broker)))
    assert session.scalar(select(OrderSettlement.id)) is None


def test_adds_new_columns_to_an_existing_database(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    Base.metadata.create_all(engine)
    new = ("cost_eur", "order_ref", "tax_estimated")
    with engine.begin() as conn:
        for c in new:
            conn.execute(text(f"ALTER TABLE transactions DROP COLUMN {c}"))
        conn.execute(text("INSERT INTO users (id, name, picture, is_owner, created_at) VALUES (1, 'x', '', 0, '2025-01-01')"))
        conn.execute(text("INSERT INTO brokers (id, name, source, withholds_kest, user_id) VALUES (1, 'B', 'csv', 1, 1)"))
        conn.execute(text("INSERT INTO transactions (id, broker_id, date, type, quantity, amount_eur, fee_eur, tax_withheld_eur, "
                          "foreign_tax_eur, external_id, user_id) VALUES (1, 1, '2025-01-01', 'DEPOSIT', 0, 5, 0, 0, 0, 'a', 1)"))
    add_missing_columns(engine)
    add_missing_columns(engine)  # second run is a no-op
    assert set(new) <= {c["name"] for c in inspect(engine).get_columns("transactions")}
    with sessionmaker(bind=engine)() as s:
        t = s.get(Transaction, 1)
        assert (t.cost_eur, t.order_ref, t.tax_estimated) == (0, None, False)
