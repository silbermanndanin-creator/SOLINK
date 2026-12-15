"""Synthetic POS event-stream generator for development and demonstration.

Produces rows in a generic event-stream CSV layout which are then imported through the normal
CSV mapping -> raw record -> event log -> rules pipeline. ALL OUTPUT IS SYNTHETIC DEMONSTRATION DATA.
"""
import random
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.core.money import gst_from_inclusive_cents

MENU = [  # (name, price_cents, weight)
    ("1/4 Chicken & Chips", 1490, 18), ("1/2 Chicken", 1350, 10), ("Whole Chicken", 2290, 9),
    ("Chicken Burger", 1190, 12), ("Chicken Wrap", 1250, 10), ("Chicken Schnitzel Roll", 1290, 6),
    ("Large Chips", 650, 14), ("Small Chips", 450, 10), ("Greek Salad", 990, 6), ("Coleslaw", 550, 7),
    ("Potato Salad", 600, 5), ("Garden Salad", 890, 4), ("Gravy", 200, 6), ("Garlic Sauce", 150, 6),
    ("Soft Drink 600ml", 480, 12), ("Water 600ml", 350, 5), ("Family Pack", 4990, 4), ("Rotisserie Lunch Box", 1590, 6),
]
CATERING = [("Catering Platter - 10 people", 18900), ("Catering Salad Bowl - Large", 6500), ("Catering Chicken Box - 20 pieces", 9900)]
COLUMNS = ["txn_id", "order_no", "store", "terminal", "staff_id", "event", "event_time", "payment", "total", "gst",
           "discount", "discount_type", "refund_amount", "cash_tendered", "change", "item", "qty", "line_total",
           "item_deleted", "reason", "manager_id"]


def money(c: int | None) -> str:
    if c is None:
        return ""
    return f"{'-' if c < 0 else ''}{abs(c) // 100}.{abs(c) % 100:02d}"


@dataclass
class SimConfig:
    store_code: str
    registers: list[str]
    operators_am: list[str]
    operators_pm: list[str]
    managers: list[str]
    daily_min: int = 500
    daily_max: int = 600
    catering_register: str | None = None
    tz: str = "Australia/Sydney"
    open_time: time = time(10, 0)
    close_time: time = time(21, 0)
    anomaly_operator: str | None = None  # synthetic scenario: one operator deletes cash orders unusually often
    prefix: str = "D"


def _hour_weights():
    # 10:00 .. 20:59 ; lunch and dinner peaks
    return {10: 3, 11: 9, 12: 14, 13: 10, 14: 5, 15: 4, 16: 5, 17: 10, 18: 13, 19: 9, 20: 4}


class Simulator:
    def __init__(self, cfg: SimConfig, seed: int = 42):
        self.cfg = cfg
        self.rng = random.Random(seed)
        self.tz = ZoneInfo(cfg.tz)
        self.seq = 0

    def _ts(self, local_dt: datetime) -> str:
        return local_dt.strftime("%Y-%m-%d %H:%M:%S")

    def _row(self, **kw) -> dict:
        r = {c: "" for c in COLUMNS}
        r["store"] = self.cfg.store_code
        for k, v in kw.items():
            r[k] = "" if v is None else str(v)
        return r

    def _basket(self, catering: bool) -> list[tuple[str, int, int]]:
        if catering:
            n = self.rng.randint(1, 3)
            return [(name, price, self.rng.randint(1, 3)) for name, price in self.rng.sample(CATERING, n)]
        names = [m[0] for m in MENU]
        weights = [m[2] for m in MENU]
        prices = {m[0]: m[1] for m in MENU}
        k = self.rng.choices([1, 2, 3, 4, 5, 6], weights=[18, 30, 25, 15, 8, 4])[0]
        picks: dict[str, int] = {}
        for name in self.rng.choices(names, weights=weights, k=k):
            picks[name] = picks.get(name, 0) + 1
        return [(n, prices[n], q) for n, q in picks.items()]

    def day_rows(self, day: date, until: datetime | None = None) -> list[dict]:
        cfg, rng = self.cfg, self.rng
        rows: list[dict] = []
        n = rng.randint(cfg.daily_min, cfg.daily_max)
        if day.weekday() >= 5:
            n = int(n * 1.1)
        hw = _hour_weights()
        hours = rng.choices(list(hw), weights=list(hw.values()), k=n)
        starts = sorted(datetime.combine(day, time(h, rng.randint(0, 59), rng.randint(0, 59)), tzinfo=self.tz) for h in hours)
        front = [r for r in cfg.registers if r != cfg.catering_register]
        # Occasional late transactions after close (to exercise the trading-hours rule)
        if rng.random() < 0.15:
            starts.append(datetime.combine(day, time(21, rng.randint(10, 45), rng.randint(0, 59)), tzinfo=self.tz))
        for start in starts:
            if until and start > until:
                break
            self.seq += 1
            catering = cfg.catering_register is not None and rng.random() < 0.02
            reg = cfg.catering_register if catering else rng.choice(front)
            ops = cfg.operators_am if start.hour < 15 else cfg.operators_pm
            op = ops[(cfg.registers.index(reg) + day.toordinal()) % len(ops)] if rng.random() < 0.85 else rng.choice(ops)
            txn = f"{cfg.prefix}{day.strftime('%y%m%d')}-{self.seq:05d}"
            order = str(100 + (self.seq % 900))
            basket = self._basket(catering)
            subtotal = sum(p * q for _, p, q in basket)
            pay = "Cash" if rng.random() < (0.12 if catering else 0.22) else rng.choice(["EFTPOS", "Visa", "Mastercard", "Amex"])
            is_cash = pay == "Cash"
            t_created = start
            # line items on the created event
            for name, price, qty in basket:
                rows.append(self._row(txn_id=txn, order_no=order, terminal=reg, staff_id=op, event="CREATED",
                                      event_time=self._ts(t_created), payment=pay, item=name, qty=qty,
                                      line_total=money(price * qty)))
            # Deleted (abandoned) orders: never completed
            p_delete = 0.008
            if cfg.anomaly_operator and op == cfg.anomaly_operator and is_cash:
                p_delete = 0.10
            if rng.random() < p_delete:
                t_del = t_created + timedelta(seconds=rng.randint(20, 240))
                rows.append(self._row(txn_id=txn, order_no=order, terminal=reg, staff_id=op, event="ORDER DELETED",
                                      event_time=self._ts(t_del), payment=pay, total=money(subtotal),
                                      reason=rng.choice(["Customer changed mind", "Duplicate order", "", "Wrong order"]),
                                      manager_id=rng.choice(cfg.managers) if rng.random() < 0.3 else ""))
                continue
            # Item void before completion
            voided = None
            t_last = t_created
            if len(basket) > 1 and rng.random() < 0.03:
                voided = basket[-1]
                basket = basket[:-1]
                rows.append(self._row(txn_id=txn, order_no=order, terminal=reg, staff_id=op, event="ITEM VOID",
                                      event_time=self._ts(t_last := t_created + timedelta(seconds=rng.randint(5, 60))),
                                      item=voided[0], qty=voided[2], line_total=money(voided[1] * voided[2]),
                                      reason=rng.choice(["Out of stock", "Customer request", "Keyed in error"])))
                subtotal = sum(p * q for _, p, q in basket)
            # Discounts
            disc, dtype, dmgr = 0, "", ""
            if rng.random() < 0.03:
                pct = rng.choice([10, 10, 10, 15, 15, 20, 20, 25, 30, 50])
                disc = (subtotal * pct // 100) // 10 * 10
                dtype = rng.choice(["Staff meal", "Manual", "Promo voucher", "Manual"])
                dmgr = rng.choice(cfg.managers) if (pct >= 20 and rng.random() < 0.7) else ""
            gross = subtotal - disc
            if is_cash:
                gross = (gross + 2) // 5 * 5  # Australian cash rounding to 5c
            gst = gst_from_inclusive_cents(gross)
            t_done = t_last + timedelta(seconds=rng.randint(25, 150))
            tendered = change = None
            if is_cash:
                note = next((n for n in (500, 1000, 2000, 5000, 10000, 20000, 50000) if n >= gross), gross)
                tendered = rng.choice([gross, note]) if gross % 500 else gross
                change = tendered - gross
            rows.append(self._row(txn_id=txn, order_no=order, terminal=reg, staff_id=op, event="COMPLETED",
                                  event_time=self._ts(t_done), payment=pay, total=money(gross), gst=money(gst),
                                  discount=money(disc) if disc else "", discount_type=dtype,
                                  cash_tendered=money(tendered), change=money(change), manager_id=dmgr))
            # Post-completion void
            if rng.random() < 0.004:
                rows.append(self._row(txn_id=txn, order_no=order, terminal=reg, staff_id=op, event="VOID",
                                      event_time=self._ts(t_done + timedelta(seconds=rng.randint(30, 900))),
                                      payment=pay, total=money(gross), reason=rng.choice(["Payment declined", "Wrong order", "Test"]),
                                      manager_id=rng.choice(cfg.managers) if rng.random() < 0.6 else ""))
                continue
            # Refunds
            if rng.random() < 0.006:
                amt = gross if rng.random() < 0.6 else max(200, gross // 2 // 10 * 10)
                rows.append(self._row(txn_id=txn, order_no=order, terminal=reg, staff_id=rng.choice(ops), event="REFUND",
                                      event_time=self._ts(t_done + timedelta(minutes=rng.randint(4, 90))), payment=pay,
                                      refund_amount=money(amt),
                                      reason=rng.choice(["Cold food", "Missing item", "Wrong order", "Customer complaint"]),
                                      manager_id=rng.choice(cfg.managers) if rng.random() < 0.75 else ""))
        # No-sale drawer openings
        for reg in front:
            for _ in range(rng.randint(1, 4)):
                t = datetime.combine(day, time(rng.randint(10, 20), rng.randint(0, 59), rng.randint(0, 59)), tzinfo=self.tz)
                if until and t > until:
                    continue
                ops = cfg.operators_am if t.hour < 15 else cfg.operators_pm
                rows.append(self._row(terminal=reg, staff_id=rng.choice(ops), event="NO SALE", event_time=self._ts(t),
                                      reason=rng.choice(["Change for float", "", "Coin roll", ""])))
        return rows


DEMO_MAPPING = {
    "columns": {"transaction_id": "txn_id", "order_id": "order_no", "location_id": "store", "register_id": "terminal",
                "operator_id": "staff_id", "event_type": "event", "event_time": "event_time", "payment_method": "payment",
                "gross_amount": "total", "gst_amount": "gst", "discount_amount": "discount", "discount_type": "discount_type",
                "refund_amount": "refund_amount", "cash_received": "cash_tendered", "change_given": "change",
                "product_name": "item", "product_quantity": "qty", "product_amount": "line_total",
                "deleted_line_item": "item_deleted", "void_reason": "reason", "refund_reason": "reason",
                "discount_reason": "reason", "manager_authorization": "manager_id"},
    "timezone": "Australia/Sydney", "amount_unit": "dollars", "ambiguous": "earlier",
    "event_values": {"ORDER DELETED": "deleted", "ITEM VOID": "item_voided", "NO SALE": "no_sale"},
}
FULL_CAPS = ["completed_transactions", "line_items", "deletion_events", "void_events", "line_void_events",
             "refund_events", "discount_events", "drawer_events", "manager_auth", "operator_ids", "reconciliation",
             "modification_events"]
