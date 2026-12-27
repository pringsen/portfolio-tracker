"""What holdings cost for the tax office (Austria), next to what they cost for measuring performance.

For stocks and funds both are the same. For coins they differ, see app.portfolio for the performance side:

- Since 1 March 2022 a swap of one coin for another (stablecoins included) is no sale. The coin received takes over the
  cost of the coin given away. app.portfolio counts it as a sale and a purchase at the market price.
- Coins bought until 28 February 2021 ("Altbestand") are generally free of tax. They keep their own cost, outside the average.
  If they are swapped, the coins received are new ones that cost what the old ones were worth on that day.
- Other coins have a moving average cost per coin and account since 2023. Before that, the oldest were used first.
- In doubt the oldest coins leave first, so Altbestand before new coins (KryptowaehrungsVO, § 3).
- Coins that move between the user's accounts keep their cost and date.
- Order fees belong to the cost of coins, and lower what a sale brings. For securities, neither counts (section 27a (4) EStG).
- Rewards cost nothing. Coins whose origin nobody knows count as bought for nothing after February 2021, the most cautious
  assumption, until the user enters what is known (CoinNote).

Gold coins the user owns are tax-free after a year (§ 31 EStG), and wear of a thing is no loss, see app.things.

Simplifications: fees paid in coins just leave, and sales before March 2022 (old law) are not reported. This is an estimate to
prepare the tax return, not tax advice.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import portfolio, things
from app.importers.base import STABLECOINS
from app.models import Asset, AssetClass, Broker, CoinNote, Thing, Transaction, TxType, Wallet

NEW_COINS = date(2021, 3, 1)  # coins bought from this day on are taxed
NEW_LAW = date(2022, 3, 1)  # swaps are no sales, and gains are taxed at the special rate
AVERAGE_COST = date(2023, 1, 1)
BANK_RATE = 0.25  # KESt on interest of bank deposits (section 27a EStG); everything else is taxed at the rate in the settings
SWAP_LOSS = (-0.005, 0.03)  # what a swap may cost, as a share of the coins given away; it can seem to gain a little by rounding
REWARD_SHARE = 0.1  # as in app.performance
UNTAXED = (AssetClass.CASH.value, AssetClass.FIXED.value)
EPS = 1e-9

BOOKED, TRACED, KNOWN, REWARD, ASSUMED = "booked", "traced", "known", "reward", "assumed"


class Invalid(ValueError):
    """Shown to the user."""


@dataclass
class Lot:
    quantity: float
    cost: float
    bought: date | None  # None: unknown
    source: str  # how the cost is known: BOOKED | TRACED (came with a transfer) | KNOWN (entered) | REWARD | ASSUMED

    @property
    def old(self) -> bool:
        return self.bought is not None and self.bought < NEW_COINS

    def part(self, share: float) -> Lot:
        return replace(self, quantity=self.quantity * share, cost=self.cost * share)


@dataclass
class Sale:
    tx: Transaction
    gain: float  # taxed, or a loss that counts
    tax_free: float  # gain on Altbestand
    tax_cost: float  # of the coins that are taxed


@dataclass
class Coins:
    """The result of going through all bookings of coins."""
    lots: dict[tuple[int, int], list[Lot]]  # (broker, asset) -> what is there
    sales: dict[int, Sale]  # by transaction id, since NEW_LAW
    swaps: int
    left: dict[int, list[Lot]] = field(default_factory=dict)  # SELL that led nowhere -> the lots that left
    unknown: dict[int, float] = field(default_factory=dict)  # BUY -> how many of its coins have no known origin
    rewards: set[int] = field(default_factory=set)


def is_bank_interest(t: Transaction) -> bool:
    """Interest on a cash account. It is taxed at its own rate, and losses can't be offset against it (section 27 (8) EStG)."""
    return t.type == TxType.INTEREST.value and t.asset_id is None


def is_coin(asset: Asset) -> bool:
    return asset.asset_class == AssetClass.CRYPTO.value or asset.symbol in STABLECOINS  # those are filed under CASH


def _order_fee(t: Transaction) -> float:
    """The fee if the amount of the trade is without it (flatex, see app.settlement). Elsewhere it may already be in there."""
    return t.fee_eur if t.order_ref else 0.0


def find_swaps(txs: list[Transaction], coins: set[int]) -> portfolio.Links:
    """Swaps of one coin for another at a broker: both sides are booked on one day, for almost the same amount."""
    outs = defaultdict(list)
    for t in txs:
        if t.type == TxType.SELL.value and t.amount_eur > 0 and t.asset_id in coins and t.date >= NEW_LAW:
            outs[t.broker_id, t.date].append(t)
    candidates = []
    for t in txs:
        if t.type != TxType.BUY.value or t.amount_eur >= 0 or t.asset_id not in coins:
            continue
        for o in outs.get((t.broker_id, t.date), ()):
            loss = (o.amount_eur + t.amount_eur) / o.amount_eur
            together = o.external_id.rpartition(":")[0] == t.external_id.rpartition(":")[0] != ""  # one Bitpanda operation
            # Rounding to cents matters for tiny amounts
            if o.asset_id != t.asset_id and (together or SWAP_LOSS[0] - 0.02 / o.amount_eur <= loss <= SWAP_LOSS[1] + 0.02 / o.amount_eur):
                candidates.append((not together, abs(loss), o.id, t.id, o))
    links: portfolio.Links = {}
    used: set[int] = set()
    for _, _, out_id, in_id, o in sorted(candidates, key=lambda c: c[:4]):
        if out_id not in used and in_id not in links:
            links[in_id] = [portfolio.Part(o, 1.0)]
            used.add(out_id)
    return links


def take(lots: list[Lot], quantity: float, day: date) -> list[Lot]:
    """Remove coins from an account and return them as lots. More than there is counts as bought for nothing."""
    out: list[Lot] = []
    rest = quantity
    lots.sort(key=lambda lot: (not lot.old, lot.bought or date.max))
    if day >= AVERAGE_COST:
        new = [lot for lot in lots if not lot.old]
        held, cost = sum(lot.quantity for lot in new), sum(lot.cost for lot in new)
        merged: dict[str, Lot] = {}
        for lot in new:  # at one average cost, only how it is known makes a difference
            if lot.source in merged:
                merged[lot.source].quantity += lot.quantity
                merged[lot.source].bought = merged[lot.source].bought or lot.bought
            else:
                merged[lot.source] = replace(lot)
        for lot in merged.values():
            lot.cost = cost * lot.quantity / held if held > EPS else 0.0
        lots[:] = [lot for lot in lots if lot.old] + list(merged.values())
    first = [lot for lot in lots if lot.old] if day >= AVERAGE_COST else list(lots)
    for lot in first:
        share = min(rest / lot.quantity, 1.0) if lot.quantity > EPS else 1.0
        out.append(lot.part(share))
        rest -= lot.quantity * share
        lot.cost, lot.quantity = lot.cost * (1 - share), lot.quantity * (1 - share)
    if day >= AVERAGE_COST:
        new = [lot for lot in lots if not lot.old]
        held = sum(lot.quantity for lot in new)
        share = min(rest / held, 1.0) if held > EPS else 0.0
        for lot in new:
            out.append(lot.part(share))
            lot.cost, lot.quantity = lot.cost * (1 - share), lot.quantity * (1 - share)
        rest -= held * share
    lots[:] = [lot for lot in lots if lot.quantity > EPS]
    out = [lot for lot in out if lot.quantity > EPS]
    if rest > max(1e-8, quantity * 1e-6):
        out.append(Lot(rest, 0.0, None, ASSUMED))
    return out


def replay(session: Session) -> Coins:
    coins = {a.id for a in session.scalars(select(Asset)) if is_coin(a)}
    wallets = set(session.scalars(select(Wallet.broker_id)))
    notes = {n.transaction_id: n for n in session.scalars(select(CoinNote))}
    txs = [t for t in portfolio._position_changes(session) if t.asset_id in coins and t.type != TxType.REBOOKING.value]
    transfers, swaps = portfolio._transfers(session, txs), find_swaps(txs, coins)
    links = {**transfers, **swaps}
    leaves = portfolio.left_with(links)
    out = Coins(defaultdict(list), {}, len(swaps))
    moving: dict[int, tuple[Transaction, list[Lot]]] = {}
    for t in portfolio._in_transfer_order(txs, links):
        lots = out.lots[t.broker_id, t.asset_id]
        if t.type == TxType.BUY.value and t.id in swaps:
            sale, gone = moving.pop(swaps[t.id][0].left.id, (None, []))
            total = sum(lot.quantity for lot in gone)
            for lot in gone:
                share = lot.quantity / total
                if lot.old:  # new coins, bought for what the old ones were worth
                    lots.append(Lot(t.quantity * share, sale.amount_eur * share, t.date, lot.source))
                else:
                    lots.append(replace(lot, quantity=t.quantity * share))
        elif t.type == TxType.BUY.value and t.amount_eur:
            lots.append(Lot(t.quantity, _order_fee(t) - t.amount_eur, t.date, BOOKED))
        elif t.type == TxType.BUY.value:
            parts = transfers.get(t.id, [])
            held = sum(lot.quantity for lot in lots)
            for p in parts:
                _, gone = moving.pop(p.left.id, (None, []))
                total = sum(lot.quantity for lot in gone)
                lots += [replace(lot, quantity=t.quantity * p.share * lot.quantity / total, source=TRACED if lot.source == BOOKED else lot.source)
                         for lot in gone]
            rest = t.quantity * max(1 - sum(p.share for p in parts), 0.0)
            if rest <= EPS:
                continue
            if t.broker_id not in wallets and rest <= REWARD_SHARE * held:
                out.rewards.add(t.id)
                lots.append(Lot(rest, 0.0, t.date, REWARD))
                continue
            out.unknown[t.id] = rest
            note = notes.get(t.id)
            if note and note.kind == "COST":
                lots.append(Lot(rest, note.cost_eur, note.bought, KNOWN))
            else:
                lots.append(Lot(rest, 0.0, None, ASSUMED))
        else:
            gone = take(lots, t.quantity, t.date)
            if t.id in leaves:
                moving[t.id] = (t, gone)
            elif t.type == TxType.FEE.value:
                continue
            elif not t.amount_eur:
                out.left[t.id] = gone
            elif t.date >= NEW_LAW:
                total = sum(lot.quantity for lot in gone) or 1.0
                worth = {old: (t.amount_eur - _order_fee(t)) * sum(lot.quantity for lot in gone if lot.old is old) / total for old in (True, False)}
                spent = {old: sum(lot.cost for lot in gone if lot.old is old) for old in (True, False)}
                out.sales[t.id] = Sale(t, worth[False] - spent[False], worth[True] - spent[True], spent[False])
    return out


def realised(session: Session, coins: Coins | None = None) -> dict[int, float]:
    """Taxed gain or loss per sale (transaction id), of everything. Sales whose gain nobody knows are missing."""
    coins = coins or replay(session)
    own_things = set(session.scalars(select(Thing.asset_id)))
    _, _, cost = portfolio.replay(session)
    gains = {}
    for t in session.scalars(select(Transaction).where(Transaction.type == TxType.SELL.value)):
        if t.asset is not None and is_coin(t.asset) and t.date >= NEW_LAW:
            continue  # below, unless it was a swap
        if t.realized_pnl_eur is not None:
            gains[t.id] = t.realized_pnl_eur
        elif t.id in cost and t.amount_eur and not is_coin(t.asset) and t.asset.asset_class not in UNTAXED and t.asset_id not in own_things:
            gains[t.id] = t.amount_eur - cost[t.id]  # the file didn't say
    return {**gains, **{key: s.gain for key, s in coins.sales.items()}}


def _lots(lots: list[Lot]) -> list[dict]:
    """Lots as the user should see them: coins of the same kind together, tax-free ones first."""
    def day(pick, group: list[Lot]) -> str | None:
        days = [lot.bought for lot in group if lot.bought]
        return pick(days).isoformat() if days else None

    groups: dict[tuple, list[Lot]] = defaultdict(list)
    for lot in lots:
        groups[not lot.old, lot.source].append(lot)
    return [{"tax_free": not new, "source": source, "quantity": sum(lot.quantity for lot in group), "cost_eur": round(sum(lot.cost for lot in group), 2),
             "bought_from": day(min, group),
             "bought_until": day(max, group)}
            for (new, source), group in sorted(groups.items())]


def positions(session: Session, coins: Coins | None = None, today: date | None = None) -> list[dict]:
    """Every holding with both costs, and the gain that would be taxed if it were sold now."""
    today = today or date.today()
    kinds = {t.asset_id: t.kind for t in session.scalars(select(Thing))}
    coins = coins or replay(session)
    ids = {b.name: b.id for b in session.scalars(select(Broker))}
    assets = {a.symbol: a for a in session.scalars(select(Asset))}
    rows = []
    for h in portfolio.holdings(session):
        a = assets[h["symbol"]]
        lots = coins.lots.get((ids[h["broker"]], a.id), []) if is_coin(a) else None
        row = {k: h[k] for k in ("broker", "symbol", "name", "asset_class", "quantity", "value_eur")} | {"performance_cost_eur": h["cost_eur"]}
        if lots is not None:
            new, old = [lot for lot in lots if not lot.old], [lot for lot in lots if lot.old]
            worth = {id(group): sum(lot.quantity for lot in group) * a.price_eur for group in (new, old)}
            row |= {"tax_cost_eur": round(sum(lot.cost for lot in lots), 2), "lots": _lots(lots),
                    "taxable_gain_eur": round(worth[id(new)] - sum(lot.cost for lot in new), 2),
                    "tax_free_gain_eur": round(worth[id(old)] - sum(lot.cost for lot in old), 2)}
        else:
            taxed = a.asset_class not in UNTAXED
            row |= {"tax_cost_eur": h["cost_eur"], "lots": [], "taxable_gain_eur": h["unrealized_eur"] if taxed else 0.0,
                    "tax_free_gain_eur": 0.0 if taxed else h["unrealized_eur"]}
        kind = kinds.get(a.id)
        if kind == things.GOLD:  # gold itself: tax-free after a year, before that taxed as income, which the app doesn't add up
            free, short = things.gold_gain(session, a, today)
            row |= {"taxable_gain_eur": 0.0, "tax_free_gain_eur": free, "income_gain_eur": short}
        elif kind:
            row |= {"taxable_gain_eur": 0.0, "tax_free_gain_eur": 0.0}  # wear is no loss for the tax office
        rows.append(row)
    return rows


def _open(session: Session, coins: Coins) -> dict:
    """Coins that left for, or arrived from, somewhere the app doesn't know, with what the user said about them."""
    notes = {n.transaction_id: n for n in session.scalars(select(CoinNote))}
    ids = [*coins.left, *coins.unknown]
    txs = {t.id: t for t in session.scalars(select(Transaction).where(Transaction.id.in_(ids)))}

    def row(t: Transaction, quantity: float) -> dict:
        n = notes.get(t.id)
        return {"id": t.id, "date": t.date.isoformat(), "broker": t.broker.name, "symbol": t.asset.symbol, "quantity": quantity,
                "value_now_eur": round(quantity * t.asset.price_eur, 2),
                "note": {"kind": n.kind, "to_id": n.to_id, "cost_eur": n.cost_eur, "bought": n.bought.isoformat() if n.bought else None, "text": n.text} if n else None}

    left = [row(txs[key], txs[key].quantity) | {"tax_cost_eur": round(sum(lot.cost for lot in lots), 2)} for key, lots in coins.left.items()]
    arrived = [row(txs[key], quantity) for key, quantity in coins.unknown.items()]
    sent = [n for n in notes.values() if n.kind == "SENT"]
    linked = []
    for t in session.scalars(select(Transaction).where(Transaction.id.in_([n.transaction_id for n in sent]))):
        to = session.get(Transaction, notes[t.id].to_id)
        linked.append(row(t, t.quantity) | {"to": {"date": to.date.isoformat(), "broker": to.broker.name, "quantity": to.quantity}})
    return {key: sorted(rows, key=lambda r: r["date"]) for key, rows in (("left", left), ("arrived", arrived), ("linked", linked))}


def overview(session: Session, today: date | None = None) -> dict:
    """Tax cost per holding, the tax realised this year, and what selling everything now would add."""
    today = today or date.today()
    coins = replay(session)
    rows = positions(session, coins, today)
    rate = float(portfolio.settings(session)["kest_rate"])
    from app import tax_return  # it builds on this module

    form = tax_return.overview(session, today.year, today, coins)
    figures = form["totals"]
    year = [t for t in session.scalars(select(Transaction).where(Transaction.date >= date(today.year, 1, 1), Transaction.date <= today))]
    paid_out = [t for t in year if t.type in (TxType.DIVIDEND.value, TxType.INTEREST.value) and t.amount_eur > 0]
    # A broker that withholds KESt but doesn't say how much has booked the amount after tax.
    after_tax = [t for t in paid_out if not t.tax_withheld_eur and t.broker.withholds_kest]
    # Losses can lower the tax on gains and distributions of the same year, down to zero, but not that on bank interest.
    so_far = figures["result_eur"]
    open_gain = sum(r["taxable_gain_eur"] for r in rows)
    due = max(so_far, 0.0) * rate
    return {
        "rate": rate,
        "positions": rows,
        "swaps": coins.swaps,
        "open": _open(session, coins),
        "year": {
            "year": today.year,
            **figures,  # as on the tax return, see app.tax_return; a negative balance could come back with it
            "income_after_tax_eur": round(sum(t.amount_eur for t in after_tax), 2),
            "tax_free_eur": round(sum(s.tax_free for s in coins.sales.values() if s.tx.date.year == today.year), 2),
            # Withhold KESt, but don't tell how much: Bitpanda's API
            "withheld_unknown": sorted(o["broker"] for o in form["open"] if o["kind"] == "kest"),
        },
        "if_sold": {
            "taxable_gain_eur": round(open_gain, 2),
            "tax_free_gain_eur": round(sum(r["tax_free_gain_eur"] for r in rows), 2),
            "tax_eur": round(max(so_far + open_gain, 0.0) * rate - due, 2),  # on top of this year's; negative if losses lower it
        },
    }


def set_note(session: Session, t: Transaction, kind: str, cost_eur: float = 0.0, bought: date | None = None, to_id: int | None = None,
             text: str = "") -> None:
    """Record what the user knows about coins that left or arrived. Raises Invalid. Doesn't commit."""
    coins = replay(session)
    if t.id not in (coins.unknown if kind == "COST" else coins.left):
        raise Invalid("Only coins of unknown origin can get a cost." if kind == "COST"
                      else "Only coins that left for an unknown place can be marked as lost or linked.")
    if kind == "SENT":
        to = session.scalar(select(Transaction).where(Transaction.id == to_id)) if to_id in coins.unknown else None
        if to is None or to.asset_id != t.asset_id or to.date < t.date:
            raise Invalid("Choose coins of the same kind that arrived later and whose origin is unknown.")
    if kind == "COST" and (bought is None or bought > t.date):
        raise Invalid("Enter the day on which the coins were bought. It can't be after the day they arrived.")
    session.merge(CoinNote(transaction_id=t.id, kind=kind, cost_eur=round(cost_eur, 2) if kind == "COST" else 0.0,
                           bought=bought if kind == "COST" else None,
                           to_id=to_id if kind == "SENT" else None, text=text.strip()))
