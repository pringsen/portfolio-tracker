"""Demo data so a fresh install shows a filled dashboard. Enabled with SEED_DEMO=true; fills an account at sign-in if it is empty."""
import math
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import expenses
from app.db import current_user_id
from app.models import Asset, Broker, Snapshot, Transaction


def seed_demo(s: Session) -> None:
    if s.scalar(select(Broker.id)):
        return
    flatex = Broker(name="Flatex", source="csv", withholds_kest=True)
    bitpanda = Broker(name="Bitpanda", source="api", withholds_kest=True)
    tr = Broker(name="Trade Republic", source="csv", withholds_kest=True)
    manual = Broker(name="Manual", source="manual", withholds_kest=False)
    s.add_all([flatex, bitpanda, tr, manual])
    s.flush()
    assets = [
        (flatex, Asset(symbol="IE00B3ZW0K18", name="iShares S&P 500 EUR Hedged", asset_class="STOCKS", price_eur=144.7), 194.6, 19100),
        (flatex, Asset(symbol="DE000A0F5UH1", name="iShares STOXX Global Select Div 100", asset_class="STOCKS", price_eur=38.86), 993, 34500),
        (bitpanda, Asset(symbol="BTC", name="Bitcoin", asset_class="CRYPTO", price_eur=44516.15), 1.5635, 38400),
        (bitpanda, Asset(symbol="GOLD", name="Gold, physical", asset_class="METALS", price_eur=3457.05), 18, 43800),
        (manual, Asset(symbol="APARTMENT", name="Apartment share", asset_class="FIXED ASSET", price_eur=50000), 1, 50000),
    ]
    start = date(2024, 1, 15)
    for broker, asset, qty, cost in assets:
        s.add(asset)
        s.flush()
        s.add(Transaction(broker_id=broker.id, date=start, type="DEPOSIT", amount_eur=cost, external_id=f"seed-dep-{asset.symbol}"))
        s.add(Transaction(broker_id=broker.id, asset_id=asset.id, date=start, type="BUY", quantity=qty, amount_eur=-cost, external_id=f"seed-buy-{asset.symbol}"))
    s.add(Transaction(broker_id=flatex.id, asset_id=None, date=date(2026, 6, 15), type="DIVIDEND", amount_eur=1312, tax_withheld_eur=361, external_id="seed-div"))

    s.flush()
    from app.portfolio import holdings

    target = sum(h["value_eur"] for h in holdings(s))
    points, d, invested = [], start, 185800.0
    while d < date.today():
        t = (d - start).days / 365
        points.append((d, 185800 * (1 + 0.42 * math.sin(min(t, 1.9) / 1.9 * math.pi / 2)) - max(0, t - 1.9) * 70000 + 3000 * math.sin(t * 9)))
        d += timedelta(days=7)
    # bend the demo curve so it ends at today's real valuation (no jump to the live snapshot)
    last = points[-1][1]
    for i, (d, v) in enumerate(points):
        f = 1 + (target / last - 1) * i / (len(points) - 1)
        s.merge(Snapshot(user_id=current_user_id(s), date=d, value_eur=round(v * f, 2), net_invested_eur=invested))

    for pos, cat, cost, freq, share, stage in [
        ("Rent", "Rent", 1258, "M", 0.75, "Need"), ("Health", "Insurances", 250, "M", 0.85, "Want"),
        ("Car insurance", "Insurances", 859.2, "Y", 1.0, "Need"), ("Internet & mobile", "Communication", 48.91, "M", 0.6, "Need"),
        ("Groceries", "Misc", 10000, "Y", 0.6, "Need"), ("Travel", "Misc", 5200, "Y", 0.5, "Fun"),
        ("Eating out & leisure", "Misc", 5000, "Y", 0.5, "Fun"), ("Misc", "Misc", 14000, "Y", 0.5, "Want"),
    ]:
        e = expenses.add(s, pos, stage, round(cost * 0.9, 2), freq, date(date.today().year - 2, 1, 1), share, cat)
        for year, part in ((date.today().year - 1, 0.95), (date.today().year, 1)):
            expenses.set_value(s, e, round(cost * part, 2), freq, date(year, 1, 1), "PRICE")
    s.commit()
