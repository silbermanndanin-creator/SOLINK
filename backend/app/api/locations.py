import logging
from datetime import date, datetime
from urllib.parse import urlsplit, urlunsplit

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import Scope, require, resolve_location_ids
from app.api.serializers import iso
from app.core.db import get_db
from app.core.money import MoneyParseError, parse_money_to_cents
from app.core.security import decrypt_secret, encrypt_secret
from app.core.timeutil import utcnow
from app.models import (Camera, CameraHealthEvent, CameraStream, ClockCalibration, Location, ReconciliationRecord,
                        Register, RegisterCameraMapping, SavedClip, Transaction, TransactionEvent, VideoEvent,
                        VideoSegment)
from app.services.audit import audit
from app.services.playback import add_calibration, calibration_stats

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["locations"])


def loc_out(l: Location) -> dict:
    return {"id": l.id, "code": l.code, "name": l.name, "address": l.address, "timezone": l.timezone,
            "trading_hours": l.trading_hours, "is_demo": l.is_demo}


@router.get("/locations")
def list_locations(scope: Scope = Depends(require("dashboard.view")), db: Session = Depends(get_db)):
    q = select(Location).where(Location.organisation_id == scope.org_id, scope.loc_filter(Location.id)).order_by(Location.name)
    return [loc_out(l) for l in db.scalars(q)]


class LocationIn(BaseModel):
    code: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=2, max_length=200)
    address: str | None = None
    timezone: str = "Australia/Sydney"
    trading_hours: dict = Field(default_factory=dict)

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v):
        from zoneinfo import ZoneInfo
        ZoneInfo(v)
        return v

    @field_validator("trading_hours")
    @classmethod
    def _th(cls, v):
        import re
        for day, spans in v.items():
            if day not in ("mon", "tue", "wed", "thu", "fri", "sat", "sun"):
                raise ValueError(f"bad day {day}")
            for s in spans:
                if len(s) != 2 or not all(re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d|24:00", x) for x in s):
                    raise ValueError("spans must be [\"HH:MM\",\"HH:MM\"]")
        return v


@router.post("/locations", status_code=201)
def create_location(body: LocationIn, scope: Scope = Depends(require("locations.manage")), db: Session = Depends(get_db)):
    if db.scalar(select(Location.id).where(Location.organisation_id == scope.org_id, Location.code == body.code)):
        raise HTTPException(409, "location code exists")
    l = Location(organisation_id=scope.org_id, **body.model_dump())
    db.add(l)
    audit(db, action="location.created", org_id=scope.org_id, user_id=scope.user.id, entity_type="location", ip=scope.ip,
          details={"code": body.code})
    db.commit()
    return loc_out(l)


@router.put("/locations/{lid}")
def update_location(lid: int, body: LocationIn, scope: Scope = Depends(require("locations.manage")), db: Session = Depends(get_db)):
    l = db.get(Location, lid)
    scope.check_object(l, location_attr="id")
    for k, v in body.model_dump().items():
        setattr(l, k, v)
    audit(db, action="location.updated", org_id=scope.org_id, user_id=scope.user.id, entity_type="location", entity_id=lid, ip=scope.ip)
    db.commit()
    return loc_out(l)


# ------------------------------------------------------------------ registers
def reg_out(db: Session, r: Register) -> dict:
    maps = list(db.scalars(select(RegisterCameraMapping).where(RegisterCameraMapping.register_id == r.id)
                           .order_by(RegisterCameraMapping.is_primary.desc(), RegisterCameraMapping.priority)))
    cams = {c.id: c.name for c in db.scalars(select(Camera).where(Camera.id.in_([m.camera_id for m in maps])))} if maps else {}
    st = calibration_stats(db, r.id)
    return {"id": r.id, "location_id": r.location_id, "code": r.code, "name": r.name,
            "clock_offset_seconds": r.clock_offset_seconds, "auto_created": r.auto_created,
            "calibration": {**st, "last_at": iso(st["last_at"])},
            "cameras": [{"mapping_id": m.id, "camera_id": m.camera_id, "camera_name": cams.get(m.camera_id),
                         "is_primary": m.is_primary, "priority": m.priority, "camera_offset_seconds": m.camera_offset_seconds,
                         "pre_event_seconds": m.pre_event_seconds, "post_event_seconds": m.post_event_seconds} for m in maps]}


@router.get("/registers")
def list_registers(location_id: int | None = None, scope: Scope = Depends(require("transactions.view")),
                   db: Session = Depends(get_db)):
    loc_ids = resolve_location_ids(scope, db, location_id)
    return [reg_out(db, r) for r in db.scalars(select(Register).where(Register.location_id.in_(loc_ids)).order_by(Register.code))]


class RegisterIn(BaseModel):
    location_id: int
    code: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=120)
    clock_offset_seconds: float = 0.0


@router.post("/registers", status_code=201)
def create_register(body: RegisterIn, scope: Scope = Depends(require("locations.manage")), db: Session = Depends(get_db)):
    scope.check_object(db.get(Location, body.location_id), location_attr="id")
    if db.scalar(select(Register.id).where(Register.location_id == body.location_id, Register.code == body.code)):
        raise HTTPException(409, "register code exists at this location")
    r = Register(organisation_id=scope.org_id, **body.model_dump())
    db.add(r)
    db.commit()
    return reg_out(db, r)


class RegisterPatch(BaseModel):
    name: str | None = None
    clock_offset_seconds: float | None = Field(default=None, ge=-86400, le=86400)


@router.patch("/registers/{rid}")
def patch_register(rid: int, body: RegisterPatch, scope: Scope = Depends(require("locations.manage")), db: Session = Depends(get_db)):
    r = db.get(Register, rid)
    scope.check_object(r)
    for k, v in body.model_dump(exclude_none=True).items():
        setattr(r, k, v)
    r.auto_created = False
    audit(db, action="register.updated", org_id=scope.org_id, user_id=scope.user.id, entity_type="register", entity_id=rid,
          ip=scope.ip, details=body.model_dump(exclude_none=True))
    db.commit()
    return reg_out(db, r)


class MappingIn(BaseModel):
    camera_id: int
    is_primary: bool = False
    priority: int = 0
    camera_offset_seconds: float = Field(default=0.0, ge=-86400, le=86400)
    pre_event_seconds: int | None = Field(default=None, ge=0, le=3600)
    post_event_seconds: int | None = Field(default=None, ge=0, le=3600)


@router.post("/registers/{rid}/cameras", status_code=201)
def map_camera(rid: int, body: MappingIn, scope: Scope = Depends(require("cameras.manage")), db: Session = Depends(get_db)):
    r = db.get(Register, rid)
    scope.check_object(r)
    cam = db.get(Camera, body.camera_id)
    scope.check_object(cam)
    if cam.location_id != r.location_id:
        raise HTTPException(422, "camera and register must be at the same location")
    m = db.scalar(select(RegisterCameraMapping).where(RegisterCameraMapping.register_id == rid,
                                                      RegisterCameraMapping.camera_id == body.camera_id))
    if m is None:
        m = RegisterCameraMapping(register_id=rid, camera_id=body.camera_id)
        db.add(m)
    if body.is_primary:
        for other in db.scalars(select(RegisterCameraMapping).where(RegisterCameraMapping.register_id == rid)):
            other.is_primary = False
    for k, v in body.model_dump().items():
        setattr(m, k, v)
    audit(db, action="register.camera_mapped", org_id=scope.org_id, user_id=scope.user.id, entity_type="register",
          entity_id=rid, ip=scope.ip, details={"camera_id": body.camera_id})
    db.commit()
    return reg_out(db, r)


@router.delete("/registers/{rid}/cameras/{camera_id}")
def unmap_camera(rid: int, camera_id: int, scope: Scope = Depends(require("cameras.manage")), db: Session = Depends(get_db)):
    r = db.get(Register, rid)
    scope.check_object(r)
    m = db.scalar(select(RegisterCameraMapping).where(RegisterCameraMapping.register_id == rid,
                                                      RegisterCameraMapping.camera_id == camera_id))
    if m:
        db.delete(m)
        db.commit()
    return reg_out(db, r)


class CalibrationIn(BaseModel):
    transaction_event_id: int | None = None
    pos_time: datetime | None = None
    video_time: datetime
    camera_id: int | None = None


@router.post("/registers/{rid}/calibrations", status_code=201)
def calibrate(rid: int, body: CalibrationIn, scope: Scope = Depends(require("cameras.manage")), db: Session = Depends(get_db)):
    """Operator observed the POS event (e.g. drawer opening) on video at video_time."""
    r = db.get(Register, rid)
    scope.check_object(r)
    pos_time = body.pos_time
    if body.transaction_event_id:
        ev = db.get(TransactionEvent, body.transaction_event_id)
        scope.check_object(ev)
        if ev.register_id != rid:
            raise HTTPException(422, "event belongs to a different register")
        pos_time = ev.source_event_time
    if pos_time is None or pos_time.tzinfo is None or body.video_time.tzinfo is None:
        raise HTTPException(422, "pos_time (or transaction_event_id) and video_time must be timezone-aware")
    if abs((body.video_time - pos_time).total_seconds()) > 6 * 3600:
        raise HTTPException(422, "offset larger than 6 hours: check the timezone of the entered times")
    st = add_calibration(db, org_id=scope.org_id, register=r, pos_time=pos_time, video_time=body.video_time,
                         camera_id=body.camera_id, event_id=body.transaction_event_id, user_id=scope.user.id)
    audit(db, action="register.calibrated", org_id=scope.org_id, user_id=scope.user.id, entity_type="register",
          entity_id=rid, ip=scope.ip, details={"offset_seconds": r.clock_offset_seconds})
    db.commit()
    return reg_out(db, r)


# ------------------------------------------------------------------ cameras (registration; live video is Phase 2)
def _strip_credentials(url: str) -> str:
    p = urlsplit(url)
    if p.scheme not in ("rtsp", "rtsps", "http", "https"):
        raise HTTPException(422, "stream URL must be rtsp://, rtsps://, http:// or https://")
    host = p.hostname or ""
    netloc = host + (f":{p.port}" if p.port else "")
    return urlunsplit((p.scheme, netloc, p.path, p.query, ""))


def cam_out(db: Session, c: Camera, *, show_urls: bool = False) -> dict:
    streams = list(db.scalars(select(CameraStream).where(CameraStream.camera_id == c.id)))
    return {"id": c.id, "location_id": c.location_id, "name": c.name, "description": c.description, "area": c.area,
            "manufacturer": c.manufacturer, "model": c.model, "source_type": c.source_type, "status": c.status,
            "enabled": c.enabled, "recording_enabled": c.recording_enabled,
            "record_schedule": c.record_schedule, "audio_enabled": c.audio_enabled,
            "last_seen_at": iso(c.last_seen_at), "is_demo": c.is_demo, "has_credentials": bool(c.username_enc),
            # Stream URLs never include credentials, and are shown only to users who manage cameras.
            "streams": [{"kind": s.kind, "url": decrypt_secret(s.url_enc) if show_urls else None, "codec": s.codec,
                         "width": s.width,
                         "height": s.height, "fps": s.fps} for s in streams]}


@router.get("/cameras")
def list_cameras(location_id: int | None = None, scope: Scope = Depends(require("cameras.view")), db: Session = Depends(get_db)):
    loc_ids = resolve_location_ids(scope, db, location_id)
    show = scope.can("cameras.manage")
    return [cam_out(db, c, show_urls=show)
            for c in db.scalars(select(Camera).where(Camera.location_id.in_(loc_ids)).order_by(Camera.name))]


class StreamIn(BaseModel):
    kind: str = Field(pattern="^(main|sub)$")
    url: str = Field(min_length=8, max_length=1000)
    codec: str | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None


class CameraIn(BaseModel):
    location_id: int
    name: str = Field(min_length=1, max_length=120)
    description: str | None = None
    area: str | None = None
    manufacturer: str | None = None
    model: str | None = None
    source_type: str = Field(default="rtsp", pattern="^(rtsp|onvif|nvr|simulated)$")
    onvif_host: str | None = None
    username: str | None = None
    password: str | None = None
    recording_enabled: bool = True
    record_schedule: str = Field(default="always", pattern="^(always|trading_hours)$")
    streams: list[StreamIn] = Field(default_factory=list)


@router.post("/cameras", status_code=201)
def create_camera(body: CameraIn, scope: Scope = Depends(require("cameras.manage")), db: Session = Depends(get_db)):
    scope.check_object(db.get(Location, body.location_id), location_attr="id")
    user, pwd = body.username, body.password
    for s in body.streams:  # credentials embedded in a URL are moved to encrypted storage
        p = urlsplit(s.url)
        if p.username and not user:
            user, pwd = p.username, p.password
    c = Camera(organisation_id=scope.org_id, location_id=body.location_id, name=body.name, description=body.description,
               area=body.area, manufacturer=body.manufacturer, model=body.model, source_type=body.source_type,
               onvif_host=body.onvif_host, username_enc=encrypt_secret(user), password_enc=encrypt_secret(pwd),
               recording_enabled=body.recording_enabled, record_schedule=body.record_schedule, status="unknown")
    db.add(c)
    db.flush()
    for s in body.streams:
        db.add(CameraStream(camera_id=c.id, kind=s.kind, url_enc=encrypt_secret(_strip_credentials(s.url)), codec=s.codec,
                            width=s.width, height=s.height, fps=s.fps))
    audit(db, action="camera.created", org_id=scope.org_id, user_id=scope.user.id, entity_type="camera", entity_id=c.id,
          ip=scope.ip, details={"name": c.name})
    db.commit()
    _relay_sync(db)
    return cam_out(db, c, show_urls=True)


def _relay_sync(db: Session) -> None:
    """Best effort: push camera changes to the video relay now (the worker also reconciles every minute)."""
    from app.core.config import get_settings
    from app.services.media import RelayError, reconcile_paths
    if not get_settings().media_enabled:
        return
    try:
        reconcile_paths(db)
    except (RelayError, ValueError) as exc:
        log.warning("relay sync failed: %s", exc)


class CameraPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    area: str | None = None
    description: str | None = None
    enabled: bool | None = None
    recording_enabled: bool | None = None
    record_schedule: str | None = Field(default=None, pattern="^(always|trading_hours)$")
    audio_enabled: bool | None = None
    # Required to turn audio on: recording conversations can be unlawful (e.g. NSW Surveillance Devices Act 2007).
    audio_legal_acknowledgement: bool = False
    username: str | None = None
    password: str | None = None
    streams: list[StreamIn] | None = None


@router.patch("/cameras/{cid}")
def patch_camera(cid: int, body: CameraPatch, scope: Scope = Depends(require("cameras.manage")),
                 db: Session = Depends(get_db)):
    c = db.get(Camera, cid)
    scope.check_object(c)
    changes = body.model_dump(exclude_none=True, exclude={"password", "username", "streams", "audio_legal_acknowledgement"})
    if body.audio_enabled and not c.audio_enabled and not body.audio_legal_acknowledgement:
        raise HTTPException(422, "Enabling audio requires confirming you have legal advice that recording audio at "
                                 "this location is lawful (audio_legal_acknowledgement).")
    for k, v in changes.items():
        setattr(c, k, v)
    # Username and password change independently (an empty field in the edit form means "keep")
    if body.username is not None:
        c.username_enc = encrypt_secret(body.username or None)
        changes["credentials"] = "updated"
    if body.password is not None:
        c.password_enc = encrypt_secret(body.password or None)
        changes["credentials"] = "updated"
    if body.streams is not None:
        for old in db.scalars(select(CameraStream).where(CameraStream.camera_id == c.id)):
            db.delete(old)
        db.flush()
        for st in body.streams:
            db.add(CameraStream(camera_id=c.id, kind=st.kind, url_enc=encrypt_secret(_strip_credentials(st.url)),
                                codec=st.codec, width=st.width, height=st.height, fps=st.fps))
        changes["streams"] = "updated"
    if body.enabled is False:
        c.status = "disabled"
    elif body.enabled and c.status == "disabled":
        c.status = "unknown"
    audit(db, action="camera.updated", org_id=scope.org_id, user_id=scope.user.id, entity_type="camera", entity_id=c.id,
          ip=scope.ip, details=changes)
    db.commit()
    _relay_sync(db)
    return cam_out(db, c, show_urls=True)


@router.delete("/cameras/{cid}", status_code=204)
def delete_camera(cid: int, scope: Scope = Depends(require("cameras.manage")), db: Session = Depends(get_db)):
    """Remove a camera that has no footage (e.g. registered with the wrong address).

    A camera with recordings, clips or video events is evidence-bearing: it can be disabled, never deleted here.
    """
    c = db.get(Camera, cid)
    scope.check_object(c)
    for model, what in ((VideoSegment, "recordings"), (SavedClip, "saved clips"), (VideoEvent, "video events")):
        if db.scalar(select(func.count()).select_from(model).where(model.camera_id == cid)):
            raise HTTPException(409, f"This camera has {what}, so it can't be removed. Disable it instead; "
                                     "its footage is deleted by the retention policy.")
    audit(db, action="camera.deleted", org_id=scope.org_id, user_id=scope.user.id, entity_type="camera", entity_id=c.id,
          ip=scope.ip, details={"name": c.name})
    db.delete(c)
    db.commit()
    _relay_sync(db)  # removes the camera's relay path


@router.get("/cameras/{cid}/health")
def camera_health(cid: int, scope: Scope = Depends(require("cameras.view")), db: Session = Depends(get_db)):
    c = db.get(Camera, cid)
    scope.check_object(c)
    evs = db.scalars(select(CameraHealthEvent).where(CameraHealthEvent.camera_id == cid)
                     .order_by(CameraHealthEvent.occurred_at.desc()).limit(100))
    return [{"event_type": e.event_type, "occurred_at": iso(e.occurred_at), "details": e.details, "is_demo": e.is_demo}
            for e in evs]


# ------------------------------------------------------------------ reconciliation (manual cash counts)
class ReconIn(BaseModel):
    register_id: int
    business_date: date
    shift_ref: str = "day"
    expected_cash: str
    counted_cash: str
    counted_by: str | None = None
    notes: str | None = None


@router.post("/reconciliations", status_code=201)
def add_reconciliation(body: ReconIn, scope: Scope = Depends(require("pos.import")), db: Session = Depends(get_db)):
    r = db.get(Register, body.register_id)
    scope.check_object(r)
    try:
        exp, cnt = parse_money_to_cents(body.expected_cash), parse_money_to_cents(body.counted_cash)
    except MoneyParseError as exc:
        raise HTTPException(422, str(exc)) from exc
    if exp is None or cnt is None:
        raise HTTPException(422, "expected and counted cash are required")
    rec = ReconciliationRecord(organisation_id=scope.org_id, location_id=r.location_id, register_id=r.id,
                               business_date=body.business_date, shift_ref=body.shift_ref, expected_cash_cents=exp,
                               counted_cash_cents=cnt, variance_cents=cnt - exp, counted_by=body.counted_by,
                               counted_at=utcnow(), notes=body.notes)
    db.add(rec)
    db.flush()
    from datetime import timedelta
    from app.rules.engine import evaluate_range
    created = evaluate_range(db, scope.org_id, rec.counted_at - timedelta(seconds=1), rec.counted_at + timedelta(seconds=1))
    db.commit()
    return {"id": rec.id, "variance_cents": rec.variance_cents, "exceptions_created": created}


@router.get("/reconciliations")
def list_reconciliations(location_id: int | None = None, scope: Scope = Depends(require("transactions.view")),
                         db: Session = Depends(get_db)):
    loc_ids = resolve_location_ids(scope, db, location_id)
    rows = db.scalars(select(ReconciliationRecord).where(ReconciliationRecord.location_id.in_(loc_ids))
                      .order_by(ReconciliationRecord.business_date.desc()).limit(200))
    return [{"id": r.id, "register_id": r.register_id, "business_date": r.business_date.isoformat(), "shift_ref": r.shift_ref,
             "expected_cash_cents": r.expected_cash_cents, "counted_cash_cents": r.counted_cash_cents,
             "variance_cents": r.variance_cents, "counted_by": r.counted_by, "notes": r.notes, "is_demo": r.is_demo}
            for r in rows]
