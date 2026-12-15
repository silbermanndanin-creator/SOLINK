"""Video relay integration (MediaMTX): camera paths, recording index, health monitoring.

StoreVision never gives browsers RTSP URLs or camera credentials. Cameras are pulled by the relay on the internal
network; browsers receive HLS / fMP4 through the StoreVision API with short-lived, camera-scoped tokens.
"""
from __future__ import annotations

import logging
import re
import shlex
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import decrypt_secret
from app.core.timeutil import utcnow
from app.models import Camera, CameraHealthEvent, CameraStream, VideoSegment

log = logging.getLogger(__name__)

PATH_PREFIX = "cam-"
_FILE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})_(\d{2})-(\d{2})-(\d{2})-(\d{6})(?:_(Z|[+-]\d{4}))?\.mp4$")


class RelayError(RuntimeError):
    pass


def path_name(camera_id: int) -> str:
    return f"{PATH_PREFIX}{camera_id}"


def camera_id_from_path(name: str) -> int | None:
    if name.startswith(PATH_PREFIX) and name[len(PATH_PREFIX):].isdigit():
        return int(name[len(PATH_PREFIX):])
    return None


# ---------------------------------------------------------------------------------------------- relay client
class RelayClient:
    def __init__(self, timeout: float = 10.0):
        s = get_settings()
        if not s.media_enabled:
            raise RelayError("video relay is not configured (SV_MEDIA_RELAY_API_URL)")
        self.s = s
        self.auth = (s.media_relay_user, s.media_relay_password)
        self.timeout = timeout

    def _req(self, method: str, url: str, **kw) -> httpx.Response:
        try:
            r = httpx.request(method, url, auth=self.auth, timeout=self.timeout, **kw)
        except httpx.HTTPError as exc:
            raise RelayError(f"relay unreachable: {exc.__class__.__name__}") from exc
        return r

    def _api(self, method: str, path: str, **kw) -> httpx.Response:
        r = self._req(method, self.s.media_relay_api_url.rstrip("/") + path, **kw)
        if r.status_code >= 400:
            raise RelayError(f"relay API {method} {path.split('/')[3] if path.count('/') > 2 else path} -> {r.status_code}")
        return r

    def config_paths(self) -> dict[str, dict]:
        items, page = {}, 0
        while True:
            body = self._api("GET", f"/v3/config/paths/list?itemsPerPage=500&page={page}").json()
            for it in body.get("items", []):
                items[it["name"]] = it
            page += 1
            if page >= body.get("pageCount", 1):
                return items

    def runtime_paths(self) -> dict[str, dict]:
        items, page = {}, 0
        while True:
            body = self._api("GET", f"/v3/paths/list?itemsPerPage=500&page={page}").json()
            for it in body.get("items", []):
                items[it["name"]] = it
            page += 1
            if page >= body.get("pageCount", 1):
                return items

    def add_path(self, name: str, conf: dict) -> None:
        self._api("POST", f"/v3/config/paths/add/{name}", json=conf)

    def replace_path(self, name: str, conf: dict) -> None:
        self._api("POST", f"/v3/config/paths/replace/{name}", json=conf)

    def delete_path(self, name: str) -> None:
        self._api("DELETE", f"/v3/config/paths/delete/{name}")

    def playback_list(self, name: str, start: datetime | None = None, end: datetime | None = None) -> list[dict]:
        params = {"path": name}
        if start:
            params["start"] = start.astimezone(UTC).isoformat()
        if end:
            params["end"] = end.astimezone(UTC).isoformat()
        r = self._req("GET", self.s.media_relay_playback_url.rstrip("/") + "/list", params=params)
        if r.status_code == 404:
            return []
        if r.status_code >= 400:
            raise RelayError(f"playback list -> {r.status_code}")
        return r.json()

    def playback_params(self, name: str, start: datetime, duration: float, fmt: str = "fmp4") -> dict:
        return {"path": name, "start": start.astimezone(UTC).isoformat(), "duration": f"{duration:.3f}", "format": fmt}


# ------------------------------------------------------------------------------------------ path definitions
def source_url(db: Session, cam: Camera) -> str | None:
    """Camera stream URL with credentials injected. Server-side only: never log or return this."""
    streams = {s.kind: s for s in db.scalars(select(CameraStream).where(CameraStream.camera_id == cam.id))}
    stream = streams.get("main") or streams.get("sub")
    if stream is None:
        return None
    url = decrypt_secret(stream.url_enc) or ""
    user, pwd = decrypt_secret(cam.username_enc), decrypt_secret(cam.password_enc)
    p = urlsplit(url)
    if p.scheme not in ("rtsp", "rtsps"):
        raise ValueError("only rtsp:// and rtsps:// camera streams are supported")
    netloc = p.hostname or ""
    if p.port:
        netloc = f"{netloc}:{p.port}"
    if user:
        netloc = f"{quote(user, safe='')}:{quote(pwd or '', safe='')}@{netloc}"
    out = urlunsplit((p.scheme, netloc, p.path, p.query, ""))
    if "$" in out or any(ch.isspace() for ch in out):
        raise ValueError("camera URL contains characters that cannot be passed to the relay safely")
    return out


_REPUBLISH = "rtsp://127.0.0.1:$RTSP_PORT/$MTX_PATH"


def desired_conf(db: Session, cam: Camera) -> dict | None:
    """MediaMTX path configuration for a camera, or None if it should not exist on the relay."""
    if not cam.enabled:
        return None
    s = get_settings()
    # recordDeleteAfter stays 0 (from the relay config): deletion is done by StoreVision retention, which respects holds.
    conf: dict = {"record": bool(cam.recording_enabled), "recordSegmentDuration": f"{s.record_segment_seconds}s"}
    if cam.source_type == "simulated":
        # Synthetic test pattern generated inside the relay container. Used only by demo/test cameras.
        conf.update(source="publisher", runOnInitRestart=True, runOnInit=(
            "ffmpeg -nostdin -loglevel error -re -f lavfi -i testsrc2=size=640x360:rate=10 -c:v libx264 "
            "-preset ultrafast -tune zerolatency -pix_fmt yuv420p -g 20 -f rtsp -rtsp_transport tcp " + _REPUBLISH))
        return conf
    url = source_url(db, cam)
    if url is None:
        return None
    if cam.audio_enabled:
        conf.update(source=url, rtspTransport="tcp")
    else:
        # Default: re-publish the video track only, so audio is never relayed, viewed or recorded.
        conf.update(source="publisher", runOnInitRestart=True, runOnInit=(
            f"ffmpeg -nostdin -loglevel error -rtsp_transport tcp -timeout 10000000 -i {shlex.quote(url)} "
            f"-map 0:v:0 -c copy -f rtsp -rtsp_transport tcp " + _REPUBLISH))
    return conf


_DUR = re.compile(r"^(?:\d+(?:\.\d+)?(?:h|m|s|ms|us|µs|ns))+$")
_DUR_PART = re.compile(r"(\d+(?:\.\d+)?)(h|ms|us|µs|ns|m|s)")
_DUR_UNIT = {"h": 3600.0, "m": 60.0, "s": 1.0, "ms": 1e-3, "us": 1e-6, "µs": 1e-6, "ns": 1e-9}


def _norm(v):
    """Normalise relay config values: Go prints durations canonically ("60s" -> "1m0s"), "0s" as ""."""
    if v in ("0s", "0", None):
        return ""
    if isinstance(v, str) and _DUR.match(v):
        return round(sum(float(n) * _DUR_UNIT[u] for n, u in _DUR_PART.findall(v)), 6)
    return v


def _differs(want: dict, have: dict) -> bool:
    return any(_norm(have.get(k)) != _norm(v) for k, v in want.items())


def reconcile_paths(db: Session, client: RelayClient | None = None) -> dict:
    """Make the relay's camera paths match the database. Idempotent; also restores paths after a relay restart."""
    client = client or RelayClient()
    existing = {k: v for k, v in client.config_paths().items() if camera_id_from_path(k) is not None}
    added, replaced, removed, errors = [], [], [], []
    wanted: set[str] = set()
    for cam in db.scalars(select(Camera).where(Camera.source_type.in_(("rtsp", "nvr", "onvif", "simulated")))):
        name = path_name(cam.id)
        try:
            conf = desired_conf(db, cam)
        except ValueError as exc:
            errors.append({"camera_id": cam.id, "error": str(exc)})
            continue
        if conf is None:
            continue
        wanted.add(name)
        try:
            if name not in existing:
                client.add_path(name, conf)
                added.append(cam.id)
            elif _differs(conf, existing[name]):
                client.replace_path(name, conf)
                replaced.append(cam.id)
        except RelayError as exc:
            errors.append({"camera_id": cam.id, "error": str(exc)})
    for name in existing:
        if name not in wanted:
            client.delete_path(name)
            removed.append(camera_id_from_path(name))
    return {"added": added, "replaced": replaced, "removed": removed, "errors": errors}


# ---------------------------------------------------------------------------------------------- recordings
def parse_segment_start(filename: str) -> datetime | None:
    m = _FILE_RE.match(filename)
    if not m:
        return None
    y, mo, d, h, mi, se, us, tz = m.groups()
    dt = datetime(int(y), int(mo), int(d), int(h), int(mi), int(se), int(us))
    if tz in (None, "Z"):
        return dt.replace(tzinfo=UTC)
    sign = 1 if tz[0] == "+" else -1
    off = timedelta(hours=int(tz[1:3]), minutes=int(tz[3:5])) * sign
    return (dt - off).replace(tzinfo=UTC)


def probe_duration(path: Path) -> float | None:
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                             capture_output=True, text=True, timeout=30, check=False).stdout.strip()
        return float(out) if out and out != "N/A" else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def index_segments(db: Session, recordings_dir: Path | None = None, *, open_grace_seconds: int = 15) -> dict:
    """Index recorded segment files into video_segments. Safe to run repeatedly and after restarts.

    The newest file of a camera may still be growing: it is stored with complete=False and end=mtime, and is
    finalised (duration probed) on a later run once a newer file exists or it stops growing.
    """
    root = recordings_dir or get_settings().recordings_dir
    stats = {"new": 0, "finalised": 0, "updated": 0, "skipped": 0}
    if not root.exists():
        return stats
    now = datetime.now(UTC)
    for cam_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        cam_id = camera_id_from_path(cam_dir.name)
        cam = db.get(Camera, cam_id) if cam_id else None
        if cam is None:
            stats["skipped"] += 1
            continue
        files = sorted((f for f in cam_dir.glob("*.mp4") if parse_segment_start(f.name)), key=lambda f: f.name)
        known = {v.file_path: v for v in db.scalars(select(VideoSegment).where(VideoSegment.camera_id == cam.id,
                                                                               VideoSegment.complete.is_(False)))}
        known_complete = set(db.scalars(select(VideoSegment.file_path).where(VideoSegment.camera_id == cam.id,
                                                                             VideoSegment.complete.is_(True))))
        for i, f in enumerate(files):
            fp = str(f)
            if fp in known_complete:
                continue
            try:
                st = f.stat()
            except FileNotFoundError:
                continue
            start = parse_segment_start(f.name)
            mtime = datetime.fromtimestamp(st.st_mtime, UTC)
            is_last = i == len(files) - 1
            still_open = is_last and (now - mtime).total_seconds() < open_grace_seconds
            if still_open:
                end, complete = max(mtime, start + timedelta(seconds=0.5)), False
            else:
                dur = probe_duration(f)
                end = start + timedelta(seconds=dur) if dur and dur > 0 else max(mtime, start + timedelta(seconds=0.5))
                complete = True
            row = known.get(fp)
            if row is None:
                db.add(VideoSegment(organisation_id=cam.organisation_id, camera_id=cam.id, start_at=start, end_at=end,
                                    file_path=fp, size_bytes=st.st_size, complete=complete, is_demo=cam.is_demo))
                stats["new"] += 1
            else:
                row.end_at, row.size_bytes, row.complete = end, st.st_size, complete
                stats["finalised" if complete else "updated"] += 1
        db.flush()
    db.commit()
    return stats


def merged_spans(db: Session, camera_id: int, start: datetime, end: datetime, tolerance: float = 2.0) -> list[dict]:
    """Recorded time ranges for a camera between start and end, merging segments with gaps <= tolerance seconds."""
    segs = db.scalars(select(VideoSegment).where(VideoSegment.camera_id == camera_id, VideoSegment.end_at > start,
                                                 VideoSegment.start_at < end).order_by(VideoSegment.start_at))
    spans: list[list[datetime]] = []
    for s in segs:
        a, b = max(s.start_at, start), min(s.end_at, end)
        if spans and (a - spans[-1][1]).total_seconds() <= tolerance:
            spans[-1][1] = max(spans[-1][1], b)
        else:
            spans.append([a, b])
    return [{"start": a.isoformat(), "end": b.isoformat(), "seconds": round((b - a).total_seconds(), 1)} for a, b in spans]


def relay_spans(camera_id: int, start: datetime, end: datetime, client: RelayClient | None = None,
                min_seconds: float = 0.5) -> list[tuple[datetime, datetime]]:
    """Contiguous recorded ranges as the relay's playback server sees them right now, clipped to [start, end].

    The relay's ``/get`` stops at the first gap, so playback and export must be requested span by span.
    """
    client = client or RelayClient()
    out: list[tuple[datetime, datetime]] = []
    for item in client.playback_list(path_name(camera_id), start, end):
        a = datetime.fromisoformat(item["start"].replace("Z", "+00:00"))
        b = a + timedelta(seconds=float(item["duration"]))
        a, b = max(a, start), min(b, end)
        if (b - a).total_seconds() >= min_seconds:
            out.append((a, b))
    return sorted(out)


# ---------------------------------------------------------------------------------------------- health
@dataclass
class HealthResult:
    camera_id: int
    status: str
    reason: str


def _latest_write(db: Session, cam: Camera) -> datetime | None:
    return db.scalar(select(VideoSegment.end_at).where(VideoSegment.camera_id == cam.id)
                     .order_by(VideoSegment.end_at.desc()).limit(1))


def check_health(db: Session, client: RelayClient | None = None) -> list[HealthResult]:
    """Derive each relayed camera's status from the relay and the recording index; record transitions.

    online   - relay is receiving the stream (and recording is current, if enabled)
    degraded - stream received but no new recording written recently
    offline  - relay cannot get the stream from the camera
    unknown  - relay itself unreachable (status of cameras cannot be determined)
    """
    from app.services.notifications import notify_location

    s = get_settings()
    cams = list(db.scalars(select(Camera).where(Camera.enabled.is_(True),
                                                Camera.source_type.in_(("rtsp", "nvr", "onvif", "simulated")))))
    results: list[HealthResult] = []
    try:
        runtime = (client or RelayClient()).runtime_paths()
        relay_ok = True
    except RelayError as exc:
        runtime, relay_ok = {}, False
        log.warning("video relay unreachable: %s", exc)
    now = utcnow()
    for cam in cams:
        p = runtime.get(path_name(cam.id))
        if not relay_ok:
            status, reason = "unknown", "Video relay unreachable"
        elif p is None:
            status, reason = "offline", "Camera is not configured on the video relay"
        elif not (p.get("online") or p.get("ready")):
            status, reason = "offline", "No video received from the camera"
        else:
            last = _latest_write(db, cam)
            stale = cam.recording_enabled and (last is None or (now - last).total_seconds() > s.camera_offline_after_seconds)
            # allow a fresh stream time to write its first segment
            online_since = p.get("onlineTime") or p.get("readyTime")
            young = False
            if online_since:
                try:
                    young = (now - datetime.fromisoformat(online_since.replace("Z", "+00:00"))).total_seconds() \
                        < s.camera_offline_after_seconds
                except ValueError:
                    young = False
            if stale and not young:
                status, reason = "degraded", "Video received but recording is not being written"
            else:
                status, reason = "online", "Receiving video" + (" and recording" if cam.recording_enabled else "")
            cam.last_seen_at = now
        if status != cam.status:
            prev = cam.status
            cam.status = status
            db.add(CameraHealthEvent(organisation_id=cam.organisation_id, camera_id=cam.id, event_type=status,
                                     occurred_at=now, details={"reason": reason, "previous": prev}, is_demo=cam.is_demo))
            if status in ("offline", "degraded") or (status == "online" and prev in ("offline", "degraded")):
                bucket = int(now.timestamp() // 1800)
                notify_location(db, org_id=cam.organisation_id, location_id=cam.location_id, kind="camera",
                                title=f"Camera {status}: {cam.name}" if status != "online" else f"Camera back online: {cam.name}",
                                body=reason, link="/live", permission="cameras.view",
                                dedupe_key=f"cam:{cam.id}:{status}:{bucket}",
                                severity="high" if status == "offline" else "medium" if status == "degraded" else "low")
        results.append(HealthResult(cam.id, status, reason))
    db.commit()
    return results


def run_maintenance(db: Session) -> dict:
    """Periodic job: reconcile relay paths, index recordings, update health."""
    if not get_settings().media_enabled:
        return {"enabled": False}
    out: dict = {"enabled": True}
    try:
        out["reconcile"] = reconcile_paths(db)
    except RelayError as exc:
        out["reconcile"] = {"error": str(exc)}
    out["index"] = index_segments(db)
    out["health"] = {r.camera_id: r.status for r in check_health(db)}
    return out
