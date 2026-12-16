"""On-premises video analytics API: camera opt-in, zones, motion search, detection events and anonymous counts.

Analytics are off for every camera until someone with `analytics.manage` enables them and acknowledges the privacy
conditions; only footage recorded after that moment is analysed. Results are counts and presence episodes: there is
no identification, no tracking across cameras and nothing scored per person.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import Scope, require
from app.api.serializers import iso
from app.core.db import get_db
from app.core.timeutil import utcnow
from app.models import (AnalyticsSample, Camera, CameraZone, Location, MotionIndex, RegisterCameraMapping, Transaction,
                        User, VideoEvent, VideoSegment)
from app.services import vision
from app.services.analytics import SALE_STATUSES
from app.services.audit import audit

router = APIRouter(prefix="/api/analytics", tags=["analytics"])

PRIVACY_CONDITIONS = [
    "Analytics count people and vehicles anonymously. They do not identify anyone and must not be used to identify, "
    "track or assess individual employees or customers.",
    "Workers have been given written notice of the camera surveillance, and signage covers this camera's area.",
    "The camera does not cover toilets, change rooms, showers or break areas where people expect privacy.",
    "Detections can be wrong. They are prompts to look at the footage, never evidence of what someone did.",
]


def _camera(db: Session, scope: Scope, cid: int) -> Camera:
    cam = db.get(Camera, cid)
    scope.check_object(cam)
    return cam


def _zone(db: Session, scope: Scope, zid: int) -> tuple[CameraZone, Camera]:
    z = db.get(CameraZone, zid)
    if z is None:
        raise HTTPException(404, "not found")
    return z, _camera(db, scope, z.camera_id)


def zone_out(z: CameraZone) -> dict:
    cfg = {k: v for k, v in (z.config or {}).items() if k != "reference"}  # the file path stays on the server
    return {"id": z.id, "camera_id": z.camera_id, "name": z.name, "zone_type": z.zone_type, "polygon": z.polygon,
            "config": cfg, "enabled": z.enabled}


def camera_out(db: Session, cam: Camera, names: dict[int, str]) -> dict:
    pending = db.scalar(select(func.count()).select_from(VideoSegment).where(
        VideoSegment.camera_id == cam.id, VideoSegment.complete.is_(True), VideoSegment.analysed_at.is_(None),
        VideoSegment.start_at >= cam.analytics_ack_at)) if cam.analytics_enabled and cam.analytics_ack_at else 0
    last = db.scalar(select(func.max(VideoSegment.end_at)).where(
        VideoSegment.camera_id == cam.id, VideoSegment.analysis_version == vision.ANALYSIS_VERSION))
    failed = db.scalar(select(func.count()).select_from(VideoSegment).where(
        VideoSegment.camera_id == cam.id, VideoSegment.analysis_error.is_not(None)))
    zones = list(db.scalars(select(CameraZone).where(CameraZone.camera_id == cam.id).order_by(CameraZone.id)))
    loc = db.get(Location, cam.location_id)
    return {"id": cam.id, "name": cam.name, "location_id": cam.location_id, "location_name": loc.name if loc else None,
            "area": cam.area, "status": cam.status, "recording_enabled": cam.recording_enabled,
            "analytics_enabled": cam.analytics_enabled, "settings": vision.camera_settings(cam),
            "acknowledged_by_name": names.get(cam.analytics_ack_by), "acknowledged_at": iso(cam.analytics_ack_at),
            "pending_segments": pending, "failed_segments": failed, "analysed_until": iso(last),
            "zones": [zone_out(z) for z in zones], "is_demo": cam.is_demo}


def _names(db: Session, ids) -> dict[int, str]:
    ids = {i for i in ids if i}
    return {u.id: u.full_name for u in db.scalars(select(User).where(User.id.in_(ids)))} if ids else {}


@router.get("/status")
def status(location_id: int | None = None, scope: Scope = Depends(require("analytics.view")), db: Session = Depends(get_db)):
    q = select(Camera).where(Camera.organisation_id == scope.org_id, scope.loc_filter(Camera.location_id))
    if location_id:
        if not scope.can_access_location(location_id):
            raise HTTPException(404, "not found")
        q = q.where(Camera.location_id == location_id)
    cams = list(db.scalars(q.order_by(Camera.location_id, Camera.name)))
    names = _names(db, [c.analytics_ack_by for c in cams])
    return {"runtime": vision.runtime_status(), "privacy_conditions": PRIVACY_CONDITIONS,
            "zone_types": list(vision.ZONE_TYPES), "cameras": [camera_out(db, c, names) for c in cams]}


class CameraAnalyticsIn(BaseModel):
    enabled: bool | None = None
    acknowledge_privacy: bool = False
    detect_people: bool | None = None
    detect_vehicles: bool | None = None
    after_hours_alerts: bool | None = None
    min_confidence: float | None = Field(default=None, ge=0.25, le=0.9)


@router.patch("/cameras/{camera_id}")
def update_camera(camera_id: int, body: CameraAnalyticsIn, scope: Scope = Depends(require("analytics.manage")),
                  db: Session = Depends(get_db)):
    cam = _camera(db, scope, camera_id)
    changes: dict = {}
    if body.enabled is True and not cam.analytics_enabled:
        if not body.acknowledge_privacy:
            raise HTTPException(422, "enabling analytics requires acknowledging the privacy conditions")
        rt = vision.runtime_status()
        if not rt["detector_ready"]:
            raise HTTPException(409, "the detection model is not installed on this server (scripts/fetch-models.sh)")
        cam.analytics_enabled, cam.analytics_ack_by, cam.analytics_ack_at = True, scope.user.id, utcnow()
        changes["enabled"] = True
    elif body.enabled is False and cam.analytics_enabled:
        cam.analytics_enabled = False
        changes["enabled"] = False
    cfg = dict(cam.analytics_config or {})
    for k in ("detect_people", "detect_vehicles", "after_hours_alerts", "min_confidence"):
        v = getattr(body, k)
        if v is not None and cfg.get(k) != v:
            cfg[k] = v
            changes[k] = v
    cam.analytics_config = cfg
    if changes:
        audit(db, action="analytics.camera_updated", org_id=scope.org_id, user_id=scope.user.id, entity_type="camera",
              entity_id=cam.id, ip=scope.ip, details={**changes, **({"privacy_acknowledged": True} if changes.get("enabled") else {})})
    db.commit()
    return camera_out(db, cam, _names(db, [cam.analytics_ack_by]))


class ZoneIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    zone_type: str
    polygon: list[list[float]] = Field(min_length=2, max_length=20)
    in_side: str | None = Field(default=None, pattern="^(left|right)$")
    enabled: bool = True

    @field_validator("zone_type")
    @classmethod
    def _type(cls, v: str) -> str:
        if v not in vision.ZONE_TYPES:
            raise ValueError(f"zone_type must be one of {', '.join(vision.ZONE_TYPES)}")
        return v

    @field_validator("polygon")
    @classmethod
    def _poly(cls, v: list[list[float]]) -> list[list[float]]:
        for p in v:
            if len(p) != 2 or not all(0 <= c <= 1 for c in p):
                raise ValueError("points are [x, y] fractions between 0 and 1")
        return [[round(p[0], 4), round(p[1], 4)] for p in v]

    def check(self) -> None:
        if self.zone_type == "counting_line" and len(self.polygon) != 2:
            raise HTTPException(422, "a counting line has exactly two points")
        if self.zone_type != "counting_line" and len(self.polygon) < 3:
            raise HTTPException(422, "an area needs at least three points")


@router.get("/cameras/{camera_id}/zones")
def list_zones(camera_id: int, scope: Scope = Depends(require("analytics.view")), db: Session = Depends(get_db)):
    cam = _camera(db, scope, camera_id)
    return [zone_out(z) for z in db.scalars(select(CameraZone).where(CameraZone.camera_id == cam.id).order_by(CameraZone.id))]


@router.post("/cameras/{camera_id}/zones", status_code=201)
def create_zone(camera_id: int, body: ZoneIn, scope: Scope = Depends(require("analytics.manage")), db: Session = Depends(get_db)):
    cam = _camera(db, scope, camera_id)
    body.check()
    if db.scalar(select(func.count()).select_from(CameraZone).where(CameraZone.camera_id == cam.id)) >= 20:
        raise HTTPException(409, "a camera can have at most 20 zones")
    z = CameraZone(camera_id=cam.id, name=body.name.strip(), zone_type=body.zone_type, polygon=body.polygon,
                   config={"in_side": body.in_side or "right"} if body.zone_type == "counting_line" else {},
                   enabled=body.enabled)
    db.add(z)
    db.flush()
    audit(db, action="analytics.zone_created", org_id=scope.org_id, user_id=scope.user.id, entity_type="camera",
          entity_id=cam.id, ip=scope.ip, details={"zone_id": z.id, "name": z.name, "type": z.zone_type})
    db.commit()
    return zone_out(z)


@router.put("/zones/{zone_id}")
def update_zone(zone_id: int, body: ZoneIn, scope: Scope = Depends(require("analytics.manage")), db: Session = Depends(get_db)):
    z, cam = _zone(db, scope, zone_id)
    body.check()
    keep = body.zone_type in ("table", "bin") and z.zone_type == body.zone_type and body.polygon == z.polygon
    old = dict(z.config or {})
    z.name, z.zone_type, z.polygon, z.enabled = body.name.strip(), body.zone_type, body.polygon, body.enabled
    z.config = {"in_side": body.in_side or "right"} if body.zone_type == "counting_line" else {}
    if keep:  # the clean picture only fits the same outline: a moved table zone must be marked clean again
        z.config = {k: old[k] for k in ("reference", "reference_at") if k in old}
    elif old.get("reference"):
        Path(old["reference"]).unlink(missing_ok=True)
    audit(db, action="analytics.zone_updated", org_id=scope.org_id, user_id=scope.user.id, entity_type="camera",
          entity_id=cam.id, ip=scope.ip, details={"zone_id": z.id, "name": z.name, "type": z.zone_type})
    db.commit()
    return zone_out(z)


@router.delete("/zones/{zone_id}", status_code=204)
def delete_zone(zone_id: int, scope: Scope = Depends(require("analytics.manage")), db: Session = Depends(get_db)):
    z, cam = _zone(db, scope, zone_id)
    if (z.config or {}).get("reference"):
        Path(z.config["reference"]).unlink(missing_ok=True)
    audit(db, action="analytics.zone_deleted", org_id=scope.org_id, user_id=scope.user.id, entity_type="camera",
          entity_id=cam.id, ip=scope.ip, details={"zone_id": z.id, "name": z.name})
    db.delete(z)
    db.commit()
    return Response(status_code=204)


@router.get("/cameras/{camera_id}/snapshot")
def snapshot(camera_id: int, scope: Scope = Depends(require("analytics.view")), db: Session = Depends(get_db)):
    """A still frame from the latest recording, used as the background for drawing zones."""
    scope.require("video.view")
    cam = _camera(db, scope, camera_id)
    seg = db.scalar(select(VideoSegment).where(VideoSegment.camera_id == cam.id, VideoSegment.complete.is_(True))
                    .order_by(VideoSegment.end_at.desc()).limit(1))
    if seg is None or not Path(seg.file_path).is_file():
        raise HTTPException(404, "no recording available for this camera yet")
    import subprocess
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", "1", "-i", seg.file_path, "-frames:v", "1",
                        "-vf", "scale='min(960,iw)':-2", "-f", "image2", "-c:v", "mjpeg", "-q:v", "4", "-"],
                       capture_output=True, timeout=30)
    if r.returncode != 0 or not r.stdout:
        raise HTTPException(502, "could not read a frame from the recording")
    audit(db, action="analytics.snapshot_viewed", org_id=scope.org_id, user_id=scope.user.id, entity_type="camera",
          entity_id=cam.id, ip=scope.ip, details={"segment_start": iso(seg.start_at)})
    db.commit()
    return Response(r.stdout, media_type="image/jpeg", headers={"Cache-Control": "no-store",
                                                               "X-Frame-Time": iso(seg.start_at) or ""})


@router.post("/zones/{zone_id}/mark-clean")
def mark_table_clean(zone_id: int, scope: Scope = Depends(require("analytics.manage")), db: Session = Depends(get_db)):
    """Save how a table looks clean, from the camera's most recent recording. Only the table area is kept, as a small
    grey picture, and only when nobody is at the table."""
    import cv2
    scope.require("video.view")
    z, cam = _zone(db, scope, zone_id)
    if z.zone_type not in ("table", "bin"):
        raise HTTPException(422, "only table and bin zones have a clean picture")
    seg = db.scalar(select(VideoSegment).where(VideoSegment.camera_id == cam.id, VideoSegment.complete.is_(True))
                    .order_by(VideoSegment.end_at.desc()).limit(1))
    if seg is None or not Path(seg.file_path).is_file():
        raise HTTPException(404, "no recording available for this camera yet")
    try:
        detector = vision.get_detector()
    except vision.AnalyticsUnavailable as exc:
        raise HTTPException(409, f"the person detector is needed for table timing: {exc}") from exc
    frame = vision.latest_frame(Path(seg.file_path))
    if frame is None:
        raise HTTPException(502, "could not read a frame from the recording")
    people = [d for d in detector.detect(frame, vision.camera_settings(cam)["min_confidence"], vehicles=False)
              if d.kind == "person"]
    if vision.person_at_table(people, z.polygon):
        raise HTTPException(409, f"someone is at this {'table' if z.zone_type == 'table' else 'bin'} in the latest "
                                 "recording; try again when nobody is there")
    grey, _ = vision.table_crop(frame, z.polygon)
    path = vision.table_reference_path(cam, z.id)
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), grey)
    z.config = {**(z.config or {}), "reference": str(path), "reference_at": iso(seg.end_at)}
    audit(db, action="analytics.table_marked_clean", org_id=scope.org_id, user_id=scope.user.id, entity_type="camera",
          entity_id=cam.id, ip=scope.ip, details={"zone_id": z.id, "frame_time": iso(seg.end_at)})
    db.commit()
    return zone_out(z)


class Region(BaseModel):
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    w: float = Field(gt=0, le=1)
    h: float = Field(gt=0, le=1)


class MotionSearchIn(BaseModel):
    camera_id: int
    start: datetime
    end: datetime
    region: Region | None = None
    min_cells: int = Field(default=1, ge=1, le=144)
    merge_gap_seconds: float = Field(default=5, ge=0, le=120)


@router.post("/motion-search")
def motion_search(body: MotionSearchIn, scope: Scope = Depends(require("analytics.view")), db: Session = Depends(get_db)):
    """Find when there was movement in a region of the picture, from the motion index of analysed recordings."""
    scope.require("video.view")
    cam = _camera(db, scope, body.camera_id)
    if body.start.tzinfo is None or body.end.tzinfo is None:
        raise HTTPException(422, "times must include a UTC offset")
    if not body.start < body.end or body.end - body.start > timedelta(hours=24):
        raise HTTPException(422, "search window must be positive and at most 24 hours")
    cells = vision.region_cells(body.region.model_dump()) if body.region else np.ones((vision.GRID_H, vision.GRID_W), bool)
    rows = list(db.scalars(select(MotionIndex).where(MotionIndex.camera_id == cam.id, MotionIndex.end_at > body.start,
                                                     MotionIndex.start_at < body.end).order_by(MotionIndex.start_at)))
    hits: list[dict] = []
    gap = timedelta(seconds=body.merge_gap_seconds)
    for row in rows:
        bits = vision.motion_bits(row)
        counts = (bits & cells).sum(axis=(1, 2))
        for off, c in zip(row.sample_offsets_ms, counts):
            if c < body.min_cells:
                continue
            t = row.start_at + timedelta(milliseconds=off)
            if not body.start <= t < body.end:
                continue
            if hits and t - hits[-1]["_end"] <= gap:
                h = hits[-1]
                h["_end"], h["peak_cells"], h["samples"] = t, max(h["peak_cells"], int(c)), h["samples"] + 1
            else:
                hits.append({"_start": t, "_end": t, "peak_cells": int(c), "samples": 1})
    step = timedelta(seconds=1 / vision.get_settings().analytics_sample_fps)
    analysed = sum(((min(r.end_at, body.end) - max(r.start_at, body.start)).total_seconds() for r in rows), 0.0)
    audit(db, action="analytics.motion_search", org_id=scope.org_id, user_id=scope.user.id, entity_type="camera",
          entity_id=cam.id, ip=scope.ip, details={"start": iso(body.start), "end": iso(body.end), "results": len(hits)})
    db.commit()
    return {"camera_id": cam.id, "region_cells": int(cells.sum()),
            "analysed_seconds": round(analysed, 1), "window_seconds": (body.end - body.start).total_seconds(),
            "note": None if rows else "No analysed recordings in this window. Motion search only covers footage "
                                      "recorded after analytics was enabled for the camera.",
            "results": [{"start": iso(h["_start"]), "end": iso(h["_end"] + step), "peak_cells": h["peak_cells"],
                         "samples": h["samples"]} for h in hits[:500]],
            "truncated": len(hits) > 500}


EVENT_LABEL = {"person": "Possible person", "vehicle": "Possible vehicle",
               "after_hours_person": "Possible person outside trading hours",
               "table_dirty": "Table not cleared (experimental)",
               "bin_overflow": "Bin area not tidy (experimental)", "bin_service": "Likely bin bag change (experimental)"}


def event_out(ev: VideoEvent, cam: Camera, zone_names: dict[int, str], names: dict[int, str]) -> dict:
    return {"id": ev.id, "camera_id": ev.camera_id, "camera_name": cam.name, "location_id": cam.location_id,
            "zone_id": ev.zone_id, "zone_name": zone_names.get(ev.zone_id) if ev.zone_id else None,
            "event_type": ev.event_type, "label": EVENT_LABEL.get(ev.event_type, ev.event_type),
            "start": iso(ev.start_at), "end": iso(ev.end_at), "confidence": ev.confidence,
            "max_count": (ev.details or {}).get("max_count"), "review_status": ev.review_status,
            "reviewed_by_name": names.get(ev.reviewed_by), "reviewed_at": iso(ev.reviewed_at),
            "thumbnail_url": f"/api/analytics/events/{ev.id}/thumbnail" if ev.thumbnail_path else None}


@router.get("/events")
def list_events(location_id: int | None = None, camera_id: int | None = None, event_type: str | None = None,
                review_status: str | None = None, start: datetime | None = None, end: datetime | None = None,
                page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=500),
                scope: Scope = Depends(require("analytics.view")), db: Session = Depends(get_db)):
    q = (select(VideoEvent, Camera).join(Camera, Camera.id == VideoEvent.camera_id)
         .where(VideoEvent.organisation_id == scope.org_id, scope.loc_filter(Camera.location_id)))
    if location_id:
        q = q.where(Camera.location_id == location_id)
    if camera_id:
        q = q.where(VideoEvent.camera_id == camera_id)
    if event_type:
        q = q.where(VideoEvent.event_type.in_(event_type.split(",")))
    if review_status:
        q = q.where(VideoEvent.review_status.in_(review_status.split(",")))
    if start:
        q = q.where(VideoEvent.end_at >= start)
    if end:
        q = q.where(VideoEvent.start_at < end)
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    rows = db.execute(q.order_by(VideoEvent.start_at.desc()).offset((page - 1) * page_size).limit(page_size)).all()
    zone_ids = {ev.zone_id for ev, _ in rows if ev.zone_id}
    zone_names = {z.id: z.name for z in db.scalars(select(CameraZone).where(CameraZone.id.in_(zone_ids)))} if zone_ids else {}
    names = _names(db, [ev.reviewed_by for ev, _ in rows])
    return {"items": [event_out(ev, cam, zone_names, names) for ev, cam in rows], "total": total, "page": page,
            "page_size": page_size, "note": "Detections are automatic and can be wrong. They are not findings."}


def _event(db: Session, scope: Scope, eid: int) -> tuple[VideoEvent, Camera]:
    ev = db.get(VideoEvent, eid)
    if ev is None or ev.organisation_id != scope.org_id:
        raise HTTPException(404, "not found")
    return ev, _camera(db, scope, ev.camera_id)


@router.get("/events/{event_id}/thumbnail")
def event_thumbnail(event_id: int, scope: Scope = Depends(require("analytics.view")), db: Session = Depends(get_db)):
    scope.require("video.view")
    ev, _ = _event(db, scope, event_id)
    base = (vision.get_settings().data_dir.resolve() / "analytics").resolve()
    p = Path(ev.thumbnail_path or "").resolve()
    if not ev.thumbnail_path or base not in p.parents or not p.is_file():
        raise HTTPException(404, "no thumbnail")
    return FileResponse(p, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})


class EventReviewIn(BaseModel):
    review_status: str = Field(pattern="^(unreviewed|valid|false_positive)$")


@router.post("/events/{event_id}/review")
def review_event(event_id: int, body: EventReviewIn, scope: Scope = Depends(require("analytics.manage")),
                 db: Session = Depends(get_db)):
    ev, cam = _event(db, scope, event_id)
    before = ev.review_status
    ev.review_status, ev.reviewed_by, ev.reviewed_at = body.review_status, scope.user.id, utcnow()
    audit(db, action="analytics.event_reviewed", org_id=scope.org_id, user_id=scope.user.id, entity_type="video_event",
          entity_id=ev.id, ip=scope.ip, details={"from": before, "to": body.review_status})
    db.commit()
    zn = {ev.zone_id: db.get(CameraZone, ev.zone_id).name} if ev.zone_id and db.get(CameraZone, ev.zone_id) else {}
    return event_out(ev, cam, zn, {scope.user.id: scope.user.full_name})


@router.get("/summary")
def summary(location_id: int, date_: date = Query(alias="date"), bucket_minutes: int = Query(15, ge=5, le=60),
            scope: Scope = Depends(require("analytics.view")), db: Session = Depends(get_db)):
    """Anonymous counts for one local day: occupancy, queue length, estimated wait, entries/exits, detections."""
    loc = db.get(Location, location_id)
    scope.check_object(loc, location_attr="id")
    tz = ZoneInfo(loc.timezone)
    start = datetime.combine(date_, datetime.min.time(), tz)
    end = datetime.combine(date_ + timedelta(days=1), datetime.min.time(), tz)
    cams = {c.id: c for c in db.scalars(select(Camera).where(Camera.location_id == loc.id))}
    zones = {z.id: z for z in db.scalars(select(CameraZone).where(CameraZone.camera_id.in_(list(cams) or [0])))}
    samples = list(db.scalars(select(AnalyticsSample).where(AnalyticsSample.location_id == loc.id,
                                                            AnalyticsSample.bucket_start >= start,
                                                            AnalyticsSample.bucket_start < end)))
    step = timedelta(minutes=bucket_minutes)
    nb = int((end - start) / step)

    def idx(t: datetime) -> int:
        return min(nb - 1, int((t - start) / step))

    def empty():
        return [{"samples": 0, "people_sum": 0, "people_max": 0, "vehicles_max": 0, "entries": 0, "exits": 0}
                for _ in range(nb)]
    series: dict[tuple[int, int], list[dict]] = {}
    for s in samples:
        b = series.setdefault((s.camera_id, s.zone_key), empty())[idx(s.bucket_start)]
        b["samples"] += s.samples
        b["people_sum"] += s.people_sum
        b["people_max"] = max(b["people_max"], s.people_max)
        b["vehicles_max"] = max(b["vehicles_max"], s.vehicles_max)
        b["entries"] += s.entries
        b["exits"] += s.exits
    # Transactions per bucket, for queue wait estimates (Little's law: wait ≈ queue length ÷ service rate).
    mapped = {}
    for m in db.scalars(select(RegisterCameraMapping).where(RegisterCameraMapping.camera_id.in_(list(cams) or [0]))):
        mapped.setdefault(m.camera_id, set()).add(m.register_id)

    def tx_counts(register_ids: set[int] | None) -> list[int]:
        q = select(Transaction.completed_at).where(Transaction.location_id == loc.id, Transaction.status.in_(SALE_STATUSES),
                                                   Transaction.completed_at >= start, Transaction.completed_at < end)
        if register_ids:
            q = q.where(Transaction.register_id.in_(register_ids))
        out = [0] * nb
        for (t,) in db.execute(q):
            out[idx(t)] += 1
        return out
    tx_cache: dict = {}
    labels = [(start + i * step).astimezone(tz).strftime("%H:%M") for i in range(nb)]
    out_series = []
    for (cid, key), buckets in sorted(series.items()):
        cam = cams.get(cid)
        z = zones.get(key) if key else None
        kind = z.zone_type if z else "frame"
        rows = []
        tx = None
        if kind == "queue":
            regs = frozenset(mapped.get(cid, set()))
            tx = tx_cache.setdefault(regs, tx_counts(set(regs) or None))
        for i, b in enumerate(buckets):
            avg = b["people_sum"] / b["samples"] if b["samples"] else None
            row = {"t": labels[i], "start": iso(start + i * step), "covered": b["samples"] > 0,
                   "people_avg": round(avg, 2) if avg is not None else None, "people_max": b["people_max"],
                   "vehicles_max": b["vehicles_max"], "entries": b["entries"], "exits": b["exits"]}
            if tx is not None:
                row["transactions"] = tx[i]
                rate = tx[i] / bucket_minutes  # transactions per minute
                row["est_wait_minutes"] = round(avg / rate, 1) if avg is not None and rate > 0 else None
            rows.append(row)
        out_series.append({"camera_id": cid, "camera_name": cam.name if cam else None, "zone_id": key or None,
                           "zone_name": z.name if z else "Whole picture", "kind": kind, "buckets": rows,
                           "totals": {"entries": sum(b["entries"] for b in buckets), "exits": sum(b["exits"] for b in buckets),
                                      "people_max": max((b["people_max"] for b in buckets), default=0)}})
    ev_counts = dict(db.execute(select(VideoEvent.event_type, func.count()).join(Camera, Camera.id == VideoEvent.camera_id)
                                .where(Camera.location_id == loc.id, VideoEvent.start_at >= start, VideoEvent.start_at < end)
                                .group_by(VideoEvent.event_type)).all())
    tables = []
    for z in sorted((z for z in zones.values() if z.zone_type == "table"), key=lambda z: z.id):
        evs = list(db.scalars(select(VideoEvent).where(VideoEvent.zone_id == z.id, VideoEvent.event_type == "table_dirty",
                                                       VideoEvent.start_at >= start, VideoEvent.start_at < end)
                              .order_by(VideoEvent.start_at)))
        cleared = [(e.end_at - e.start_at).total_seconds() / 60 for e in evs if (e.details or {}).get("outcome") == "cleared"]
        still = next((e for e in reversed(evs) if (e.details or {}).get("outcome") == "open"), None)
        tables.append({"zone_id": z.id, "zone_name": z.name, "camera_name": cams[z.camera_id].name,
                       "marked_clean_at": (z.config or {}).get("reference_at"), "times_left": len(evs),
                       "cleared": len(cleared), "reoccupied": sum((e.details or {}).get("outcome") == "reoccupied" for e in evs),
                       "avg_minutes_to_clear": round(sum(cleared) / len(cleared), 1) if cleared else None,
                       "longest_minutes": round(max(cleared), 1) if cleared else None,
                       "not_clear_since": iso(still.start_at) if still else None})
    bins = []
    for z in sorted((z for z in zones.values() if z.zone_type == "bin"), key=lambda z: z.id):
        evs = list(db.scalars(select(VideoEvent).where(VideoEvent.zone_id == z.id, VideoEvent.event_type == "bin_overflow",
                                                       VideoEvent.start_at >= start, VideoEvent.start_at < end)
                              .order_by(VideoEvent.start_at)))
        tidied = [(e.end_at - e.start_at).total_seconds() / 60 for e in evs if (e.details or {}).get("outcome") == "tidied"]
        still = next((e for e in reversed(evs) if (e.details or {}).get("outcome") == "open"), None)
        changes = db.scalar(select(func.count()).select_from(VideoEvent).where(
            VideoEvent.zone_id == z.id, VideoEvent.event_type == "bin_service", VideoEvent.start_at >= start,
            VideoEvent.start_at < end))
        last = db.scalar(select(func.max(VideoEvent.start_at)).where(VideoEvent.zone_id == z.id,
                                                                     VideoEvent.event_type == "bin_service",
                                                                     VideoEvent.start_at < end))
        bins.append({"zone_id": z.id, "zone_name": z.name, "camera_name": cams[z.camera_id].name,
                     "marked_clean_at": (z.config or {}).get("reference_at"), "times_overflowing": len(evs),
                     "avg_minutes_to_tidy": round(sum(tidied) / len(tidied), 1) if tidied else None,
                     "longest_minutes": round(max(tidied), 1) if tidied else None,
                     "not_tidy_since": iso(still.start_at) if still else None,
                     "bag_changes": changes, "last_bag_change": iso(last)})
    audit(db, action="analytics.summary_viewed", org_id=scope.org_id, user_id=scope.user.id, entity_type="location",
          entity_id=loc.id, ip=scope.ip, details={"date": date_.isoformat()})
    db.commit()
    return {"location": {"id": loc.id, "name": loc.name, "timezone": loc.timezone}, "date": date_.isoformat(),
            "bucket_minutes": bucket_minutes, "series": out_series, "events": ev_counts, "tables": tables, "bins": bins,
            "notes": ["Counts are anonymous estimates from an automatic detector and can be wrong.",
                      "Estimated wait uses Little's law: average queue length divided by completed transactions per "
                      "minute (at registers mapped to the camera, else the whole store). It is a rough guide only. "
                      "Online and delivery orders are counted as served too, so the estimate reads low.",
                      "Table timing is experimental: it compares each table with a picture of it clean, while nobody is at "
                      "it. Moved chairs, lighting changes or a different tablecloth can look like a table not cleared; "
                      "mark the table clean again when that happens.",
                      "Bin checks are experimental: a lidded bin's fill level can't be seen, only rubbish on or around it "
                      "or the lid pushed open. A bag change is counted when someone stays at the bin for 30 seconds or more."]}


@router.post("/run")
def run_now(scope: Scope = Depends(require("analytics.manage"))):
    """Queue an analysis pass now (it also runs every minute)."""
    from app.workers.tasks import analytics_run
    r = analytics_run.delay()
    try:
        result = r.get(timeout=1) if r.ready() else None
    except Exception:
        result = None
    return {"queued": True, "result": result}
