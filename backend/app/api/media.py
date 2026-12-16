"""Live view, recorded playback and clip export, proxied from the video relay.

Browsers never receive RTSP URLs, relay credentials or relay addresses. They get short-lived (default 5 min),
camera-scoped tokens and fetch HLS / fMP4 through these endpoints. Every view and export is audited.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import jwt
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import Scope, require
from app.api.serializers import iso
from app.core.config import get_settings
from app.core.db import get_db
from app.core.security import issue_media_token, verify_media_token
from app.core.timeutil import format_au, utcnow
from app.models import (Camera, ExceptionEvent, Location, Register, RetentionPolicy, SavedClip, Transaction,
                        TransactionEvent, User, VideoSegment)
from app.services import media as media_svc
from app.services.audit import audit
from app.services.playback import coverage

router = APIRouter(prefix="/api/media", tags=["video"])
APP_VERSION = "0.4.0"
_SAFE_FILE = re.compile(r"^[A-Za-z0-9_.\-]+(/[A-Za-z0-9_.\-]+)*$")


def _settings_or_503():
    s = get_settings()
    if not s.media_enabled:
        raise HTTPException(503, "video relay is not configured")
    return s


def _camera(db: Session, scope: Scope, cid: int) -> Camera:
    cam = db.get(Camera, cid)
    scope.check_object(cam)
    return cam


def _aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise HTTPException(422, "times must include a UTC offset")
    return dt.astimezone(UTC)


@router.get("/status")
def media_status(scope: Scope = Depends(require("cameras.view"))):
    s = get_settings()
    return {"enabled": s.media_enabled, "token_ttl_seconds": s.media_token_ttl_seconds,
            "max_clip_seconds": s.max_clip_seconds}


@router.get("/storage")
def storage(scope: Scope = Depends(require("settings.manage")), db: Session = Depends(get_db)):
    """Recording storage on this server: footage size, cap, free space and roughly how many days fit."""
    from sqlalchemy import func
    s = get_settings()
    st = media_svc.storage_status(db)
    day_ago = utcnow() - timedelta(days=1)
    last_day = int(db.scalar(select(func.coalesce(func.sum(VideoSegment.size_bytes), 0))
                             .where(VideoSegment.start_at >= day_ago)) or 0)
    org_used = int(db.scalar(select(func.coalesce(func.sum(VideoSegment.size_bytes), 0))
                             .where(VideoSegment.organisation_id == scope.org_id)) or 0)
    limits = [st["max_bytes"]] if st["max_bytes"] else []
    if st["free_bytes"] is not None:  # whichever runs out first: the cap or the disk
        limits.append(max(st["free_bytes"] + st["used_bytes"] - st["min_free_bytes"], 0))
    budget = min(limits) if limits else None
    return {"enabled": s.media_enabled, "used_bytes": st["used_bytes"], "organisation_used_bytes": org_used,
            "held_bytes": st["held_bytes"], "max_bytes": st["max_bytes"], "min_free_bytes": st["min_free_bytes"],
            "free_bytes": st["free_bytes"], "disk_bytes": st["disk_bytes"], "oldest_recording": iso(st["oldest_recording"]),
            "last_24h_bytes": last_day,
            "estimated_days": round(budget / last_day, 1) if budget and last_day else None,
            "trading_margin_minutes": s.record_trading_margin_minutes}


# ------------------------------------------------------------------------------------------------ sessions
class SessionIn(BaseModel):
    kind: str = Field(pattern="^(live|playback)$")
    start: datetime | None = None
    end: datetime | None = None
    purpose: str | None = Field(default=None, max_length=200)


@router.post("/cameras/{cid}/session")
def open_session(cid: int, body: SessionIn, request: Request, scope: Scope = Depends(require("video.view")),
                 db: Session = Depends(get_db)):
    """Issue a short-lived token for one camera. Live: HLS URL. Playback: fMP4 URL for [start, end]."""
    s = _settings_or_503()
    cam = _camera(db, scope, cid)
    if not cam.enabled:
        raise HTTPException(409, "camera is disabled")
    now = utcnow()
    if body.kind == "live":
        start = end = now
    else:
        if not body.start or not body.end:
            raise HTTPException(422, "start and end are required for playback")
        start, end = _aware(body.start), _aware(body.end)
        if not (0 < (end - start).total_seconds() <= 6 * 3600):
            raise HTTPException(422, "playback window must be between 0 and 6 hours")
    token = issue_media_token(org_id=scope.org_id, user_id=scope.user.id, camera_id=cam.id, start=start, end=end,
                              kind=body.kind)
    audit(db, action=f"video.{body.kind}_viewed", org_id=scope.org_id, user_id=scope.user.id, entity_type="camera",
          entity_id=cam.id, ip=scope.ip, details={"start": iso(start), "end": iso(end), "purpose": body.purpose})
    db.commit()
    out = {"camera_id": cam.id, "kind": body.kind, "token": token, "expires_in": s.media_token_ttl_seconds}
    if body.kind == "live":
        out["hls_url"] = f"/api/media/live/{cam.id}/index.m3u8?token={token}"
    else:
        dur = (end - start).total_seconds()
        out["playback_url"] = (f"/api/media/playback/{cam.id}?start={start.isoformat().replace('+00:00', 'Z')}"
                               f"&duration={dur:.3f}&token={token}")
        out["start"], out["end"] = iso(start), iso(end)
        out["recordings"] = _spans(db, cam.id, start, end)
    return out


def _check_token(token: str | None, cid: int, kind: str) -> dict:
    if not token:
        raise HTTPException(401, "media token required")
    try:
        claims = verify_media_token(token)
    except jwt.ExpiredSignatureError:
        raise HTTPException(401, "media token expired") from None
    except jwt.InvalidTokenError:
        raise HTTPException(401, "invalid media token") from None
    if claims.get("cam") != cid or claims.get("k", "playback") != kind:
        raise HTTPException(403, "token is not valid for this camera")
    return claims


def _with_token(uri: str, token: str) -> str:
    return uri + ("&" if "?" in uri else "?") + "token=" + token


def rewrite_playlist(text: str, token: str) -> str:
    """Append the media token to every URI in an HLS playlist so segment requests stay authorised."""
    out = []
    for line in text.splitlines():
        if line and not line.startswith("#"):
            line = _with_token(line, token)
        elif 'URI="' in line:
            line = re.sub(r'URI="([^"]+)"', lambda m: f'URI="{_with_token(m.group(1), token)}"', line)
        out.append(line)
    return "\n".join(out) + "\n"


@router.get("/live/{cid}/{file:path}")
async def live_proxy(cid: int, file: str, request: Request, token: str | None = None):
    s = _settings_or_503()
    _check_token(token, cid, "live")
    if not _SAFE_FILE.match(file) or ".." in file:
        raise HTTPException(400, "bad path")
    params = {k: v for k, v in request.query_params.items() if k != "token"}
    url = f"{s.media_relay_hls_url.rstrip('/')}/{media_svc.path_name(cid)}/{file}"
    async with httpx.AsyncClient(auth=(s.media_relay_user, s.media_relay_password), timeout=20,
                                 follow_redirects=True) as c:
        try:
            r = await c.get(url, params=params)
        except httpx.HTTPError:
            raise HTTPException(502, "video relay unreachable") from None
    if r.status_code == 404:
        raise HTTPException(404, "live stream not available (camera offline or starting)")
    if r.status_code >= 400:
        raise HTTPException(502, "video relay error")
    ctype = r.headers.get("content-type", "application/octet-stream")
    headers = {"Cache-Control": "no-store"}
    if file.endswith(".m3u8"):
        return Response(rewrite_playlist(r.text, token), media_type="application/vnd.apple.mpegurl", headers=headers)
    return Response(r.content, media_type=ctype, headers=headers)


def _spans(db: Session, cid: int, start: datetime, end: datetime) -> list[dict]:
    """Recorded spans in the window: live from the relay when reachable (it is authoritative and current),
    otherwise from the segment index."""
    try:
        spans = media_svc.relay_spans(cid, start, end)
    except media_svc.RelayError:
        return media_svc.merged_spans(db, cid, start, end)
    return [{"start": iso(a), "end": iso(b), "seconds": round((b - a).total_seconds(), 1)} for a, b in spans]


@router.get("/playback/{cid}")
async def playback_proxy(cid: int, start: datetime, duration: float = Query(gt=0, le=6 * 3600),
                         token: str | None = None):
    s = _settings_or_503()
    claims = _check_token(token, cid, "playback")
    start = _aware(start)
    if start.timestamp() < claims["s"] - 1 or start.timestamp() + duration > claims["e"] + 1:
        raise HTTPException(403, "requested time is outside the authorised window")
    client = httpx.AsyncClient(auth=(s.media_relay_user, s.media_relay_password), timeout=httpx.Timeout(30, read=120))
    req = client.build_request("GET", s.media_relay_playback_url.rstrip("/") + "/get",
                               params={"path": media_svc.path_name(cid), "start": start.isoformat(),
                                       "duration": f"{duration:.3f}"})
    try:
        r = await client.send(req, stream=True)
    except httpx.HTTPError:
        await client.aclose()
        raise HTTPException(502, "video relay unreachable") from None
    if r.status_code >= 400:
        await r.aclose()
        await client.aclose()
        raise HTTPException(404 if r.status_code == 404 else 502, "no recording for this time" if r.status_code == 404
                            else "video relay error")

    async def body():
        try:
            async for chunk in r.aiter_raw():
                yield chunk
        finally:
            await r.aclose()
            await client.aclose()

    return StreamingResponse(body(), media_type="video/mp4", headers={"Cache-Control": "no-store"})


@router.get("/cameras/{cid}/recordings")
def recordings(cid: int, start: datetime, end: datetime, scope: Scope = Depends(require("video.view")),
               db: Session = Depends(get_db)):
    cam = _camera(db, scope, cid)
    start, end = _aware(start), _aware(end)
    if not (0 < (end - start).total_seconds() <= 7 * 86400):
        raise HTTPException(422, "range must be between 0 and 7 days")
    spans = _spans(db, cam.id, start, end)
    return {"camera_id": cam.id, "start": iso(start), "end": iso(end), "spans": spans,
            "recorded_seconds": round(sum(x["seconds"] for x in spans), 1)}


# ------------------------------------------------------------------------------------------------ clips
class ClipIn(BaseModel):
    camera_id: int
    start: datetime
    end: datetime
    title: str | None = Field(default=None, max_length=200)
    transaction_id: int | None = None
    exception_id: int | None = None


def clip_out(c: SavedClip, cam: Camera | None = None) -> dict:
    return {"id": c.id, "camera_id": c.camera_id, "camera_name": cam.name if cam else None, "title": c.title,
            "start": iso(c.start_at), "end": iso(c.end_at), "duration_seconds": c.duration_seconds,
            "status": c.status, "reason": c.reason, "sha256": c.sha256, "size_bytes": c.size_bytes,
            "manifest_sha256": c.manifest_sha256, "transaction_id": c.transaction_id,
            "exception_id": c.exception_event_id, "retain_until": iso(c.retain_until), "created_at": iso(c.created_at),
            "is_redacted": c.is_redacted, "derived_from_clip_id": c.derived_from_clip_id, "retention_hold": c.retention_hold,
            "derivation": ({k: v for k, v in c.derivation.items() if k in ("mode", "regions", "reason", "audio", "auto_faces")}
                           if c.derivation else None),
            "download_url": f"/api/media/clips/{c.id}/download" if c.status == "ready" else None,
            "manifest_url": f"/api/media/clips/{c.id}/manifest" if c.manifest_path else None}


def _download(s, cid: int, start: datetime, seconds: float, dest: Path) -> None:
    with httpx.stream("GET", s.media_relay_playback_url.rstrip("/") + "/get",
                      params={"path": media_svc.path_name(cid), "start": start.astimezone(UTC).isoformat(),
                              "duration": f"{seconds:.3f}", "format": "mp4"},
                      auth=(s.media_relay_user, s.media_relay_password), timeout=httpx.Timeout(30, read=300)) as r:
        if r.status_code >= 400:
            raise ValueError(f"relay returned {r.status_code}")
        with dest.open("wb") as f:
            for chunk in r.iter_bytes():
                f.write(chunk)


def _concat(parts: list[Path], dest: Path, listfile: Path) -> None:
    """Join MP4 parts without re-encoding (FFmpeg concat demuxer, stream copy)."""
    # Absolute paths: the data directory may be configured relative to the working directory.
    def q(p: Path) -> str:
        return "'" + str(p.resolve()).replace("'", "'\\''") + "'"
    listfile.write_text("".join(f"file {q(p)}\n" for p in parts))
    try:
        r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(listfile.resolve()),
                            "-map", "0", "-c", "copy", "-movflags", "+faststart", str(dest.resolve())],
                           capture_output=True, text=True, timeout=600)
    finally:
        listfile.unlink(missing_ok=True)
    if r.returncode != 0:
        raise ValueError("could not join recorded parts")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _probe(path: Path) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration,format_name:stream=codec_type,codec_name,"
                        "width,height", "-of", "json", str(path)], capture_output=True, text=True, timeout=60, check=False)
    if r.returncode != 0:
        raise ValueError("exported file is not a readable video")
    info = json.loads(r.stdout or "{}")
    if "mp4" not in info.get("format", {}).get("format_name", "") or not any(
            st.get("codec_type") == "video" for st in info.get("streams", [])):
        raise ValueError("exported file is not an MP4 with a video track")
    return info


def _clip_retention(db: Session, org_id: int, location_id: int) -> datetime | None:
    pol = db.scalar(select(RetentionPolicy).where(RetentionPolicy.organisation_id == org_id,
                                                  RetentionPolicy.data_type == "clips",
                                                  RetentionPolicy.location_id.in_([location_id]))) or \
        db.scalar(select(RetentionPolicy).where(RetentionPolicy.organisation_id == org_id,
                                                RetentionPolicy.data_type == "clips", RetentionPolicy.location_id.is_(None)))
    days = pol.retain_days if pol else 365
    return utcnow() + timedelta(days=days)


@router.post("/clips", status_code=201)
def export_clip(body: ClipIn, scope: Scope = Depends(require("video.export")), db: Session = Depends(get_db)):
    """Export an MP4 clip (stream copy, no re-encoding) with a SHA-256 evidence manifest."""
    s = _settings_or_503()
    cam = _camera(db, scope, body.camera_id)
    start, end = _aware(body.start), _aware(body.end)
    seconds = (end - start).total_seconds()
    if not (1 <= seconds <= s.max_clip_seconds):
        raise HTTPException(422, f"clip length must be between 1 and {s.max_clip_seconds} seconds")
    tx = exc = None
    if body.transaction_id:
        tx = db.get(Transaction, body.transaction_id)
        scope.check_object(tx)
    if body.exception_id:
        exc = db.get(ExceptionEvent, body.exception_id)
        scope.check_object(exc)
    cov = coverage(db, cam.id, start, end)
    try:
        spans = media_svc.relay_spans(cam.id, start, end)
    except media_svc.RelayError:
        raise HTTPException(502, "video relay unreachable") from None
    clip = SavedClip(organisation_id=scope.org_id, camera_id=cam.id, start_at=start, end_at=end, status="pending",
                     title=body.title, transaction_id=tx.id if tx else None, exception_event_id=exc.id if exc else None,
                     retain_until=_clip_retention(db, scope.org_id, cam.location_id), created_by=scope.user.id)
    db.add(clip)
    db.flush()
    if not spans:
        clip.status, clip.reason = "missing_source", "No recorded footage exists for this time."
        db.commit()
        raise HTTPException(409, clip.reason)
    out_dir = s.data_dir / "clips" / str(scope.org_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"clip-{clip.id}-{uuid.uuid4().hex[:8]}"
    mp4 = out_dir / f"{stem}.mp4"
    parts: list[Path] = []
    try:
        # The relay stops a download at the first recording gap, so fetch each recorded span separately.
        for i, (a, b) in enumerate(spans):
            part = out_dir / f"{stem}.part{i}.mp4"
            parts.append(part)
            _download(s, cam.id, a, (b - a).total_seconds(), part)
        if len(parts) == 1:
            parts[0].replace(mp4)
        else:
            _concat(parts, mp4, out_dir / f"{stem}.concat.txt")
        info = _probe(mp4)
    except (httpx.HTTPError, ValueError, OSError, subprocess.SubprocessError) as e:
        mp4.unlink(missing_ok=True)
        clip.status, clip.reason = "failed", f"Export failed: {e}"
        db.commit()
        raise HTTPException(502, clip.reason) from None
    finally:
        for part in parts:
            part.unlink(missing_ok=True)
    # Where the clip plays back to back across gaps, record exactly which wall-clock time each part shows.
    offset, layout = 0.0, []
    for a, b in spans:
        layout.append({"start_utc": iso(a), "end_utc": iso(b), "offset_in_clip_seconds": round(offset, 3)})
        offset += (b - a).total_seconds()
    clip.file_path, clip.size_bytes, clip.sha256 = str(mp4), mp4.stat().st_size, _sha256(mp4)
    clip.duration_seconds = round(float(info["format"].get("duration") or 0), 3)
    manifest = build_manifest(db, scope=scope, clip=clip, cam=cam, cov=cov, info=info, tx=tx, exc=exc, layout=layout)
    man = out_dir / f"{stem}.manifest.json"
    man.write_text(json.dumps(manifest, indent=2, sort_keys=True))
    clip.manifest_path, clip.manifest_sha256 = str(man), _sha256(man)
    clip.status = "ready"
    covered = sum((b - a).total_seconds() for a, b in spans)
    if covered < (end - start).total_seconds() - 1:
        clip.reason = (f"Footage covers {covered:.0f}s of the requested {(end - start).total_seconds():.0f}s"
                       + (f"; {len(spans) - 1} gap(s) omitted, see manifest" if len(spans) > 1 else "") + ".")
    audit(db, action="video.exported", org_id=scope.org_id, user_id=scope.user.id, entity_type="saved_clip",
          entity_id=clip.id, ip=scope.ip, details={"camera_id": cam.id, "start": iso(start), "end": iso(end),
                                                   "sha256": clip.sha256})
    db.commit()
    return clip_out(clip, cam)


def build_manifest(db: Session, *, scope: Scope, clip: SavedClip, cam: Camera, cov, info: dict,
                   tx: Transaction | None, exc: ExceptionEvent | None, layout: list[dict] | None = None) -> dict:
    loc = db.get(Location, cam.location_id)
    user = db.get(User, scope.user.id)
    tz = loc.timezone
    m = {
        "manifest_version": 1,
        "generator": f"StoreVision {APP_VERSION}",
        "exported_at": iso(utcnow()),
        "exported_by": {"user_id": user.id, "name": user.full_name},
        "clip": {"id": clip.id, "file": Path(clip.file_path).name, "sha256": clip.sha256, "size_bytes": clip.size_bytes,
                 "duration_seconds": clip.duration_seconds, "container": "mp4", "processing": "stream copy (no re-encode)",
                 "streams": info.get("streams", [])},
        "source": {"camera_id": cam.id, "camera_name": cam.name, "area": cam.area, "location": loc.name,
                   "location_code": loc.code, "audio": "not recorded" if not cam.audio_enabled else "recorded",
                   "time_basis": "video relay receive time (UTC), see register clock offsets for POS alignment"},
        "requested_window": {"start_utc": iso(clip.start_at), "end_utc": iso(clip.end_at),
                             "start_local": format_au(clip.start_at, tz), "end_local": format_au(clip.end_at, tz),
                             "timezone": tz},
        "coverage": {"status": cov.status, "covered_seconds": cov.covered_seconds, "gaps": cov.gaps,
                     "source_segments": [{"file": Path(s_.file_path).name, "start": iso(s_.start_at), "end": iso(s_.end_at)}
                                         for s_ in cov.segments]},
        "clip_layout": {"description": ("Recorded parts in playback order. Gaps without footage are not padded: "
                                        "each part's wall-clock time is given here."),
                        "parts": layout or []},
        "notice": ("This clip is an exported copy of recorded CCTV footage. Its presence in an exception or "
                   "investigation is not a finding of wrongdoing."),
    }
    if tx:
        reg = db.get(Register, tx.register_id) if tx.register_id else None
        evs = db.scalars(select(TransactionEvent).where(TransactionEvent.transaction_id == tx.id)
                         .order_by(TransactionEvent.source_event_time))
        m["pos_context"] = {
            "transaction_id": tx.external_id, "order_id": tx.order_id, "register": reg.name if reg else None,
            "status": tx.status, "payment_method": tx.payment_method, "gross_cents": tx.gross_cents,
            "events": [{"type": e.event_type, "source_time_utc": iso(e.source_event_time),
                        "source_time_raw": e.source_event_time_raw} for e in evs],
            "clock_alignment": {"register_offset_seconds": reg.clock_offset_seconds if reg else None},
        }
    if exc:
        m["exception"] = {"id": exc.public_id, "rule": exc.rule_code, "status": exc.status,
                          "explanation": exc.explanation}
    return m


@router.get("/clips")
def list_clips(camera_id: int | None = None, transaction_id: int | None = None, exception_id: int | None = None,
               location_id: int | None = None, ready_only: bool = False,
               scope: Scope = Depends(require("video.view")), db: Session = Depends(get_db)):
    q = select(SavedClip, Camera).join(Camera, Camera.id == SavedClip.camera_id).where(
        SavedClip.organisation_id == scope.org_id)
    if scope.location_ids is not None:
        q = q.where(Camera.location_id.in_(scope.location_ids))
    if camera_id:
        q = q.where(SavedClip.camera_id == camera_id)
    if transaction_id:
        q = q.where(SavedClip.transaction_id == transaction_id)
    if exception_id:
        q = q.where(SavedClip.exception_event_id == exception_id)
    if location_id:
        q = q.where(Camera.location_id == location_id)
    if ready_only:
        q = q.where(SavedClip.status == "ready")
    return [clip_out(c, cam) for c, cam in db.execute(q.order_by(SavedClip.created_at.desc()).limit(200))]


def _clip(db: Session, scope: Scope, clip_id: int) -> tuple[SavedClip, Camera]:
    c = db.get(SavedClip, clip_id)
    scope.check_object(c, location_attr="")
    cam = db.get(Camera, c.camera_id)
    scope.check_object(cam)
    return c, cam


@router.get("/clips/{clip_id}/download")
def download_clip(clip_id: int, scope: Scope = Depends(require("video.export")), db: Session = Depends(get_db)):
    c, cam = _clip(db, scope, clip_id)
    if c.status != "ready" or not c.file_path or not Path(c.file_path).exists():
        raise HTTPException(410, "clip file is not available (expired or failed)")
    audit(db, action="video.clip_downloaded", org_id=scope.org_id, user_id=scope.user.id, entity_type="saved_clip",
          entity_id=c.id, ip=scope.ip, details={"sha256": c.sha256})
    db.commit()
    return FileResponse(c.file_path, media_type="video/mp4", filename=f"storevision-clip-{c.id}.mp4",
                        headers={"Cache-Control": "no-store", "X-Content-SHA256": c.sha256 or ""})


@router.get("/clips/{clip_id}/manifest")
def clip_manifest(clip_id: int, scope: Scope = Depends(require("video.view")), db: Session = Depends(get_db)):
    c, _cam = _clip(db, scope, clip_id)
    if not c.manifest_path or not Path(c.manifest_path).exists():
        raise HTTPException(404, "no manifest")
    return Response(Path(c.manifest_path).read_bytes(), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="storevision-clip-{c.id}.manifest.json"',
                             "X-Content-SHA256": c.manifest_sha256 or ""})


# ------------------------------------------------------------------------------------------------ relay admin
@router.post("/relay/sync")
def relay_sync(scope: Scope = Depends(require("cameras.manage")), db: Session = Depends(get_db)):
    """Push camera configuration to the relay, index recordings and refresh camera health now."""
    _settings_or_503()
    out = media_svc.run_maintenance(db)
    audit(db, action="video.relay_synced", org_id=scope.org_id, user_id=scope.user.id, ip=scope.ip,
          details={"reconcile": out.get("reconcile")})
    db.commit()
    return out
