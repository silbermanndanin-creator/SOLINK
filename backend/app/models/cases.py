"""Investigations and evidence."""
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.base import created_at_col, org_fk, pk, tstz


class Investigation(Base):
    __tablename__ = "investigations"
    __table_args__ = (CheckConstraint("status in ('open','in_review','resolved','closed')", name="ck_inv_status"),
                      CheckConstraint("priority in ('low','medium','high')", name="ck_inv_priority"))
    id: Mapped[int] = pk()
    organisation_id: Mapped[int] = org_fk()
    location_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("locations.id", ondelete="CASCADE"), nullable=False, index=True)
    reference: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="open")
    priority: Mapped[str] = mapped_column(String(10), nullable=False, default="medium", server_default="medium")
    assigned_to: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    finding: Mapped[str | None] = mapped_column(String(40))  # mirrors exception outcomes
    finding_summary: Mapped[str | None] = mapped_column(Text)
    substantiated_loss_cents: Mapped[int | None] = mapped_column(BigInteger)
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = created_at_col()
    resolved_at: Mapped[datetime | None] = tstz()
    resolved_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime | None] = tstz()
    is_demo: Mapped[bool] = mapped_column(default=False)


class InvestigationEvidence(Base):
    __tablename__ = "investigation_evidence"
    __table_args__ = (CheckConstraint("evidence_type in ('transaction','exception','clip','file')", name="ck_evidence_type"),)
    id: Mapped[int] = pk()
    investigation_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("investigations.id", ondelete="CASCADE"), nullable=False, index=True)
    evidence_type: Mapped[str] = mapped_column(String(20), nullable=False)
    transaction_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("transactions.id", ondelete="SET NULL"))
    exception_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("exception_events.id", ondelete="SET NULL"))
    clip_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("saved_clips.id", ondelete="SET NULL"))
    notes: Mapped[str | None] = mapped_column(Text)
    added_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    added_at: Mapped[datetime] = created_at_col()
    # Evidence is never deleted from a case: removal is recorded so the chain of custody stays complete.
    removed_at: Mapped[datetime | None] = tstz()
    removed_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    removal_reason: Mapped[str | None] = mapped_column(Text)


class InvestigationNote(Base):
    """Append-only (DB trigger): notes are never edited or deleted; corrections are new notes."""
    __tablename__ = "investigation_notes"
    id: Mapped[int] = pk()
    investigation_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("investigations.id", ondelete="CASCADE"), nullable=False, index=True)
    author_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    body: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = created_at_col()


class EvidenceExport(Base):
    __tablename__ = "evidence_exports"
    id: Mapped[int] = pk()
    organisation_id: Mapped[int] = org_fk()
    investigation_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("investigations.id", ondelete="CASCADE"), nullable=False, index=True)
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    file_name: Mapped[str | None] = mapped_column(String(200))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    manifest: Mapped[dict] = mapped_column(JSONB, nullable=False)
    manifest_sha256: Mapped[str | None] = mapped_column(String(64))
    options: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict, server_default="{}")
    contains_redacted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    token_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime | None] = tstz()
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = created_at_col()


class EvidenceShareLink(Base):
    """Expiring, revocable, access-limited link to one evidence export. Only a SHA-256 of the token is stored."""
    __tablename__ = "evidence_share_links"
    id: Mapped[int] = pk()
    organisation_id: Mapped[int] = org_fk()
    export_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("evidence_exports.id", ondelete="CASCADE"), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    recipient: Mapped[str] = mapped_column(String(200), nullable=False)
    purpose: Mapped[str] = mapped_column(Text, nullable=False)
    passcode_hash: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime] = tstz(nullable=False)
    max_downloads: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    download_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_accessed_at: Mapped[datetime | None] = tstz()
    revoked_at: Mapped[datetime | None] = tstz()
    revoked_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = created_at_col()
