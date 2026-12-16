"""Retention enforcement. Deletes data older than each policy allows, except anything preserved
for an investigation (retention_hold / saved clips without expiry)."""
import logging
from datetime import timedelta
from pathlib import Path

from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from app.core.timeutil import utcnow
from app.models import (AnalyticsSample, CameraHealthEvent, Camera, Notification, RawPosRecord, RetentionPolicy, SavedClip,
                        VideoEvent, VideoSegment)
from app.services.audit import audit

log = logging.getLogger(__name__)
DEFAULTS = {"video": 30, "clips": 365, "raw_pos": 400, "notifications": 90, "camera_health": 180,
            "analytics": 400, "analytics_events": 90}


def ensure_default_policies(db: Session, org_id: int) -> None:
    have = {p.data_type for p in db.scalars(select(RetentionPolicy).where(RetentionPolicy.organisation_id == org_id,
                                                                          RetentionPolicy.location_id.is_(None)))}
    for dt, days in DEFAULTS.items():
        if dt not in have:
            db.add(RetentionPolicy(organisation_id=org_id, location_id=None, data_type=dt, retain_days=days, enabled=True))
    db.flush()


def enforce_org(db: Session, org_id: int) -> dict:
    out: dict[str, int] = {}
    now = utcnow()
    for p in db.scalars(select(RetentionPolicy).where(RetentionPolicy.organisation_id == org_id,
                                                      RetentionPolicy.enabled.is_(True))):
        cutoff = now - timedelta(days=p.retain_days)
        n = 0
        if p.data_type == "video":
            q = select(VideoSegment).join(Camera, Camera.id == VideoSegment.camera_id).where(
                VideoSegment.organisation_id == org_id, VideoSegment.end_at < cutoff, VideoSegment.retention_hold.is_(False))
            if p.location_id:
                q = q.where(Camera.location_id == p.location_id)
            for seg in db.scalars(q):
                try:
                    Path(seg.file_path).unlink(missing_ok=True)
                except OSError:
                    log.warning("could not delete segment file %s", seg.id)
                db.delete(seg)
                n += 1
        elif p.data_type == "clips":
            for clip in db.scalars(select(SavedClip).where(SavedClip.organisation_id == org_id,
                                                           SavedClip.retain_until.is_not(None), SavedClip.retain_until < now,
                                                           SavedClip.retention_hold.is_(False))):
                if clip.file_path:
                    Path(clip.file_path).unlink(missing_ok=True)
                clip.file_path, clip.status = None, "expired"
                n += 1
        elif p.data_type == "raw_pos":
            db.execute(text("SET LOCAL storevision.allow_purge = 'on'"))
            n = db.execute(delete(RawPosRecord).where(RawPosRecord.organisation_id == org_id,
                                                      RawPosRecord.received_at < cutoff)).rowcount
        elif p.data_type == "notifications":
            n = db.execute(delete(Notification).where(Notification.organisation_id == org_id,
                                                      Notification.created_at < cutoff)).rowcount
        elif p.data_type == "camera_health":
            n = db.execute(delete(CameraHealthEvent).where(CameraHealthEvent.organisation_id == org_id,
                                                           CameraHealthEvent.occurred_at < cutoff)).rowcount
        elif p.data_type == "analytics":  # anonymous per-minute counts
            q = delete(AnalyticsSample).where(AnalyticsSample.organisation_id == org_id, AnalyticsSample.bucket_start < cutoff)
            if p.location_id:
                q = q.where(AnalyticsSample.location_id == p.location_id)
            n = db.execute(q).rowcount
        elif p.data_type == "analytics_events":  # detection episodes and their (face-blurred) thumbnails
            q = select(VideoEvent).join(Camera, Camera.id == VideoEvent.camera_id).where(
                VideoEvent.organisation_id == org_id, VideoEvent.start_at < cutoff)
            if p.location_id:
                q = q.where(Camera.location_id == p.location_id)
            for ev in db.scalars(q):
                if ev.thumbnail_path:
                    Path(ev.thumbnail_path).unlink(missing_ok=True)
                db.delete(ev)
                n += 1
        p.last_run_at = now
        out[p.data_type] = out.get(p.data_type, 0) + n
    audit(db, action="retention.enforced", org_id=org_id, details=out)
    db.commit()
    return out


def enforce_all(db: Session) -> dict:
    from app.models import Organisation
    return {o.id: enforce_org(db, o.id) for o in db.scalars(select(Organisation))}
