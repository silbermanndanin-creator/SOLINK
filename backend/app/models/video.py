"""Cameras, streams, health, zones, registers, mappings, calibrations and recorded video."""
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.base import created_at_col, org_fk, pk, tstz


class Camera(Base):
    __tablename__ = "cameras"
    __table_args__ = (UniqueConstraint("location_id", "name", name="uq_camera_location_name"),)
    id: Mapped[int] = pk()
    organisation_id: Mapped[int] = org_fk()
    location_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("locations.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    area: Mapped[str | None] = mapped_column(String(80))  # front_counter, kitchen, entrance ...
    manufacturer: Mapped[str | None] = mapped_column(String(80))
    model: Mapped[str | None] = mapped_column(String(80))
    source_type: Mapped[str] = mapped_column(String(20), nullable=False, default="rtsp")  # rtsp|onvif|nvr|simulated
    onvif_host: Mapped[str | None] = mapped_column(String(255))
    username_enc: Mapped[str | None] = mapped_column(Text)
    password_enc: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="unknown")  # online|offline|unknown
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="true")
    recording_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    audio_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)  # off by default (compliance)
    last_seen_at: Mapped[datetime | None] = tstz()
    is_demo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = created_at_col()


class CameraStream(Base):
    __tablename__ = "camera_streams"
    __table_args__ = (UniqueConstraint("camera_id", "kind", name="uq_stream_camera_kind"),
                      CheckConstraint("kind in ('main','sub')", name="ck_stream_kind"))
    id: Mapped[int] = pk()
    camera_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    # URL WITHOUT credentials (credentials live encrypted on the camera row).
    url_enc: Mapped[str] = mapped_column(Text, nullable=False)
    codec: Mapped[str | None] = mapped_column(String(20))
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    fps: Mapped[float | None] = mapped_column(Float)


class CameraHealthEvent(Base):
    __tablename__ = "camera_health_events"
    __table_args__ = (Index("ix_camhealth_cam_time", "camera_id", "occurred_at"),)
    id: Mapped[int] = pk()
    organisation_id: Mapped[int] = org_fk()
    camera_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False)
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)  # online|offline|recording_failed|recording_resumed|disk_low
    occurred_at: Mapped[datetime] = tstz(nullable=False)
    details: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    is_demo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class CameraZone(Base):
    __tablename__ = "camera_zones"
    id: Mapped[int] = pk()
    camera_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    zone_type: Mapped[str] = mapped_column(String(40), nullable=False)  # waiting_area|entrance|front_counter|kitchen|restricted
    polygon: Mapped[list] = mapped_column(JSONB, nullable=False)  # [[x,y], ...] normalised 0..1
    config: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)


class Register(Base):
    __tablename__ = "registers"
    __table_args__ = (UniqueConstraint("location_id", "code", name="uq_register_location_code"),)
    id: Mapped[int] = pk()
    organisation_id: Mapped[int] = org_fk()
    location_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("locations.id", ondelete="CASCADE"), nullable=False, index=True)
    code: Mapped[str] = mapped_column(String(40), nullable=False)  # identifier used by the POS
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    # seconds to ADD to POS time to obtain the matching CCTV time (POS clock drift correction)
    clock_offset_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    auto_created: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = created_at_col()


class RegisterCameraMapping(Base):
    __tablename__ = "register_camera_mappings"
    __table_args__ = (UniqueConstraint("register_id", "camera_id", name="uq_regcam"),)
    id: Mapped[int] = pk()
    register_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("registers.id", ondelete="CASCADE"), nullable=False, index=True)
    camera_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False, index=True)
    is_primary: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # per-camera correction for the recorder's clock, seconds added after the register offset
    camera_offset_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    pre_event_seconds: Mapped[int | None] = mapped_column(Integer)
    post_event_seconds: Mapped[int | None] = mapped_column(Integer)


class ClockCalibration(Base):
    """An operator-observed alignment sample: POS event time vs the moment seen on video."""
    __tablename__ = "clock_calibrations"
    id: Mapped[int] = pk()
    organisation_id: Mapped[int] = org_fk()
    register_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("registers.id", ondelete="CASCADE"), nullable=False, index=True)
    camera_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("cameras.id", ondelete="SET NULL"))
    transaction_event_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("transaction_events.id", ondelete="SET NULL"))
    pos_time: Mapped[datetime] = tstz(nullable=False)
    video_time: Mapped[datetime] = tstz(nullable=False)
    offset_seconds: Mapped[float] = mapped_column(Float, nullable=False)
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = created_at_col()


class VideoSegment(Base):
    __tablename__ = "video_segments"
    __table_args__ = (Index("ix_vseg_cam_range", "camera_id", "start_at", "end_at"),
                      UniqueConstraint("file_path", name="uq_vseg_file_path"),
                      CheckConstraint("end_at > start_at", name="ck_vseg_range"))
    id: Mapped[int] = pk()
    organisation_id: Mapped[int] = org_fk()
    camera_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False)
    start_at: Mapped[datetime] = tstz(nullable=False)
    end_at: Mapped[datetime] = tstz(nullable=False)
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    sha256: Mapped[str | None] = mapped_column(String(64))
    complete: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="true")
    retention_hold: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_demo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class VideoEvent(Base):
    __tablename__ = "video_events"
    __table_args__ = (Index("ix_vevent_cam_time", "camera_id", "start_at"),)
    id: Mapped[int] = pk()
    organisation_id: Mapped[int] = org_fk()
    camera_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False)
    zone_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("camera_zones.id", ondelete="SET NULL"))
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)  # motion|person|vehicle|line_cross|after_hours_person
    start_at: Mapped[datetime] = tstz(nullable=False)
    end_at: Mapped[datetime | None] = tstz()
    confidence: Mapped[float | None] = mapped_column(Float)
    thumbnail_path: Mapped[str | None] = mapped_column(Text)
    review_status: Mapped[str] = mapped_column(String(20), nullable=False, default="unreviewed")  # unreviewed|valid|false_positive
    details: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)


class SavedClip(Base):
    __tablename__ = "saved_clips"
    id: Mapped[int] = pk()
    organisation_id: Mapped[int] = org_fk()
    camera_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("cameras.id", ondelete="RESTRICT"), nullable=False, index=True)
    start_at: Mapped[datetime] = tstz(nullable=False)
    end_at: Mapped[datetime] = tstz(nullable=False)
    file_path: Mapped[str | None] = mapped_column(Text)
    sha256: Mapped[str | None] = mapped_column(String(64))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")  # pending|ready|failed|missing_source
    reason: Mapped[str | None] = mapped_column(Text)
    derived_from_clip_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("saved_clips.id", ondelete="SET NULL"))
    is_redacted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # How a derivative was produced (e.g. {"kind": "redaction", "regions": [...], "encoder": "libx264"}).
    derivation: Mapped[dict | None] = mapped_column(JSONB)
    # Set while the clip is evidence in an open investigation; retention skips held clips.
    retention_hold: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    duration_seconds: Mapped[float | None] = mapped_column(Float)
    manifest_path: Mapped[str | None] = mapped_column(Text)
    manifest_sha256: Mapped[str | None] = mapped_column(String(64))
    transaction_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("transactions.id", ondelete="SET NULL"))
    exception_event_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("exception_events.id", ondelete="SET NULL"))
    title: Mapped[str | None] = mapped_column(String(200))
    retain_until: Mapped[datetime | None] = tstz()  # NULL = preserved indefinitely (legal hold)
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = created_at_col()
