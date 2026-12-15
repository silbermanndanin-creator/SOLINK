"""Transaction-to-video synchronisation.

seek_time (CCTV clock) = source_event_time (POS clock)
                         + register.clock_offset_seconds   (POS clock drift, calibrated)
                         + mapping.camera_offset_seconds   (recorder clock drift, calibrated)
Offsets are applied at playback time so a later calibration also corrects historical events.
"""
import statistics
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timeutil import utcnow
from app.models import Camera, ClockCalibration, Register, RegisterCameraMapping, VideoSegment

DEFAULT_PRE_SECONDS = 30
DEFAULT_POST_SECONDS = 60
CALIBRATION_SAMPLES = 10


@dataclass
class Coverage:
    status: str  # available|partial|missing
    covered_seconds: float
    window_seconds: float
    gaps: list[dict]
    segments: list[VideoSegment]


def coverage(db: Session, camera_id: int, start: datetime, end: datetime) -> Coverage:
    segs = list(db.scalars(select(VideoSegment).where(VideoSegment.camera_id == camera_id, VideoSegment.end_at > start,
                                                      VideoSegment.start_at < end).order_by(VideoSegment.start_at)))
    gaps, cursor, covered = [], start, 0.0
    for s in segs:
        s0, s1 = max(s.start_at, start), min(s.end_at, end)
        if s0 > cursor:
            gaps.append({"start": cursor.isoformat(), "end": s0.isoformat(), "seconds": (s0 - cursor).total_seconds()})
        if s1 > cursor:
            covered += (s1 - max(s0, cursor)).total_seconds()
            cursor = s1
    if cursor < end:
        gaps.append({"start": cursor.isoformat(), "end": end.isoformat(), "seconds": (end - cursor).total_seconds()})
    total = (end - start).total_seconds()
    status = "missing" if covered <= 0 else "available" if covered >= total - 0.5 else "partial"
    return Coverage(status, round(covered, 1), total, gaps, segs)


def calibration_stats(db: Session, register_id: int) -> dict:
    samples = list(db.scalars(select(ClockCalibration).where(ClockCalibration.register_id == register_id)
                              .order_by(ClockCalibration.created_at.desc()).limit(CALIBRATION_SAMPLES)))
    if not samples:
        return {"count": 0, "median": None, "spread": None, "last_at": None}
    offs = [s.offset_seconds for s in samples]
    return {"count": len(offs), "median": statistics.median(offs),
            "spread": (max(offs) - min(offs)) if len(offs) > 1 else 0.0, "last_at": samples[0].created_at}


def add_calibration(db: Session, *, org_id: int, register: Register, pos_time: datetime, video_time: datetime,
                    camera_id: int | None, event_id: int | None, user_id: int | None) -> dict:
    """Record an alignment sample (operator observed the POS event at video_time on camera footage).

    The sample offset is relative to the RAW POS clock, so the register offset becomes the median sample.
    """
    off = (video_time - pos_time).total_seconds()
    db.add(ClockCalibration(organisation_id=org_id, register_id=register.id, camera_id=camera_id,
                            transaction_event_id=event_id, pos_time=pos_time, video_time=video_time,
                            offset_seconds=off, created_by=user_id))
    db.flush()
    st = calibration_stats(db, register.id)
    register.clock_offset_seconds = float(st["median"])
    db.flush()
    return st


def sync_confidence(*, calib: dict, time_ambiguous: bool, ingest_delay_s: float | None, cov_status: str) -> dict:
    reasons, level = [], "high"
    if calib["count"] == 0:
        level = "low"
        reasons.append("Register clock has never been calibrated against CCTV; footage may be offset.")
    elif calib["spread"] is not None and calib["spread"] > 5:
        level = "medium"
        reasons.append(f"Calibration samples disagree by {calib['spread']:.1f}s (clock drift likely).")
    elif calib["last_at"] is not None and utcnow() - calib["last_at"] > timedelta(days=30):
        level = "medium"
        reasons.append("Last calibration is older than 30 days.")
    else:
        reasons.append(f"Calibrated from {calib['count']} sample(s); offset {calib['median']:+.1f}s.")
    if time_ambiguous:
        level = "low"
        reasons.append("Event time fell in the repeated daylight-saving hour; offset was inferred.")
    if ingest_delay_s is not None and ingest_delay_s > 3600:
        reasons.append(f"POS data arrived {ingest_delay_s / 3600:.1f}h after the event (timing unaffected, but late).")
    if cov_status != "available":
        reasons.append("Recorded footage does not fully cover the evidence window.")
        if level == "high":
            level = "medium"
    return {"level": level, "reasons": reasons}


def resolve_for_event(db: Session, *, register_id: int | None, source_time: datetime, time_ambiguous: bool = False,
                      ingested_at: datetime | None = None, pre_seconds: int | None = None,
                      post_seconds: int | None = None) -> dict:
    if register_id is None:
        return {"status": "no_register", "message": "The POS record has no register, so no camera can be linked.",
                "cameras": []}
    reg = db.get(Register, register_id)
    mappings = list(db.scalars(select(RegisterCameraMapping).where(RegisterCameraMapping.register_id == register_id)
                               .order_by(RegisterCameraMapping.is_primary.desc(), RegisterCameraMapping.priority)))
    calib = calibration_stats(db, register_id)
    corrected = source_time + timedelta(seconds=reg.clock_offset_seconds)
    out = {"register": {"id": reg.id, "code": reg.code, "name": reg.name, "clock_offset_seconds": reg.clock_offset_seconds},
           "pos_time": source_time.isoformat(), "corrected_time": corrected.isoformat(), "calibration": {
               **calib, "last_at": calib["last_at"].isoformat() if calib["last_at"] else None}, "cameras": []}
    if not mappings:
        out["status"] = "no_camera_mapped"
        out["message"] = f"{reg.name} has no linked cameras. Map cameras under Locations."
        return out
    statuses = []
    for m in mappings:
        cam = db.get(Camera, m.camera_id)
        pre = pre_seconds if pre_seconds is not None else (m.pre_event_seconds or DEFAULT_PRE_SECONDS)
        post = post_seconds if post_seconds is not None else (m.post_event_seconds or DEFAULT_POST_SECONDS)
        seek = corrected + timedelta(seconds=m.camera_offset_seconds)
        ws, we = seek - timedelta(seconds=pre), seek + timedelta(seconds=post)
        cov = coverage(db, cam.id, ws, we)
        statuses.append(cov.status)
        delay = (ingested_at - source_time).total_seconds() if ingested_at else None
        out["cameras"].append({
            "camera_id": cam.id, "camera_name": cam.name, "is_primary": m.is_primary, "camera_status": cam.status,
            "camera_offset_seconds": m.camera_offset_seconds, "seek_time": seek.isoformat(),
            "window_start": ws.isoformat(), "window_end": we.isoformat(), "pre_seconds": pre, "post_seconds": post,
            "coverage": {"status": cov.status, "covered_seconds": cov.covered_seconds, "window_seconds": cov.window_seconds,
                         "gaps": cov.gaps},
            "segments": [{"id": s.id, "start": s.start_at.isoformat(), "end": s.end_at.isoformat()} for s in cov.segments],
            "confidence": sync_confidence(calib=calib, time_ambiguous=time_ambiguous, ingest_delay_s=delay,
                                          cov_status=cov.status),
        })
    out["status"] = "available" if all(s == "available" for s in statuses) else \
        "missing" if all(s == "missing" for s in statuses) else "partial"
    if out["status"] == "missing":
        out["message"] = "No recorded footage exists for this time on any linked camera."
    return out
