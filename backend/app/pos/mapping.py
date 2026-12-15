"""Turns source rows (CSV / REST JSON / SQL rows) into canonical events using an admin-defined mapping."""
import hashlib
import json
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from app.core.money import MoneyParseError, parse_money_to_cents
from app.core.timeutil import LocalTimeError, parse_timestamp
from app.pos.canonical import CanonicalEvent, CanonicalItem

# Target fields an administrator can map source columns to.
TARGET_FIELDS: dict[str, str] = {
    "transaction_id": "Transaction ID (required)",
    "order_id": "Order / ticket number",
    "location_id": "Location / store code",
    "register_id": "Register / terminal ID",
    "operator_id": "Operator / staff ID",
    "created_time": "Transaction creation time",
    "completed_time": "Transaction completion time",
    "event_time": "Event time",
    "event_type": "Event type (sale, void, delete, refund, no sale ...)",
    "status": "Transaction status",
    "payment_method": "Payment method",
    "gross_amount": "Gross amount (incl. GST)",
    "net_amount": "Net amount (excl. GST)",
    "gst_amount": "GST amount",
    "discount_amount": "Discount amount",
    "refund_amount": "Refund amount",
    "cash_received": "Cash received / tendered",
    "change_given": "Change given",
    "product_name": "Product name",
    "product_quantity": "Product quantity",
    "product_amount": "Line amount",
    "product_sku": "Product SKU / PLU",
    "deleted_line_item": "Deleted / voided line item flag",
    "void_reason": "Void reason",
    "refund_reason": "Refund reason",
    "discount_reason": "Discount reason",
    "discount_type": "Discount type (manual, promo, staff)",
    "manager_authorization": "Manager authorisation ID",
    "drawer_event": "Cash drawer event",
}

_SUGGEST = {
    "transaction_id": ["transaction id", "transaction_id", "txn id", "txn_id", "trans id", "receipt", "receipt no", "sale id", "docket"],
    "order_id": ["order id", "order_id", "order number", "order no", "ticket", "ticket number"],
    "location_id": ["location", "store", "store id", "site", "location id", "branch"],
    "register_id": ["register", "register id", "terminal", "terminal id", "till", "pos id", "lane"],
    "operator_id": ["operator", "operator id", "staff", "staff id", "employee", "employee id", "cashier", "clerk", "user"],
    "created_time": ["created", "created at", "created_time", "opened", "start time"],
    "completed_time": ["completed", "completed at", "completed_time", "closed", "closed at", "end time", "paid at"],
    "event_time": ["event time", "event_time", "timestamp", "time", "datetime", "date time"],
    "event_type": ["event type", "event_type", "action", "event", "activity"],
    "status": ["status", "state", "transaction status"],
    "payment_method": ["payment method", "payment_method", "tender", "tender type", "payment type", "payment"],
    "gross_amount": ["gross", "gross amount", "total", "amount", "total inc gst", "total_inc_gst"],
    "net_amount": ["net", "net amount", "total ex gst", "subtotal"],
    "gst_amount": ["gst", "gst amount", "tax", "tax amount"],
    "discount_amount": ["discount", "discount amount", "discounts"],
    "refund_amount": ["refund", "refund amount", "refunded"],
    "cash_received": ["cash received", "tendered", "cash tendered", "amount tendered"],
    "change_given": ["change", "change given", "change due"],
    "product_name": ["product", "product name", "item", "item name", "description"],
    "product_quantity": ["qty", "quantity", "product quantity"],
    "product_amount": ["line total", "line amount", "item total", "price", "item price"],
    "product_sku": ["sku", "plu", "product code", "item code"],
    "deleted_line_item": ["deleted line", "line deleted", "item deleted", "item voided", "deleted"],
    "void_reason": ["void reason", "cancel reason"],
    "refund_reason": ["refund reason", "return reason"],
    "discount_reason": ["discount reason"],
    "discount_type": ["discount type", "discount kind"],
    "manager_authorization": ["manager", "manager id", "authorised by", "authorized by", "approver", "manager auth"],
    "drawer_event": ["drawer", "drawer event", "cash drawer"],
}

DEFAULT_EVENT_VALUES = {
    "completed": "completed", "complete": "completed", "paid": "completed", "sale": "completed", "closed": "completed",
    "finalised": "completed", "finalized": "completed", "tendered": "completed",
    "void": "voided", "voided": "voided", "cancelled": "voided", "canceled": "voided", "cancel": "voided",
    "deleted": "deleted", "delete": "deleted", "abandoned": "deleted", "order deleted": "deleted",
    "refund": "refunded", "refunded": "refunded", "return": "refunded", "partially refunded": "refunded",
    "no sale": "no_sale", "no_sale": "no_sale", "nosale": "no_sale",
    "drawer open": "drawer_open", "drawer_open": "drawer_open",
    "item void": "item_voided", "line void": "item_voided", "item_voided": "item_voided", "item deleted": "item_voided",
    "discount": "discount_applied", "discount_applied": "discount_applied",
    "modified": "modified", "modify": "modified", "edit": "modified", "edited": "modified",
    "open": "created", "created": "created", "opened": "created", "item added": "item_added", "item_added": "item_added",
}
CARD_WORDS = ("card", "eftpos", "credit", "debit", "visa", "mastercard", "amex", "tap", "contactless", "paywave")
TRUTHY = {"1", "y", "yes", "true", "t", "deleted", "void", "voided", "x"}


def suggest_mapping(headers: list[str]) -> dict[str, str]:
    norm = {h: h.strip().lower().replace("-", " ").replace("_", " ") for h in headers}
    out: dict[str, str] = {}
    used: set[str] = set()
    for target, aliases in _SUGGEST.items():
        cands = [a.replace("_", " ") for a in aliases]
        for h, n in norm.items():
            if h not in used and n in cands:
                out[target] = h
                used.add(h)
                break
    return out


def normalize_payment_method(value: str | None) -> str | None:
    if not value:
        return None
    v = value.strip().lower()
    if not v:
        return None
    if "cash" in v and any(w in v for w in CARD_WORDS):
        return "mixed"
    if "cash" in v:
        return "cash"
    if any(w in v for w in CARD_WORDS):
        return "card"
    if v in ("mixed", "split"):
        return "mixed"
    return "other"


def _discount_kind(v: str | None) -> str | None:
    if not v:
        return None
    v = v.strip().lower()
    if "staff" in v or "employee" in v:
        return "staff"
    if "promo" in v or "coupon" in v or "voucher" in v or "deal" in v:
        return "promo"
    return "manual"


def row_hash(row: dict) -> str:
    return hashlib.sha256(json.dumps(row, sort_keys=True, default=str).encode()).hexdigest()


@dataclass
class MappingConfig:
    columns: dict[str, str]  # target -> source column
    timezone: str = "Australia/Sydney"
    datetime_format: str | None = None
    ambiguous: str = "earlier"
    amount_unit: str = "dollars"
    event_values: dict[str, str] = field(default_factory=dict)  # source value -> canonical event type
    default_location_code: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "MappingConfig":
        return cls(columns=dict(d.get("columns") or {}), timezone=d.get("timezone") or "Australia/Sydney",
                   datetime_format=d.get("datetime_format") or None, ambiguous=d.get("ambiguous") or "earlier",
                   amount_unit=d.get("amount_unit") or "dollars", event_values=dict(d.get("event_values") or {}),
                   default_location_code=d.get("default_location_code"))

    def validate(self) -> list[str]:
        errs = []
        if "transaction_id" not in self.columns and "drawer_event" not in self.columns:
            errs.append("transaction_id must be mapped")
        if not any(k in self.columns for k in ("event_time", "completed_time", "created_time")):
            errs.append("at least one of event_time, completed_time or created_time must be mapped")
        unknown = set(self.columns) - set(TARGET_FIELDS)
        if unknown:
            errs.append(f"unknown target fields: {sorted(unknown)}")
        return errs

    @property
    def has_lifecycle_columns(self) -> bool:
        return "event_type" in self.columns


class RowError(ValueError):
    pass


@dataclass
class ParsedRow:
    line: int
    raw_record_id: int | None
    tx_id: str | None
    event_type: str
    event_type_explicit: bool
    time_raw: str
    parsed_time: object
    ambiguous: bool
    values: dict


class RowMapper:
    def __init__(self, cfg: MappingConfig):
        self.cfg = cfg
        self.values = {**DEFAULT_EVENT_VALUES, **{k.strip().lower(): v for k, v in cfg.event_values.items()}}

    def _get(self, row: dict, target: str) -> str | None:
        col = self.cfg.columns.get(target)
        if not col:
            return None
        v = row.get(col)
        if v is None:
            return None
        v = str(v).strip()
        return v or None

    def _money(self, row: dict, target: str) -> int | None:
        try:
            return parse_money_to_cents(self._get(row, target), unit=self.cfg.amount_unit)
        except MoneyParseError as exc:
            raise RowError(f"{target}: {exc}") from exc

    def _time(self, raw: str):
        try:
            return parse_timestamp(raw, self.cfg.timezone, self.cfg.datetime_format, ambiguous=self.cfg.ambiguous)
        except LocalTimeError as exc:
            raise RowError(str(exc)) from exc

    def map_event_type(self, value: str | None) -> str | None:
        if value is None:
            return None
        return self.values.get(value.strip().lower())

    def parse_row(self, row: dict, line: int, raw_record_id: int | None) -> ParsedRow:
        tx_id = self._get(row, "transaction_id")
        ev_src = self._get(row, "event_type")
        explicit = ev_src is not None
        ev = self.map_event_type(ev_src)
        if ev_src is not None and ev is None:
            raise RowError(f"unrecognised event type value {ev_src!r}; add it to the value mapping")
        drawer = self._get(row, "drawer_event")
        if ev is None and drawer:
            ev = self.map_event_type(drawer) or "drawer_open"
            explicit = True
        if ev is None:
            st = self._get(row, "status")
            ev = self.map_event_type(st) if st else "completed"
            if st and ev is None:
                raise RowError(f"unrecognised status value {st!r}; add it to the value mapping")
        if not tx_id and ev not in ("no_sale", "drawer_open"):
            raise RowError("missing transaction id")
        time_raw = self._get(row, "event_time")
        if not time_raw:
            time_raw = self._get(row, "completed_time") if ev != "created" else None
        if not time_raw:
            time_raw = self._get(row, "created_time") or self._get(row, "completed_time")
        if not time_raw:
            raise RowError("no event, completion or creation time present")
        pt = self._time(time_raw)
        vals = {
            "order_id": self._get(row, "order_id"), "location_code": self._get(row, "location_id"),
            "register_code": self._get(row, "register_id"), "operator_ref": self._get(row, "operator_id"),
            "manager_ref": self._get(row, "manager_authorization"),
            "payment_method": normalize_payment_method(self._get(row, "payment_method")),
            "gross_cents": self._money(row, "gross_amount"), "net_cents": self._money(row, "net_amount"),
            "gst_cents": self._money(row, "gst_amount"), "discount_cents": self._money(row, "discount_amount"),
            "refund_cents": self._money(row, "refund_amount"), "cash_received_cents": self._money(row, "cash_received"),
            "change_given_cents": self._money(row, "change_given"),
            "void_reason": self._get(row, "void_reason"), "refund_reason": self._get(row, "refund_reason"),
            "discount_reason": self._get(row, "discount_reason"), "drawer_event": drawer,
            "discount_kind": _discount_kind(self._get(row, "discount_type")),
            "product_name": self._get(row, "product_name"), "product_sku": self._get(row, "product_sku"),
            "product_amount": self._money(row, "product_amount"),
            "line_deleted": (self._get(row, "deleted_line_item") or "").lower() in TRUTHY,
        }
        for k in ("created_time", "completed_time"):
            raw = self._get(row, k)
            vals[k] = self._time(raw).utc if raw else None
        q = self._get(row, "product_quantity")
        try:
            vals["quantity"] = Decimal(q) if q else Decimal(1)
        except InvalidOperation as exc:
            raise RowError(f"product_quantity: not a number {q!r}") from exc
        return ParsedRow(line, raw_record_id, tx_id, ev, explicit, time_raw, pt.utc, pt.ambiguous, vals)

    def build_events(self, rows: list[ParsedRow]) -> list[CanonicalEvent]:
        """Group parsed rows (several rows may describe one event's line items) into canonical events."""
        groups: dict[tuple, list[ParsedRow]] = {}
        for r in rows:
            key = (r.tx_id, r.event_type, r.parsed_time, r.values["register_code"] if not r.tx_id else None)
            groups.setdefault(key, []).append(r)
        events: list[CanonicalEvent] = []
        for (tx_id, ev_type, t, _), grp in groups.items():
            first = {}
            for r in grp:
                for k, v in r.values.items():
                    if first.get(k) is None and v is not None:
                        first[k] = v
            items, voided_items = [], []
            for idx, r in enumerate(grp, start=1):
                if r.values["product_name"]:
                    it = CanonicalItem(product_name=r.values["product_name"], quantity=r.values["quantity"],
                                       line_total_cents=r.values["product_amount"], sku=r.values["product_sku"],
                                       line_no=idx, voided=r.values["line_deleted"] or ev_type == "item_voided",
                                       void_reason=r.values["void_reason"] if r.values["line_deleted"] else None)
                    items.append(it)
                    if it.voided and ev_type != "item_voided":
                        voided_items.append((r, it))
            reason = first.get("void_reason") if ev_type in ("voided", "deleted", "item_voided") else \
                first.get("refund_reason") if ev_type == "refunded" else \
                first.get("discount_reason") if ev_type == "discount_applied" else None
            amount = {"refunded": first.get("refund_cents") or first.get("gross_cents"),
                      "discount_applied": first.get("discount_cents"),
                      "item_voided": sum(i.line_total_cents or 0 for i in items) or None}.get(ev_type, first.get("gross_cents"))
            if ev_type in ("drawer_open", "no_sale"):
                amount = first.get("gross_cents")
            base = dict(external_transaction_id=tx_id, order_id=first.get("order_id"),
                        location_code=first.get("location_code") or self.cfg.default_location_code,
                        register_code=first.get("register_code"), operator_ref=first.get("operator_ref"),
                        manager_ref=first.get("manager_ref"), created_at=first.get("created_time"),
                        completed_at=first.get("completed_time"), payment_method=first.get("payment_method"),
                        raw_record_ids=[r.raw_record_id for r in grp if r.raw_record_id],
                        source_line=grp[0].line, time_ambiguous=any(r.ambiguous for r in grp))
            ev = CanonicalEvent(event_type=ev_type, event_time=t, event_time_raw=grp[0].time_raw,
                                gross_cents=first.get("gross_cents"), net_cents=first.get("net_cents"),
                                gst_cents=first.get("gst_cents"), discount_cents=first.get("discount_cents"),
                                refund_cents=first.get("refund_cents"),
                                cash_received_cents=first.get("cash_received_cents"),
                                change_given_cents=first.get("change_given_cents"), amount_cents=amount, reason=reason,
                                drawer_event=first.get("drawer_event"), items=items,
                                discount_kind=first.get("discount_kind") if ev_type == "discount_applied" else None,
                                discriminator=",".join(i.line_key for i in items) if ev_type == "item_voided" else "",
                                **base)
            events.append(ev)
            # A deleted-line flag on a line inside another event is itself a line-void event.
            for r, it in voided_items:
                events.append(CanonicalEvent(event_type="item_voided", event_time=t, event_time_raw=r.time_raw,
                                             amount_cents=it.line_total_cents, reason=it.void_reason, items=[it],
                                             discriminator=it.line_key, derived=True, **{**base, "raw_record_ids": [r.raw_record_id] if r.raw_record_id else []}))
            # Discount / refund amounts on a final transaction record describe real activity in that record.
            if ev_type == "completed" and (first.get("discount_cents") or 0) > 0:
                events.append(CanonicalEvent(event_type="discount_applied", event_time=t, event_time_raw=grp[0].time_raw,
                                             amount_cents=first["discount_cents"], reason=first.get("discount_reason"),
                                             discount_kind=first.get("discount_kind"),
                                             discriminator="from-completed", derived=True, **base))
        return events
