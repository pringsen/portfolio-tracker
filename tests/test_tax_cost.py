"""Tax cost of coins, tracing of collected payments, notes of the user, and the cash account. All figures are made up."""
from datetime import date

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from test_wallets import OTHER, Z0, btc_tx, btc_wallet, net  # noqa: F401  (fixture)

from app import ingest, performance, portfolio, tax_cost, wallets
from app.db import Base, user_session
from app.importers.base import ParsedTx
from app.models import Asset, Broker, CoinOrigin, PriceDay, Transaction, User

TODAY = date(2026, 12, 26)


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as s:
        s.add(User(name="A"))
        s.commit()
    with user_session(1, factory) as s:
        yield s


def book(db, *rows, broker="Exchange", asset_class="CRYPTO", **kw):
    n = db.query(Transaction).count()
    ingest.store(db, [ParsedTx(broker, date.fromisoformat(d), kind, f"{n + i}", symbol=symbol, asset_class=asset_class, quantity=q, amount_eur=eur, **kw)
                      for i, (d, kind, symbol, q, eur) in enumerate(rows)])


def price(db, **eur):
    for symbol, p in eur.items():
        db.query(Asset).filter_by(symbol=symbol).one().price_eur = p
    db.commit()


def tax(db, symbol="BTC", broker="Exchange"):
    return next(p for p in tax_cost.overview(db, TODAY)["positions"] if (p["symbol"], p["broker"]) == (symbol, broker))


def test_swaps_carry_the_cost_through_a_stablecoin(db):
    book(db, ("2023-01-10", "BUY", "BTC", 1, -10_000), ("2024-01-10", "SELL", "BTC", 0.5, 20_000), ("2024-01-10", "BUY", "EURC", 19_900, -19_900),
         ("2024-03-01", "SELL", "EURC", 9_950, 9_950), ("2024-03-01", "BUY", "BTC", 0.1, -9_925))
    price(db, BTC=100_000, EURC=1)
    assert tax(db)["tax_cost_eur"] == 7_500 and tax(db, "EURC")["tax_cost_eur"] == 2_500
    assert tax(db)["performance_cost_eur"] == 14_925
    r = tax_cost.overview(db, TODAY)
    assert r["swaps"] == 2 and not tax_cost.replay(db).sales
    assert r["if_sold"]["tax_eur"] == pytest.approx((60_000 - 7_500 + 9_950 - 2_500) * 0.275)


def test_chain_of_swaps_on_one_day(db):
    book(db, ("2024-01-19", "BUY", "BTC", 0.2, -14_890), ("2024-01-19", "SELL", "USDC", 15_000, 14_900), ("2024-01-19", "BUY", "USDC", 15_000, -14_950),
         ("2024-01-19", "SELL", "ETH", 5, 15_000), ("2023-05-01", "BUY", "ETH", 5, -6_000))
    price(db, BTC=100_000)
    assert tax(db)["tax_cost_eur"] == 6_000


def test_a_sale_for_euros_is_taxed_with_the_average_cost(db):
    book(db, ("2023-01-01", "BUY", "BTC", 1, -10_000), ("2024-01-01", "BUY", "BTC", 1, -30_000), ("2026-05-01", "SELL", "BTC", 1, 50_000))
    price(db, BTC=60_000)
    r = tax_cost.overview(db, TODAY)
    assert r["year"]["gains_eur"] == 30_000 and r["year"]["tax_eur"] == 8_250
    assert tax(db)["tax_cost_eur"] == 20_000
    report = portfolio.year_report(db, 2026)["tax"]
    assert report["realized_gains_eur"] == 30_000


def test_old_coins_leave_first_and_are_free_of_tax(db):
    book(db, ("2020-01-01", "BUY", "BTC", 1, -5_000), ("2022-01-01", "BUY", "BTC", 1, -40_000), ("2026-02-01", "SELL", "BTC", 1.5, 90_000))
    price(db, BTC=50_000)
    year = tax_cost.overview(db, TODAY)["year"]
    assert (year["tax_free_eur"], year["gains_eur"]) == (55_000, 10_000)
    p = tax(db)
    assert p["tax_cost_eur"] == 20_000 and p["taxable_gain_eur"] == 5_000 and [lot["tax_free"] for lot in p["lots"]] == [False]


def test_swapping_old_coins_makes_new_ones_at_their_value(db):
    book(db, ("2020-01-01", "BUY", "BTC", 1, -5_000), ("2024-02-01", "SELL", "BTC", 1, 40_000), ("2024-02-01", "BUY", "ETH", 10, -39_900))
    price(db, ETH=5_000)
    p = tax(db, "ETH")
    assert p["tax_cost_eur"] == 40_000 and p["taxable_gain_eur"] == 10_000 and p["tax_free_gain_eur"] == 0


def test_before_2022_a_swap_was_a_sale(db):
    book(db, ("2021-04-01", "BUY", "BTC", 1, -10_000), ("2021-11-01", "SELL", "BTC", 1, 50_000), ("2021-11-01", "BUY", "ETH", 10, -50_000))
    price(db, ETH=5_000)
    assert tax(db, "ETH")["tax_cost_eur"] == 50_000


def test_rewards_cost_nothing(db):
    book(db, ("2023-01-01", "BUY", "ETH", 1, -2_000), ("2023-06-01", "BUY", "ETH", 0.01, 0))
    price(db, ETH=3_000)
    p = tax(db, "ETH")
    assert p["tax_cost_eur"] == 2_000 and {lot["source"] for lot in p["lots"]} == {"booked", "reward"}
    assert tax_cost.overview(db, TODAY)["open"]["arrived"] == []


class Traced:
    """mempool.space with /tx/<id>, on top of the stand-in for addresses."""

    def __init__(self, net, txs):
        self.net, self.txs, self.asked = net, txs, []

    def __call__(self, request):
        import httpx
        parts = request.url.path.split("/")
        if len(parts) == 4 and parts[2] == "tx":
            self.asked.append(parts[3])
            return httpx.Response(200, json=self.txs[parts[3]])
        return self.net(request)


def collected(db, net, monkeypatch, sats=109_990_000):  # noqa: F811
    """Two withdrawals in 2021 and one payment from elsewhere, collected in a private wallet and sent on in 2025."""
    book(db, ("2020-06-01", "BUY", "BTC", 0.2, -2_000), ("2021-04-01", "BUY", "BTC", 1.8, -90_000),
         ("2021-04-15", "SELL", "BTC", 0.6, 0), ("2021-04-16", "SELL", "BTC", 0.4, 0))
    arrival = btc_tx("all", "2025-03-29", [(OTHER, 60_000_000), (OTHER, 40_000_000), (OTHER, 10_000_000)], [(Z0, sats)], fee=10_000)
    txs = {"all": arrival}
    for n, (vin, day) in enumerate(zip(arrival["vin"], ("2021-04-15", "2021-04-17", "2023-11-23"))):
        vin |= {"txid": f"p{n}", "vout": 0}
        txs[f"p{n}"] = btc_tx(f"p{n}", day, [(OTHER, 9e8)], [(OTHER, vin["prevout"]["value"])])
    net.btc = [arrival]
    fake = Traced(net, txs)
    init = wallets.httpx.MockTransport
    monkeypatch.setattr(wallets.httpx, "MockTransport", lambda _: init(fake))
    w = btc_wallet(db)
    wallets.sync(db, w)
    price(db, BTC=100_000)
    return w, fake


def test_collected_payments_are_traced_to_their_withdrawals(db, net, monkeypatch):  # noqa: F811
    w, fake = collected(db, net, monkeypatch)
    p = tax(db, broker="Ledger")
    lots = {(lot["tax_free"], lot["source"]): lot for lot in p["lots"]}
    # Oldest first: 0.2 from 2020, then 0.8 of the coins of 2021 at 50,000. The fee is spread over all three.
    assert lots[True, "traced"]["quantity"] == pytest.approx(0.2, rel=1e-3) and lots[True, "traced"]["cost_eur"] == 2_000
    assert lots[False, "traced"]["cost_eur"] == 40_000
    assert lots[False, "assumed"]["cost_eur"] == 0 and lots[False, "assumed"]["quantity"] == pytest.approx(0.1, rel=1e-3)
    [open_] = tax_cost.overview(db, TODAY)["open"]["arrived"]
    assert open_["quantity"] == pytest.approx(0.1, rel=1e-3) and tax_cost.overview(db, TODAY)["open"]["left"] == []
    # 1 BTC at the average performance cost of 46,000, and 0.1 at the 50,000 of the day they arrived
    assert p["performance_cost_eur"] == pytest.approx(46_000 + 5_000, abs=5)
    # They never left, so only what came from elsewhere is a payment in 2025
    lines = performance._lines(db, db.query(Asset).all(), TODAY)
    assert [m.day.year for m in next(iter(lines.values())).moves if m.unlinked] == [2025]
    asked = len(fake.asked)
    wallets.sync(db, w)
    assert len(fake.asked) == asked  # read once
    wallets.remove(db, w)
    assert db.query(CoinOrigin).count() == 0


@pytest.mark.parametrize("read_before", [True, False])  # the payments were looked up before or after linking by hand
@pytest.mark.parametrize("by_hand", [[0.6], [0.4], [0.6, 0.4]])
def test_linking_a_part_by_hand_leaves_the_rest_to_tracing(db, net, monkeypatch, by_hand, read_before):  # noqa: F811
    w, _ = collected(db, net, monkeypatch)
    traced = tax(db, broker="Ledger")
    rows = [(c.transaction_id, c.date, c.quantity, c.ref) for c in db.query(CoinOrigin)]
    db.query(CoinOrigin).delete()
    # Almost the 0.6 of the first payment: must not be taken for it once the user has explained that payment
    book(db, ("2021-04-17", "BUY", "BTC", 0.601, -30_000), ("2021-04-18", "SELL", "BTC", 0.601, 0))
    open_ = tax_cost.overview(db, TODAY)["open"]
    assert len(open_["left"]) == 3 and open_["arrived"][0]["quantity"] == pytest.approx(1.0999)
    for r in open_["left"]:
        if r["quantity"] in by_hand:
            tax_cost.set_note(db, db.get(Transaction, r["id"]), "SENT", to_id=open_["arrived"][0]["id"])
            db.commit()
    if read_before:
        db.add_all([CoinOrigin(transaction_id=i, date=day, quantity=q, ref=ref) for i, day, q, ref in rows])
        db.commit()
    wallets.sync(db, w)
    assert db.query(CoinOrigin).count() == 3
    p, open_ = tax(db, broker="Ledger"), tax_cost.overview(db, TODAY)["open"]
    assert p["tax_cost_eur"] == pytest.approx(traced["tax_cost_eur"], abs=1) and p["tax_cost_eur"] == pytest.approx(42_000, abs=1)
    assert p["performance_cost_eur"] == pytest.approx(traced["performance_cost_eur"], abs=20)
    assert [r["quantity"] for r in open_["left"]] == [0.601] and open_["arrived"][0]["quantity"] == pytest.approx(0.1, abs=2e-4)


def test_no_guess_if_part_of_the_payment_went_elsewhere(db, net, monkeypatch):  # noqa: F811
    collected(db, net, monkeypatch, sats=50_000_000)
    assert {lot["source"] for lot in tax(db, broker="Ledger")["lots"]} == {"assumed"}
    assert len(tax_cost.overview(db, TODAY)["open"]["left"]) == 2


def test_lost_coins_and_known_cost(client, db, net, monkeypatch):  # noqa: F811
    collected(db, net, monkeypatch)
    [arrived] = tax_cost.overview(db, TODAY)["open"]["arrived"]
    t = db.get(Transaction, arrived["id"])
    with pytest.raises(tax_cost.Invalid, match="day"):
        tax_cost.set_note(db, t, "COST", 3_000)
    with pytest.raises(tax_cost.Invalid, match="left"):
        tax_cost.set_note(db, t, "LOST")
    tax_cost.set_note(db, t, "COST", 3_000, date(2023, 11, 1), text="other exchange")
    db.commit()
    known = next(lot for lot in tax(db, broker="Ledger")["lots"] if lot["source"] == "known")
    assert known["cost_eur"] == 3_000

    def btc_gain():
        return performance.overview(db, TODAY)["assets"][0]["periods"]["all"]["gain_eur"]
    book(db, ("2026-01-05", "SELL", "BTC", 0.1, 0))
    db.add(PriceDay(asset_id=t.asset_id, date=date(2026, 1, 4), price_eur=90_000, source="LS_DAY"))
    db.commit()
    before = btc_gain()
    lost = tax_cost.overview(db, TODAY)["open"]["left"][0]
    assert lost["tax_cost_eur"] == 5_000
    tax_cost.set_note(db, db.get(Transaction, lost["id"]), "LOST")
    db.commit()
    assert btc_gain() == pytest.approx(before - 9_000)  # what they were worth is gone, not taken out
    assert tax_cost.overview(db, TODAY)["year"]["losses_eur"] == 0  # no deductible loss


def test_coins_that_came_back_can_be_linked_by_hand(db):
    book(db, ("2023-01-01", "BUY", "ETH", 10, -15_000), ("2023-04-14", "SELL", "ETH", 6, 0), ("2023-04-17", "SELL", "ETH", 2, 0),
         ("2024-01-03", "BUY", "ETH", 8.5, 0))
    price(db, ETH=3_000)
    assert tax(db, "ETH")["tax_cost_eur"] == 3_000
    open_ = tax_cost.overview(db, TODAY)["open"]
    [back] = open_["arrived"]
    for o in open_["left"]:
        tax_cost.set_note(db, db.get(Transaction, o["id"]), "SENT", to_id=back["id"])
        db.commit()
    open_ = tax_cost.overview(db, TODAY)["open"]
    assert tax(db, "ETH")["tax_cost_eur"] == 15_000 and len(open_["linked"]) == 2 and open_["left"] == []
    assert open_["arrived"][0]["quantity"] == pytest.approx(0.5)  # e.g. earned in between: no cost
    with pytest.raises(tax_cost.Invalid, match="left"):
        tax_cost.set_note(db, db.get(Transaction, back["id"]), "SENT", to_id=back["id"])


def test_stablecoins_are_coins_even_if_filed_as_cash(db):
    book(db, ("2023-01-10", "BUY", "BTC", 1, -10_000), ("2024-01-10", "SELL", "BTC", 1, 20_000))
    book(db, ("2024-01-10", "BUY", "EURC", 19_900, -19_900), asset_class="CASH")
    price(db, EURC=1)
    assert tax(db, "EURC")["tax_cost_eur"] == 10_000


def test_cash_account_is_a_loan(db):
    ingest.store(db, [
        ParsedTx("Bank", date(2026, 1, 1), "DEPOSIT", "k1", amount_eur=5_000),
        ParsedTx("Bank", date(2026, 1, 2), "BUY", "d1", symbol="ETF", asset_class="STOCKS", quantity=10, amount_eur=-8_000, order_ref="7"),
        ParsedTx("Bank", date(2026, 1, 2), "SETTLEMENT", "k2", symbol="ETF", amount_eur=-8_006, order_ref="7"),
        ParsedTx("Bank", date(2026, 2, 1), "FEE", "k3", amount_eur=-10, fee_eur=10)])
    price(db, ETF=900)
    s = portfolio.summary(db)
    assert (s["assets_eur"], s["loans_eur"], s["cash_eur"], s["net_worth_eur"]) == (9_000, 3_016, 0, 5_984)
    assert portfolio.freedom(db)["scenario"]["start_assets"] == 5_984
    b = db.query(Broker).one()
    b.cash_eur, b.cash_on = -3_100.0, date(2026, 1, 31)
    db.commit()
    assert portfolio.cash(db)[0]["balance_eur"] == -3_110


def test_routes(client):
    client.post("/api/import", files={"file": ("t.csv", "Date,Asset,Platform,Type,Quantity,Fee,Fee Currency,Price,Price Currency,FX Rate,Value EUR,Comment\n"
                                              "01.01.2026,BTC,TaxTest,buy,1,0,EUR,1000,EUR,1,1000,\n01.02.2026,BTC,TaxTest,sell,0.5,0,EUR,0,EUR,1,0,\n")}).raise_for_status()
    open_ = client.get("/api/tax").json()["open"]["left"]
    assert open_, client.get("/api/tax").text
    url = f"/api/transactions/{open_[0]['id']}/note"
    assert client.put(url, json={"kind": "COST"}).status_code == 422
    assert client.put(url, json={"kind": "LOST", "text": "keys gone"}).json()["open"]["left"][0]["note"]["text"] == "keys gone"
    assert client.delete(url).json()["open"]["left"][0]["note"] is None
    assert client.put("/api/transactions/999999/note", json={"kind": "LOST"}).status_code == 404
    b = next(b for b in client.get("/api/brokers").json() if b["name"] == "TaxTest")
    assert client.patch(f"/api/brokers/{b['id']}", json={"cash_eur": 5}).status_code == 422
    assert client.patch(f"/api/brokers/{b['id']}", json={"cash_eur": 5, "cash_on": "2026-03-01"}).json()["cash_now_eur"] == 5
    assert client.patch(f"/api/brokers/{b['id']}", json={"cash_eur": None}).json()["cash_now_eur"] is None


def test_bank_interest_has_its_own_rate_and_no_losses_against_it(db):
    book(db, ("2026-01-01", "BUY", "BTC", 1, -2_000), ("2026-02-01", "SELL", "BTC", 1, 1_000))
    ingest.store(db, [ParsedTx("Exchange", date(2026, 3, 1), "INTEREST", "i1", amount_eur=400), ParsedTx("Exchange", date(2026, 3, 1), "DIVIDEND", "i2", symbol="ETF", asset_class="STOCKS", amount_eur=300)])
    broker = db.query(Broker).one()
    broker.withholds_kest = False
    db.commit()
    y = tax_cost.overview(db, TODAY)["year"]
    assert (y["income_eur"], y["bank_interest_eur"], y["tax_eur"]) == (300, 400, 100)
    t = portfolio.year_report(db, 2026)["tax"]
    assert (t["to_declare_eur"], t["bank_interest_to_declare_eur"], t["estimated_kest_due_eur"]) == (-700, 400, 100)
    assert (t["dividends_eur"], t["bank_interest_eur"]) == (300, 400)
