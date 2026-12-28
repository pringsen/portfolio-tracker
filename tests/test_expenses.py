"""Living costs: history, comparison with inflation, import, stress test and the move of old data."""
from datetime import date

import httpx
import pytest
from sqlalchemy import create_engine, inspect, text

from app import cpi, db, expenses
from app.cpi import month_no
from app.freedom import RUNWAY_YEARS, Scenario, runway
from app.models import Base

THIS_MONTH = date.today().replace(day=1)
NOW = month_no(THIS_MONTH)


def ago(months: int) -> str:
    return cpi.month_start(NOW - months).isoformat()[:7]


@pytest.fixture(autouse=True)
def empty(client):
    for e in client.get("/api/expenses").json():
        client.delete(f"/api/expenses/{e['id']}")


def add(client, name="Rent", cost=1000, **more):
    r = client.post("/api/expenses", json={"position": name, "cost_eur": cost, **more})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def put_value(client, expense, cost, month, **more):
    return client.post(f"/api/expenses/{expense}/values", json={"cost_eur": cost, "start_on": month, **more})


def one(client):
    return client.get("/api/expenses/overview").json()["expenses"][0]


# ---- price index ----

def test_index_has_every_month_and_joins_the_series():
    assert sorted(cpi.PUBLISHED) == list(range(cpi.FIRST, cpi.LAST + 1))
    at = lambda y, m: cpi.PUBLISHED[y * 12 + m - 1]  # noqa: E731
    # published rates of change across a new base year
    assert at(2021, 1) / at(2020, 1) - 1 == pytest.approx(0.008, abs=0.001)
    assert at(2026, 1) / at(2025, 1) - 1 == pytest.approx(0.020, abs=0.001)
    assert at(2023, 1) / at(2022, 1) - 1 == pytest.approx(0.112, abs=0.001)


def test_index_goes_on_with_the_assumption():
    assert cpi.index(cpi.LAST, 0.03) == cpi.PUBLISHED[cpi.LAST]
    assert cpi.index(cpi.LAST + 12, 0.03) == pytest.approx(cpi.PUBLISHED[cpi.LAST] * 1.03)


HEAD = "C-VPIZR-0;C-VPICOICOP18_5-0;F-VPIMZBM;F-VPIMZVM;F-VPIMZVJM;F-VPIPZVM;F-VPIPZVJM;F-VPIEFVM;F-VPIEFVJM;F-VPIGEWBM\n"


def feed_text(values, rate="2,90000"):
    rows = [f"VPIZR-{2026 + i // 12}{i % 12 + 1:02};VPICOICOP18-{group};{v:.5f};0;0;0;{rate};0;0;100".replace(".", ",") for i, v in enumerate(values) for group in ("0", "01")]
    return HEAD + "\n".join([*rows, "VPIZR-2026;VPICOICOP18-0;103,00000;0;0;0;3,00000;0;0;100"])


@pytest.fixture
def index_file(monkeypatch, tmp_path):
    monkeypatch.setattr(cpi, "PUBLISHED", dict(cpi.PUBLISHED))
    monkeypatch.setattr(cpi, "LAST", cpi.LAST)
    monkeypatch.setattr(cpi, "RATE", cpi.RATE)
    monkeypatch.setattr(cpi, "DATA_DIR", tmp_path)
    return tmp_path / "cpi.json"


KNOWN = [100.6, 101.4, 102.6, 103.0, 103.1, 103.1, 103.1, 103.7, 103.9, 104.2, 104.0]


def test_new_months_are_fetched_once_a_day_and_kept(index_file, monkeypatch):
    asked = []
    update = cpi.Update(httpx.MockTransport(lambda r: asked.append(1) or httpx.Response(200, text=feed_text([*KNOWN, 104.5, 104.1]))))
    before, last = dict(cpi.PUBLISHED), cpi.LAST
    update.tick()
    update.tick()
    assert len(asked) == 1
    assert cpi.LAST == last + 2 and cpi.PUBLISHED[cpi.LAST] == pytest.approx(104.1 * 1.282)
    assert cpi.last_12_months() == pytest.approx(0.029)
    assert all(cpi.PUBLISHED[no] == pytest.approx(value) for no, value in before.items())
    monkeypatch.setattr(cpi, "PUBLISHED", before)
    monkeypatch.setattr(cpi, "LAST", last)
    cpi.load()  # after a restart
    assert cpi.LAST == last + 2


@pytest.mark.parametrize("text", ["", "<html>Wartung</html>", HEAD, feed_text([*KNOWN, 10.4]), feed_text(KNOWN).replace("VPIZR-202603;", "VPIZR-x;")])
def test_a_broken_feed_changes_nothing(index_file, text):
    before = dict(cpi.PUBLISHED)
    with pytest.raises(ValueError):
        cpi.Update(httpx.MockTransport(lambda r: httpx.Response(200, text=text))).tick()
    assert cpi.PUBLISHED == before and not index_file.exists()


def test_a_shorter_feed_or_broken_file_is_ignored(index_file):
    last = cpi.LAST
    assert not cpi.use(*cpi.parse(feed_text(KNOWN[:5])))
    index_file.write_text("[1")
    cpi.load()
    assert cpi.LAST == last


# ---- history ----

def test_history_against_inflation(client):
    rent = add(client, cost=1000, start_on=ago(24))
    assert put_value(client, rent, 1200, ago(6)).status_code == 200
    e = one(client)
    inflation = float(client.get("/api/settings").json()["inflation"])
    model = 1000 * cpi.index(NOW, inflation) / cpi.index(NOW - 24, inflation)
    assert e["monthly_share_eur"] == 1200 and e["since"][:7] == ago(6)
    assert e["inflation_only_eur"] == pytest.approx(model, abs=0.01)
    assert len(e["spent"]) == len(e["model"]) == 25
    assert e["spent"][:18] == [1000] * 18 and e["spent"][18:] == [1200] * 7
    assert e["model"][0] == 1000 and e["model"][-1] == e["inflation_only_eur"]
    assert e["values"][0]["change"] is None and e["values"][1]["change"] == pytest.approx(0.2)
    assert client.get("/api/expenses/overview").json()["own_inflation"] == pytest.approx(0.2)


def test_period_and_share(client):
    add(client, "Insurance", 1200, frequency="Y", share=0.5)
    add(client, "Broadcasting fee", 90, frequency="Q")
    add(client, "Car tax", 60, frequency="H")
    assert {e["position"]: e["monthly_share_eur"] for e in client.get("/api/expenses").json()} == {"Insurance": 50, "Broadcasting fee": 30, "Car tax": 10}
    assert client.get("/api/expenses/overview").json()["monthly_total_eur"] == 90


def test_change_of_period_compares_monthly_amounts(client):
    e = add(client, "Gym", 50, start_on=ago(5))
    put_value(client, e, 540, ago(1), frequency="Y")
    assert one(client)["values"][1]["change"] == pytest.approx(-0.1)


def test_earlier_value_and_same_month_replaces(client):
    e = add(client, cost=1000)
    put_value(client, e, 900, ago(12))
    put_value(client, e, 950, ago(12), reason="CHOICE")
    assert [(v["cost_eur"], v["start_on"][:7]) for v in one(client)["values"]] == [(950, ago(12)), (1000, ago(0))]


def test_planned_value_counts_only_from_its_month(client):
    e = add(client, cost=1000, start_on=ago(3))
    put_value(client, e, 1100, ago(-2))
    assert one(client)["monthly_share_eur"] == 1000
    add(client, "Kindergarten", 300, start_on=ago(-3))
    assert client.get("/api/expenses/overview").json()["monthly_total_eur"] == 1000


def test_end_and_new_beginning(client):
    e = add(client, cost=100, start_on=ago(36))
    put_value(client, e, 0, ago(24))
    row = one(client)
    assert row["monthly_share_eur"] == 0 == row["inflation_only_eur"]
    put_value(client, e, 200, ago(0))
    row = one(client)
    assert row["inflation_only_eur"] == 200  # compared from the new beginning
    assert row["spent"][12:36] == [0] * 24 == row["model"][12:36]
    assert row["values"][2]["change"] is None


def test_values_that_make_no_sense(client):
    e = add(client, cost=100, start_on=ago(3))
    assert put_value(client, e, 0, ago(3)).status_code == 422
    assert put_value(client, e, 0, ago(9)).status_code == 422
    assert put_value(client, e, 100, "2015-12").status_code == 422
    assert put_value(client, e, 100, ago(-25)).status_code == 422
    assert put_value(client, e, 100, "soon").status_code == 422
    assert put_value(client, e, -1, ago(0)).status_code == 422
    assert put_value(client, 99999, 1, ago(0)).status_code == 404
    assert client.post("/api/expenses", json={"position": " ", "cost_eur": 5}).status_code == 422
    assert client.post("/api/expenses", json={"position": "A", "cost_eur": 0}).status_code == 422
    assert client.post("/api/expenses", json={"position": "A", "cost_eur": 5, "stage": "Luxury"}).status_code == 422
    only = one(client)["values"][0]["id"]
    assert client.delete(f"/api/expenses/{e}/values/{only}").status_code == 422
    put_value(client, e, 0, ago(0))
    assert client.delete(f"/api/expenses/{e}/values/{only}").status_code == 422
    assert len(one(client)["values"]) == 2


def test_edit_and_remove(client):
    e = add(client, cost=100, start_on=ago(3))
    put_value(client, e, 120, ago(1))
    assert client.put(f"/api/expenses/{e}", json={"position": "Flat", "stage": "Nice to have", "share": 0.5}).status_code == 200
    row = one(client)
    assert (row["position"], row["stage"], row["monthly_share_eur"], len(row["values"])) == ("Flat", "Fun", 60, 2)
    assert client.delete(f"/api/expenses/{e}/values/{row['values'][1]['id']}").json() == {"deleted": True}
    assert one(client)["monthly_share_eur"] == 50
    client.delete(f"/api/expenses/{e}")
    assert client.get("/api/expenses/overview").json()["expenses"] == []


# ---- import ----

def upload(client, content, month=None):
    return client.post("/api/expenses/import" + (f"?start_on={month}" if month else ""), files={"file": ("costs.csv", content.encode())})


def test_import_of_the_sheet(client):
    add(client, "Rent", 700)
    csv = ('Position,Category,Cost,Frequency,My Part,Stage\nrent,Housing,"€1,000.00",M,50%,Need\n'
           'Insurance,Safety,"1.258,00 €",Y,"75,00%",Want\nTravel,Fun,2400,Y,,Nice to have\n,,,,,\n')
    r = upload(client, csv, ago(10))
    assert r.json() == {"added": 2, "already_there": 1}
    rows = {e["position"]: e for e in client.get("/api/expenses").json()}
    assert rows["Rent"]["cost_eur"] == 700
    assert rows["Insurance"]["monthly_share_eur"] == pytest.approx(1258 * 0.75 / 12, abs=0.01) and rows["Insurance"]["since"][:7] == ago(10)
    assert rows["Travel"]["stage"] == "Fun" and rows["Travel"]["share"] == 1


@pytest.mark.parametrize("bad", ["Internet,30,W,Want", "Internet,abc,M,Want", "Internet,30,M,Luxury", "Internet,0,M,Want"])
def test_import_stores_all_or_nothing(client, bad):
    r = upload(client, f"Position,Cost,Frequency,Stage\nRent,1000,M,Need\n{bad}\n")
    assert r.status_code == 422 and "Line 3, Internet" in r.json()["detail"]
    assert client.get("/api/expenses").json() == []


def test_import_names_missing_columns(client):
    assert "Frequency or Stage" in upload(client, "Position,Cost\nRent,1000\n").json()["detail"]
    assert upload(client, "").status_code == 422


# ---- stress test ----

def scenario(**more):
    base = dict(start_assets=120_000, monthly_spend=1000, expected_return=0.0, tax_on_yield=0.0, inflation=0.0, monthly_savings=0, start_year=2027)
    return Scenario(**(base | more))


def test_runway():
    r = runway(scenario())
    assert r.months == 120 and r.left[0] == 120_000 and r.left[4] == 108_000
    assert runway(scenario(shock=0.5)).months == 60
    assert runway(scenario(inflation=0.03)).months < 120 < runway(scenario(expected_return=0.05)).months
    forever = runway(scenario(monthly_spend=100, expected_return=0.05))
    assert forever.months is None and len(forever.left) == RUNWAY_YEARS * 4 + 1
    assert runway(scenario(start_assets=0)).months == 0


def test_stress_test_cuts_by_priority(client):
    add(client, "Rent", 1000)
    add(client, "Car", 400, stage="Want")
    add(client, "Travel", 200, stage="Fun")
    r = client.get("/api/stress", params={"want": 0.5, "fun": 1, "drop": 0.3}).json()
    assert r["today"]["monthly_eur"] == 1600 and r["test"]["monthly_eur"] == 1200
    assert r["test"]["by_stage"] == {"Need": 1000, "Want": 200, "Fun": 0}
    assert r["test"]["capital_needed_eur"] < r["today"]["capital_needed_eur"]
    assert client.get("/api/stress", params={"want": 1.5}).status_code == 422
    same = client.get("/api/stress").json()
    assert same["today"] == same["test"]


# ---- scenarios of the projection ----

def test_scenario_next_to_life_as_today(client):
    add(client, "Rent", 1000)
    add(client, "Car", 400, stage="Want")
    add(client, "Travel", 200, stage="Fun")
    same = client.get("/api/scenario").json()
    assert same["test"] == same["today"] and same["goal_year"] > same["scenario"]["start_year"] and not same["placeholder"]
    assert [x["monthly_cost"] for x in same["today"]["steps"].values()] == [1000, 1400, 1600]

    r = client.get("/api/scenario", params={"want": 0.5, "fun": 1, "goal_year": same["goal_year"]}).json()
    assert r["today"] == same["today"]
    assert r["by_stage"] == {"Need": {"today": 1000, "test": 1000}, "Want": {"today": 400, "test": 200}, "Fun": {"today": 200, "test": 0}}
    assert [x["monthly_cost"] for x in r["test"]["steps"].values()] == [1000, 1200, 1200]
    assert r["test"]["monthly_savings"] == r["today"]["monthly_savings"] + 400
    assert r["test"]["capital_needed_today"] < r["today"]["capital_needed_today"]

    kept = client.get("/api/scenario", params={"fun": 1, "invest": False}).json()["test"]
    assert kept["monthly_savings"] == r["today"]["monthly_savings"]
    until = client.get("/api/scenario", params={"fun": 1, "until_independent": True}).json()["test"]
    assert until["steps"]["all"]["monthly_cost"] == 1600 and until["monthly_savings"] == r["today"]["monthly_savings"] + 200


def test_scenario_compares_with_the_saved_savings_and_the_same_markets(client):
    add(client, "Rent", 1000)
    r = client.get("/api/scenario", params={"monthly_savings": 900, "expected_return": 0.05, "shock": 0.3, "goal_year": 1900}).json()
    assert r["test"]["monthly_savings"] == 900 != r["today"]["monthly_savings"]
    assert r["test"]["real_net_return"] == r["today"]["real_net_return"] and r["scenario"]["shock"] == 0.3
    assert list(r["test"]["steps"]) == ["all"]  # needs are everything
    assert r["goal_year"] == r["scenario"]["start_year"] + 1
    assert client.get("/api/scenario", params={"goal_year": 9999}).json()["goal_year"] == r["last_year"]
    assert client.get("/api/scenario", params={"need": 1.5}).status_code == 422


def test_scenario_without_expenses_uses_a_placeholder(client):
    r = client.get("/api/scenario").json()
    assert r["placeholder"] and r["today"]["steps"]["all"]["monthly_cost"] == 3000


# ---- old data ----

def test_old_amounts_become_the_first_value(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/old.db")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE expenses (id INTEGER PRIMARY KEY, position VARCHAR(64) NOT NULL, category VARCHAR(32) NOT NULL, cost_eur FLOAT NOT NULL, "
                          "frequency VARCHAR(1) NOT NULL, share FLOAT NOT NULL, stage VARCHAR(16) NOT NULL, user_id INTEGER NOT NULL)"))
        conn.execute(text("INSERT INTO expenses VALUES (1,'Rent','Rent',1000,'M',1,'Need',7), (2,'Travel','Misc',2400,'Y',0.5,'Nice to have',8)"))
    Base.metadata.create_all(engine)
    for _ in range(2):  # a second start changes nothing
        db.migrate_expense_values(engine)
    with engine.connect() as conn:
        values = conn.execute(text("SELECT user_id, expense_id, start_on, cost_eur, frequency FROM expense_values ORDER BY id")).all()
        stages = conn.execute(text("SELECT stage FROM expenses ORDER BY id")).scalars().all()
    assert [tuple(v) for v in values] == [(7, 1, THIS_MONTH.isoformat(), 1000, "M"), (8, 2, THIS_MONTH.isoformat(), 2400, "Y")]
    assert stages == ["Need", "Fun"]
    assert "cost_eur" not in {c["name"] for c in inspect(engine).get_columns("expenses")}


def test_demo_data(client):
    from app.models import User
    from app.seed import seed_demo
    with db.SessionLocal() as s:
        user = User(name="demo")
        s.add(user)
        s.commit()
    with db.user_session(user.id) as s:
        seed_demo(s)
        rows = expenses.listing(s, 0.03)
    assert rows and all(len(r["values"]) == 3 for r in rows)
