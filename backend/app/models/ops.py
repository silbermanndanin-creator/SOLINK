"""Notifications, report schedules, audit logs, retention policies, saved searches."""
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.base import created_at_col, org_fk, pk, tstz


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (UniqueConstraint("user_id", "dedupe_key", name="uq_notification_dedupe"),
                      Index("ix_notif_user_unread", "user_id", "read_at"))
    id: Mapped[int] = pk()
    organisation_id: Mapped[int] = org_fk()
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)  # exception|camera_offline|recording_failed|report|system
    severity: Mapped[str] = mapped_column(String(10), nullable=False, default="medium")
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False, default="")
    link: Mapped[str | None] = mapped_column(String(300))
    dedupe_key: Mapped[str] = mapped_column(String(300), nullable=False)
    escalation_level: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    email_sent_at: Mapped[datetime | None] = tstz()
    read_at: Mapped[datetime | None] = tstz()
    acknowledged_at: Mapped[datetime | None] = tstz()
    created_at: Mapped[datetime] = created_at_col()


class ReportSchedule(Base):
    __tablename__ = "report_schedules"
    __table_args__ = (CheckConstraint("frequency in ('daily','weekly')", name="ck_report_freq"),)
    id: Mapped[int] = pk()
    organisation_id: Mapped[int] = org_fk()
    location_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("locations.id", ondelete="CASCADE"))
    report_type: Mapped[str] = mapped_column(String(40), nullable=False)  # daily_exceptions|weekly_loss_prevention
    frequency: Mapped[str] = mapped_column(String(10), nullable=False)
    send_hour_local: Mapped[int] = mapped_column(Integer, nullable=False, default=7)
    recipients: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_run_at: Mapped[datetime | None] = tstz()
    created_at: Mapped[datetime] = created_at_col()


class AuditLog(Base):
    """Append-only security audit trail (chain-of-custody events included)."""
    __tablename__ = "audit_logs"
    __table_args__ = (Index("ix_audit_org_time", "organisation_id", "created_at"),
                      Index("ix_audit_entity", "entity_type", "entity_id"))
    id: Mapped[int] = pk()
    organisation_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("organisations.id", ondelete="SET NULL"))
    user_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String(80), nullable=False)
    entity_type: Mapped[str | None] = mapped_column(String(60))
    entity_id: Mapped[str | None] = mapped_column(String(60))
    ip: Mapped[str | None] = mapped_column(String(64))
    details: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = created_at_col()


class RetentionPolicy(Base):
    __tablename__ = "retention_policies"
    __table_args__ = (UniqueConstraint("organisation_id", "location_id", "data_type", name="uq_retention"),
                      CheckConstraint("retain_days >= 1", name="ck_retention_days"))
    id: Mapped[int] = pk()
    organisation_id: Mapped[int] = org_fk()
    location_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("locations.id", ondelete="CASCADE"))
    data_type: Mapped[str] = mapped_column(String(30), nullable=False)  # video|clips|raw_pos|notifications|camera_health
    retain_days: Mapped[int] = mapped_column(Integer, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_run_at: Mapped[datetime | None] = tstz()


class SavedSearch(Base):
    __tablename__ = "saved_searches"
    id: Mapped[int] = pk()
    organisation_id: Mapped[int] = org_fk()
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    scope: Mapped[str] = mapped_column(String(30), nullable=False, default="transactions")
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    filters: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = created_at_col()
