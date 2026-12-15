"""POS integrations, raw records, normalized transactions and the append-only event log."""
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (BigInteger, Boolean, CheckConstraint, Date, ForeignKey, Index, Integer, Numeric, String, Text,
                        UniqueConstraint)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models.base import created_at_col, org_fk, pk, tstz

# Capabilities a POS source can declare. Rules are only enabled when their requirements are met.
POS_CAPABILITIES = {
    "completed_transactions": "Completed sale records",
    "line_items": "Line-item detail (products, quantities)",
    "deletion_events": "Deleted / abandoned order events",
    "void_events": "Whole-transaction void events",
    "line_void_events": "Individual line-item void events",
    "refund_events": "Refund events",
    "discount_events": "Discount details",
    "drawer_events": "Cash drawer open / no-sale events",
    "manager_auth": "Manager authorisation identifiers",
    "operator_ids": "Operator (staff) identifiers",
    "reconciliation": "End-of-shift cash count / reconciliation",
    "modification_events": "Post-completion modification events",
}


class PosIntegration(Base):
    __tablename__ = "pos_integrations"
    id: Mapped[int] = pk()
    organisation_id: Mapped[int] = org_fk()
    location_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("locations.id", ondelete="SET NULL"))
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)  # csv|folder|webhook|rest|database|simulator
    # final_only: only final completed transactions are exported (history/deletions NOT detectable)
    # event_stream: lifecycle events (deletions, voids, modifications) are exported
    export_mode: Mapped[str] = mapped_column(String(20), nullable=False, default="final_only")
    capabilities: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    config: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)  # mapping, tz, formats (no secrets)
    secret_enc: Mapped[str | None] = mapped_column(Text)  # webhook secret / API credentials (encrypted)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_sync_at: Mapped[datetime | None] = tstz()
    last_cursor: Mapped[str | None] = mapped_column(Text)
    is_demo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = created_at_col()
    __table_args__ = (CheckConstraint("export_mode in ('final_only','event_stream')", name="ck_integration_mode"),)


class PosImportJob(Base):
    __tablename__ = "pos_import_jobs"
    id: Mapped[int] = pk()
    organisation_id: Mapped[int] = org_fk()
    integration_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("pos_integrations.id", ondelete="CASCADE"), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="pending")  # uploaded|pending|running|completed|failed|completed_with_errors
    source_name: Mapped[str | None] = mapped_column(String(255))
    source_path: Mapped[str | None] = mapped_column(Text)
    file_sha256: Mapped[str | None] = mapped_column(String(64))
    rows_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rows_inserted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rows_duplicate: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rows_failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    events_created: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    exceptions_created: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    errors: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    warnings: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = created_at_col()
    started_at: Mapped[datetime | None] = tstz()
    finished_at: Mapped[datetime | None] = tstz()


class RawPosRecord(Base):
    """Verbatim source records, kept separate from normalized data."""
    __tablename__ = "raw_pos_records"
    __table_args__ = (UniqueConstraint("integration_id", "record_hash", name="uq_raw_record"),)
    id: Mapped[int] = pk()
    organisation_id: Mapped[int] = org_fk()
    integration_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("pos_integrations.id", ondelete="CASCADE"), nullable=False)
    import_job_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("pos_import_jobs.id", ondelete="SET NULL"), index=True)
    record_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    source_line: Mapped[int | None] = mapped_column(Integer)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="normalized")  # normalized|failed
    error: Mapped[str | None] = mapped_column(Text)
    received_at: Mapped[datetime] = created_at_col()


class Transaction(Base):
    __tablename__ = "transactions"
    __table_args__ = (
        UniqueConstraint("integration_id", "external_id", name="uq_tx_integration_external"),
        Index("ix_tx_org_loc_completed", "organisation_id", "location_id", "completed_at"),
        Index("ix_tx_register_completed", "register_id", "completed_at"),
        Index("ix_tx_external_id", "external_id"),
        Index("ix_tx_operator", "organisation_id", "operator_ref"),
    )
    id: Mapped[int] = pk()
    organisation_id: Mapped[int] = org_fk()
    location_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("locations.id", ondelete="CASCADE"), nullable=False)
    register_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("registers.id", ondelete="SET NULL"))
    integration_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("pos_integrations.id", ondelete="CASCADE"), nullable=False)
    external_id: Mapped[str] = mapped_column(String(120), nullable=False)
    order_id: Mapped[str | None] = mapped_column(String(120))
    operator_ref: Mapped[str | None] = mapped_column(String(120))
    # open|completed|voided|deleted|refunded|partially_refunded
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="open")
    transaction_type: Mapped[str] = mapped_column(String(20), nullable=False, default="sale")  # sale|refund|no_sale
    payment_method: Mapped[str | None] = mapped_column(String(20))  # cash|card|mixed|other
    gross_cents: Mapped[int | None] = mapped_column(BigInteger)
    net_cents: Mapped[int | None] = mapped_column(BigInteger)
    gst_cents: Mapped[int | None] = mapped_column(BigInteger)
    discount_cents: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    refund_cents: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    cash_received_cents: Mapped[int | None] = mapped_column(BigInteger)
    change_given_cents: Mapped[int | None] = mapped_column(BigInteger)
    started_at: Mapped[datetime | None] = tstz()
    completed_at: Mapped[datetime | None] = tstz()
    first_event_at: Mapped[datetime] = tstz(nullable=False)  # normalized time of earliest event (sort key)
    ingested_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime | None] = tstz()
    is_demo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    items: Mapped[list["TransactionItem"]] = relationship(back_populates="transaction", order_by="TransactionItem.line_no",
                                                          cascade="all, delete-orphan")


class TransactionItem(Base):
    __tablename__ = "transaction_items"
    __table_args__ = (UniqueConstraint("transaction_id", "line_key", name="uq_item_line"),)
    id: Mapped[int] = pk()
    transaction_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("transactions.id", ondelete="CASCADE"), nullable=False, index=True)
    line_no: Mapped[int] = mapped_column(Integer, nullable=False)
    line_key: Mapped[str] = mapped_column(String(200), nullable=False)
    product_name: Mapped[str] = mapped_column(String(200), nullable=False)
    sku: Mapped[str | None] = mapped_column(String(80))
    quantity: Mapped[Decimal] = mapped_column(Numeric(12, 3), nullable=False, default=Decimal(1))
    unit_price_cents: Mapped[int | None] = mapped_column(BigInteger)
    line_total_cents: Mapped[int | None] = mapped_column(BigInteger)
    is_voided: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    voided_at: Mapped[datetime | None] = tstz()
    void_reason: Mapped[str | None] = mapped_column(Text)
    transaction: Mapped[Transaction] = relationship(back_populates="items")


class TransactionEvent(Base):
    """Append-only lifecycle log. Rows are never updated or deleted by application code."""
    __tablename__ = "transaction_events"
    __table_args__ = (
        UniqueConstraint("organisation_id", "dedupe_key", name="uq_txevent_dedupe"),
        Index("ix_txevent_loc_time", "organisation_id", "location_id", "normalized_event_time"),
        Index("ix_txevent_register_time", "register_id", "normalized_event_time"),
        Index("ix_txevent_type_time", "organisation_id", "event_type", "normalized_event_time"),
    )
    id: Mapped[int] = pk()
    organisation_id: Mapped[int] = org_fk()
    location_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("locations.id", ondelete="CASCADE"), nullable=False)
    register_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("registers.id", ondelete="SET NULL"))
    transaction_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("transactions.id", ondelete="CASCADE"), index=True)
    raw_record_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("raw_pos_records.id", ondelete="SET NULL"))
    # created|item_added|item_voided|completed|voided|deleted|refunded|discount_applied|modified|drawer_open|no_sale
    event_type: Mapped[str] = mapped_column(String(30), nullable=False)
    source_event_time_raw: Mapped[str | None] = mapped_column(String(80))  # exactly as supplied by the POS
    source_event_time: Mapped[datetime] = tstz(nullable=False)  # parsed, in UTC, POS clock
    ingested_at: Mapped[datetime] = created_at_col()  # when StoreVision received it
    normalized_event_time: Mapped[datetime] = tstz(nullable=False)  # POS time corrected by register clock offset
    time_ambiguous: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    amount_cents: Mapped[int | None] = mapped_column(BigInteger)
    payment_method: Mapped[str | None] = mapped_column(String(20))
    operator_ref: Mapped[str | None] = mapped_column(String(120))
    manager_ref: Mapped[str | None] = mapped_column(String(120))
    reason: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    dedupe_key: Mapped[str] = mapped_column(String(300), nullable=False)
    is_demo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (UniqueConstraint("transaction_id", "method", "line_key", name="uq_payment"),)
    id: Mapped[int] = pk()
    transaction_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("transactions.id", ondelete="CASCADE"), nullable=False, index=True)
    method: Mapped[str] = mapped_column(String(20), nullable=False)  # cash|card|other
    line_key: Mapped[str] = mapped_column(String(80), nullable=False, default="1")
    amount_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    tendered_cents: Mapped[int | None] = mapped_column(BigInteger)
    change_cents: Mapped[int | None] = mapped_column(BigInteger)
    # Only a scheme name / masked reference may be stored. Full PAN and CVV are never stored.
    card_scheme: Mapped[str | None] = mapped_column(String(20))


class Refund(Base):
    __tablename__ = "refunds"
    id: Mapped[int] = pk()
    transaction_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("transactions.id", ondelete="CASCADE"), nullable=False, index=True)
    event_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("transaction_events.id", ondelete="SET NULL"), unique=True)
    amount_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    method: Mapped[str | None] = mapped_column(String(20))
    reason: Mapped[str | None] = mapped_column(Text)
    manager_ref: Mapped[str | None] = mapped_column(String(120))
    occurred_at: Mapped[datetime] = tstz(nullable=False)


class Discount(Base):
    __tablename__ = "discounts"
    id: Mapped[int] = pk()
    transaction_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("transactions.id", ondelete="CASCADE"), nullable=False, index=True)
    event_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("transaction_events.id", ondelete="SET NULL"), unique=True)
    amount_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False, default="manual")  # manual|promo|staff
    reason: Mapped[str | None] = mapped_column(Text)
    manager_ref: Mapped[str | None] = mapped_column(String(120))
    occurred_at: Mapped[datetime] = tstz(nullable=False)


class CashDrawerEvent(Base):
    __tablename__ = "cash_drawer_events"
    __table_args__ = (Index("ix_drawer_reg_time", "register_id", "occurred_at"),)
    id: Mapped[int] = pk()
    organisation_id: Mapped[int] = org_fk()
    location_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("locations.id", ondelete="CASCADE"), nullable=False)
    register_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("registers.id", ondelete="SET NULL"))
    transaction_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("transactions.id", ondelete="SET NULL"))
    event_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("transaction_events.id", ondelete="SET NULL"), unique=True)
    event_type: Mapped[str] = mapped_column(String(20), nullable=False)  # open|close|no_sale|pickup|float
    occurred_at: Mapped[datetime] = tstz(nullable=False)
    operator_ref: Mapped[str | None] = mapped_column(String(120))
    amount_cents: Mapped[int | None] = mapped_column(BigInteger)


class ReconciliationRecord(Base):
    __tablename__ = "reconciliation_records"
    __table_args__ = (UniqueConstraint("register_id", "business_date", "shift_ref", name="uq_recon"),)
    id: Mapped[int] = pk()
    organisation_id: Mapped[int] = org_fk()
    location_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("locations.id", ondelete="CASCADE"), nullable=False)
    register_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("registers.id", ondelete="CASCADE"), nullable=False)
    business_date: Mapped[datetime] = mapped_column(Date, nullable=False)
    shift_ref: Mapped[str] = mapped_column(String(40), nullable=False, default="day")
    expected_cash_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    counted_cash_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    variance_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    counted_by: Mapped[str | None] = mapped_column(String(120))
    counted_at: Mapped[datetime] = tstz(nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)
    is_demo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
