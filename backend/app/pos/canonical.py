"""Vendor-neutral canonical POS event representation produced by every adapter."""
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

EVENT_TYPES = ("created", "item_added", "item_voided", "completed", "voided", "deleted", "refunded",
               "discount_applied", "modified", "drawer_open", "no_sale")


@dataclass
class CanonicalItem:
    product_name: str
    quantity: Decimal = Decimal(1)
    line_total_cents: int | None = None
    unit_price_cents: int | None = None
    sku: str | None = None
    line_no: int | None = None
    voided: bool = False
    void_reason: str | None = None

    @property
    def line_key(self) -> str:
        return f"{self.line_no if self.line_no is not None else '-'}:{self.sku or ''}:{self.product_name}"[:200]


@dataclass
class CanonicalEvent:
    event_type: str
    event_time: datetime  # aware UTC, per the POS clock
    event_time_raw: str | None = None
    time_ambiguous: bool = False
    external_transaction_id: str | None = None
    order_id: str | None = None
    location_code: str | None = None
    register_code: str | None = None
    operator_ref: str | None = None
    manager_ref: str | None = None
    created_at: datetime | None = None
    completed_at: datetime | None = None
    payment_method: str | None = None
    gross_cents: int | None = None
    net_cents: int | None = None
    gst_cents: int | None = None
    discount_cents: int | None = None
    refund_cents: int | None = None
    cash_received_cents: int | None = None
    change_given_cents: int | None = None
    amount_cents: int | None = None  # amount most relevant to this event (refund amount, discount, sale total ...)
    reason: str | None = None
    discount_kind: str | None = None
    drawer_event: str | None = None
    items: list[CanonicalItem] = field(default_factory=list)
    discriminator: str = ""
    derived: bool = False  # True when inferred from fields of another record (never invented)
    raw_record_ids: list[int] = field(default_factory=list)
    source_line: int | None = None

    def dedupe_key(self, integration_id: int) -> str:
        anchor = self.external_transaction_id or f"reg:{self.register_code or '-'}"
        return f"{integration_id}:{anchor}:{self.event_type}:{self.event_time.isoformat()}:{self.discriminator}"[:300]
