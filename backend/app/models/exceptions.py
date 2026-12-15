"""Exception rules, exception events and their review history."""
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.base import created_at_col, org_fk, pk, tstz

EXCEPTION_STATUSES = (
    "unreviewed", "under_investigation", "legitimate", "operational_error",
    "substantiated_policy_breach", "insufficient_evidence",
)
ADVERSE_STATUSES = {"substantiated_policy_breach"}
SEVERITIES = ("low", "medium", "high", "critical")


class ExceptionRule(Base):
    __tablename__ = "exception_rules"
    __table_args__ = (UniqueConstraint("organisation_id", "code", name="uq_rule_org_code"),
                      CheckConstraint("severity in ('low','medium','high','critical')", name="ck_rule_severity"))
    id: Mapped[int] = pk()
    organisation_id: Mapped[int] = org_fk()
    code: Mapped[str] = mapped_column(String(60), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    is_builtin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    definition: Mapped[dict] = mapped_column(JSONB, nullable=False)
    severity: Mapped[str] = mapped_column(String(10), nullable=False, default="medium")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    notify: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)  # {"in_app":true,"email":false,"cooldown_minutes":30}
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime | None] = tstz()


class ExceptionEvent(Base):
    __tablename__ = "exception_events"
    __table_args__ = (
        UniqueConstraint("organisation_id", "dedupe_key", name="uq_exception_dedupe"),
        Index("ix_exc_org_loc_time", "organisation_id", "location_id", "occurred_at"),
        Index("ix_exc_rule_time", "rule_id", "occurred_at"),
        Index("ix_exc_status", "organisation_id", "status"),
        Index("ix_exc_register", "register_id", "occurred_at"),
        CheckConstraint("status in ('unreviewed','under_investigation','legitimate','operational_error',"
                        "'substantiated_policy_breach','insufficient_evidence')", name="ck_exc_status"),
    )
    id: Mapped[int] = pk()
    public_id: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)  # e.g. EXC-7K3M9Q
    organisation_id: Mapped[int] = org_fk()
    rule_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("exception_rules.id", ondelete="CASCADE"), nullable=False)
    rule_code: Mapped[str] = mapped_column(String(60), nullable=False)  # denormalised for fast filtering
    location_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("locations.id", ondelete="CASCADE"), nullable=False)
    register_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("registers.id", ondelete="SET NULL"))
    transaction_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("transactions.id", ondelete="SET NULL"), index=True)
    transaction_event_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("transaction_events.id", ondelete="SET NULL"))
    reconciliation_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("reconciliation_records.id", ondelete="SET NULL"))
    operator_ref: Mapped[str | None] = mapped_column(String(120))
    occurred_at: Mapped[datetime] = tstz(nullable=False)
    amount_cents: Mapped[int | None] = mapped_column(BigInteger)
    severity: Mapped[str] = mapped_column(String(10), nullable=False)
    score: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    score_breakdown: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    data_completeness: Mapped[str] = mapped_column(String(10), nullable=False, default="complete")  # complete|partial|limited
    missing_data: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="unreviewed")
    substantiated_loss_cents: Mapped[int | None] = mapped_column(BigInteger)  # set ONLY by an authorised reviewer
    dedupe_key: Mapped[str] = mapped_column(String(300), nullable=False)
    is_demo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = created_at_col()
    reviewed_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_at: Mapped[datetime | None] = tstz()


class ExceptionReview(Base):
    __tablename__ = "exception_reviews"
    id: Mapped[int] = pk()
    exception_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("exception_events.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    from_status: Mapped[str] = mapped_column(String(40), nullable=False)
    to_status: Mapped[str] = mapped_column(String(40), nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    substantiated_loss_cents: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = created_at_col()
