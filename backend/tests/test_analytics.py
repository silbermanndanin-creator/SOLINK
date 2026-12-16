"""Phase 4: on-premises video analytics (opt-in, motion search, anonymous counts, after-hours alerts, face blurring).

Tests that need the detection models skip unless `scripts/fetch-models.sh yolox_tiny yunet test_image` has been run.
"""
import subprocess
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.models import AnalyticsSample, AuditLog, Camera, MotionIndex, Notification, VideoEvent, VideoSegment
from app.services import vision
from tests.conftest import login

SYD = ZoneInfo("Australia/Sydney")
needs_ffmpeg = pytest.mark.skipif(subprocess.run(["which", "ffmpeg"], capture_output=True).returncode != 0,
                                  reason="needs ffmpeg")


def _models_ready() -> bool:
    try:
        st = vision.runtime_status()
    except Exception:
        return False
    return st["detector_ready"] and st["face_detector_ready"] and (get_settings().models_dir / "test_person.jpg").is_file()


needs_models = pytest.mark.skipif(not _models_ready(), reason="analytics models not installed "
                                  "(scripts/fetch-models.sh yolox_tiny yunet test_image)")


def _video(path: Path, kind: str, seconds: int = 10) -> Path:
    if kind == "box":  # a white square moving across the left half only
        cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=0x404040:size=320x180:duration={seconds}:rate=10",
               "-f", "lavfi", "-i", f"color=c=white:size=30x30:duration={seconds}:rate=10",
               "-filter_complex", "[0:v][1:v]overlay=x='10+t*12':y=60", "-c:v", "libx264", "-pix_fmt", "yuv420p",
               "-t", str(seconds), str(path)]
    elif kind == "walk":  # a photo of a person sliding left to right across a grey background
        img = get_settings().models_dir / "test_person.jpg"
        cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=0x606060:size=640x360:duration={seconds}:rate=10",
               "-i", str(img), "-filter_complex", "[1:v]scale=260:-2[p];[0:v][p]overlay=x='-260+t*90':y=190",
               "-c:v", "libx264", "-pix_fmt", "yuv420p", "-t", str(seconds), str(path)]
    else:  # still image with a face, plus audio
        img = get_settings().models_dir / "test_person.jpg"
        cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-loop", "1", "-i", str(img), "-f", "lavfi", "-i", f"sine=duration={seconds}",
               "-t", str(seconds), "-r", "15", "-vf", "scale=548:342,pad=550:344", "-c:v", "libx264", "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-shortest", str(path)]
    subprocess.run(cmd, check=True)
    return path


def _segment(db, world, cam: Camera, path: Path, start: datetime, seconds: int = 10) -> VideoSegment:
    seg = VideoSegment(organisation_id=world.org.id, camera_id=cam.id, start_at=start,
                       end_at=start + timedelta(seconds=seconds), file_path=str(path), complete=True)
    db.add(seg)
    db.commit()
    return seg


def _enable_direct(db, cam: Camera, **cfg) -> None:
    """Enable analytics without the API (for tests that run without models)."""
    cam.analytics_enabled = True
    cam.analytics_ack_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
    cam.analytics_config = cfg
    db.commit()


# ------------------------------------------------------------------ pure logic

def test_geometry_and_line_counter():
    sq = [[0.2, 0.2], [0.6, 0.2], [0.6, 0.6], [0.2, 0.6]]
    assert vision.point_in_polygon(0.4, 0.4, sq) and not vision.point_in_polygon(0.7, 0.4, sq)
    a, b = (0.5, 0.0), (0.5, 1.0)  # arrow pointing down the screen
    assert vision.line_side(a, b, (0.8, 0.5)) == "left" and vision.line_side(a, b, (0.2, 0.5)) == "right"
    assert vision.segments_intersect((0.4, 0.5), (0.6, 0.5), a, b)
    assert not vision.segments_intersect((0.1, 0.5), (0.3, 0.5), a, b)

    def person(x):
        return vision.Det("person", "person", 0.9, (x - 0.05, 0.4, x + 0.05, 0.8))
    lc = vision.LineCounter({7: {"a": a, "b": b, "in_side": "left"}})
    crossings = []
    for i, x in enumerate([0.30, 0.38, 0.46, 0.54, 0.62]):  # walks right: into the 'left' side of the arrow
        crossings += lc.update(i * 0.5, [person(x)])
    assert crossings == [(7, "entry")]
    for i, x in enumerate([0.62, 0.54, 0.46]):  # walks back
        crossings += lc.update(3 + i * 0.5, [person(x)])
    assert crossings[-1] == (7, "exit")
    # a different person appearing far away later is not joined to an expired track
    assert lc.update(20, [person(0.9)]) == []


def test_outside_hours_including_midnight_spans(world, db):
    loc = world.loc  # 10:00-21:00 every day
    assert vision.outside_hours(loc, datetime(2026, 12, 2, 3, 0, tzinfo=SYD))
    assert not vision.outside_hours(loc, datetime(2026, 12, 2, 12, 0, tzinfo=SYD))
    loc.trading_hours = {"tue": [["18:00", "02:00"]]}
    assert not vision.outside_hours(loc, datetime(2026, 12, 2, 1, 0, tzinfo=SYD))   # Wednesday 01:00, Tuesday's late span
    assert vision.outside_hours(loc, datetime(2026, 12, 2, 3, 0, tzinfo=SYD))
    loc.trading_hours = {}
    assert not vision.outside_hours(loc, datetime(2026, 12, 2, 3, 0, tzinfo=SYD))  # unknown hours: never alert
    db.rollback()


# ------------------------------------------------------------------ opt-in, scope, permissions

def test_analytics_opt_in_scope_and_permissions(world, client, db):
    r = client.get("/api/analytics/status", headers=world.h)
    assert r.status_code == 200
    cams = {c["id"]: c for c in r.json()["cameras"]}
    assert cams[world.cam.id]["analytics_enabled"] is False  # off by default
    assert len(r.json()["privacy_conditions"]) >= 3
    # enabling needs the acknowledgement
    r = client.patch(f"/api/analytics/cameras/{world.cam.id}", headers=world.h, json={"enabled": True})
    assert r.status_code == 422
    # the store manager of Store Two cannot see Store One's cameras or zones, and cannot manage analytics
    mh = login(client, world.mgr_email)
    st = client.get("/api/analytics/status", headers=mh).json()
    assert all(c["location_id"] != world.loc.id for c in st["cameras"])
    assert client.get(f"/api/analytics/cameras/{world.cam.id}/zones", headers=mh).status_code == 404
    assert client.post(f"/api/analytics/cameras/{world.cam.id}/zones", headers=mh,
                       json={"name": "Q", "zone_type": "queue", "polygon": [[0, 0], [1, 0], [1, 1]]}).status_code == 403
    # zone validation
    bad = [{"name": "L", "zone_type": "counting_line", "polygon": [[0, 0], [1, 0], [1, 1]]},
           {"name": "A", "zone_type": "queue", "polygon": [[0, 0], [1, 1]]},
           {"name": "A", "zone_type": "face_area", "polygon": [[0, 0], [1, 0], [1, 1]]},
           {"name": "A", "zone_type": "queue", "polygon": [[0, 0], [1.5, 0], [1, 1]]}]
    for z in bad:
        assert client.post(f"/api/analytics/cameras/{world.cam.id}/zones", headers=world.h, json=z).status_code == 422, z
    r = client.post(f"/api/analytics/cameras/{world.cam.id}/zones", headers=world.h,
                    json={"name": "Door", "zone_type": "counting_line", "polygon": [[0.5, 0.1], [0.5, 0.9]], "in_side": "left"})
    assert r.status_code == 201 and r.json()["config"]["in_side"] == "left"
    zid = r.json()["id"]
    assert client.put(f"/api/analytics/zones/{zid}", headers=world.h,
                      json={"name": "Front door", "zone_type": "counting_line", "polygon": [[0.4, 0.1], [0.4, 0.9]]}).status_code == 200
    assert client.delete(f"/api/analytics/zones/{zid}", headers=world.h).status_code == 204
    actions = set(db.scalars(select(AuditLog.action).where(AuditLog.organisation_id == world.org.id)))
    assert {"analytics.zone_created", "analytics.zone_updated", "analytics.zone_deleted"} <= actions


@needs_ffmpeg
def test_motion_search_finds_movement_only_in_the_region(world, client, db, tmp_path):
    cam = world.cam
    _enable_direct(db, cam, detect_people=False, detect_vehicles=False)  # motion only: no model needed
    start = datetime(2026, 12, 1, 2, 0, tzinfo=timezone.utc)
    seg = _segment(db, world, cam, _video(tmp_path / "box.mp4", "box"), start)
    before = _segment(db, world, world.cam2, _video(tmp_path / "box2.mp4", "box"), start)  # camera not enabled
    r = vision.run_analysis(db)
    assert r["analysed"] == 1 and r["errors"] == 0
    db.refresh(seg)
    db.refresh(before)
    assert seg.analysis_version == vision.ANALYSIS_VERSION and before.analysed_at is None
    row = db.scalar(select(MotionIndex).where(MotionIndex.segment_id == seg.id))
    assert row.active_fraction > 0.8 and len(row.sample_offsets_ms) == 20
    body = {"camera_id": cam.id, "start": start.isoformat(), "end": (start + timedelta(minutes=1)).isoformat()}
    left = client.post("/api/analytics/motion-search", headers=world.h,
                       json={**body, "region": {"x": 0, "y": 0, "w": 0.5, "h": 1}}).json()
    right = client.post("/api/analytics/motion-search", headers=world.h,
                        json={**body, "region": {"x": 0.75, "y": 0, "w": 0.25, "h": 1}}).json()
    assert len(left["results"]) == 1 and left["results"][0]["samples"] >= 15
    assert right["results"] == []
    assert left["analysed_seconds"] == 10
    # out of scope / bad windows
    mh = login(client, world.mgr_email)
    assert client.post("/api/analytics/motion-search", headers=mh, json=body).status_code in (403, 404)
    assert client.post("/api/analytics/motion-search", headers=world.h,
                       json={**body, "end": (start + timedelta(hours=30)).isoformat()}).status_code == 422
    # footage recorded before the camera was enabled is never analysed
    cam.analytics_ack_at = start + timedelta(hours=1)
    seg2 = _segment(db, world, cam, _video(tmp_path / "box3.mp4", "box"), start - timedelta(minutes=5))
    vision.run_analysis(db)
    db.refresh(seg2)
    assert seg2.analysed_at is None


@needs_ffmpeg
def test_missing_file_is_recorded_not_retried(world, db, tmp_path):
    _enable_direct(db, world.cam, detect_people=False)
    seg = _segment(db, world, world.cam, tmp_path / "gone.mp4", datetime(2026, 12, 1, 4, 0, tzinfo=timezone.utc))
    r = vision.run_analysis(db)
    assert r["errors"] == 1
    db.refresh(seg)
    assert seg.analysis_error and seg.analysis_version == 0
    assert vision.run_analysis(db)["analysed"] == 0


# ------------------------------------------------------------------ detection (needs models)

@needs_models
def test_people_counting_queue_and_wait_estimate(world, client, db, tmp_path):
    cam = world.cam
    r = client.patch(f"/api/analytics/cameras/{cam.id}", headers=world.h, json={"enabled": True, "acknowledge_privacy": True})
    assert r.status_code == 200 and r.json()["analytics_enabled"] and r.json()["acknowledged_by_name"] == "Owner"
    line = client.post(f"/api/analytics/cameras/{cam.id}/zones", headers=world.h,
                       json={"name": "Door", "zone_type": "counting_line", "polygon": [[0.5, 0.2], [0.5, 1.0]], "in_side": "left"}).json()
    queue = client.post(f"/api/analytics/cameras/{cam.id}/zones", headers=world.h,
                        json={"name": "Queue", "zone_type": "queue",
                              "polygon": [[0.6, 0.4], [1, 0.4], [1, 1], [0.6, 1]]}).json()
    db.refresh(cam)
    cam.analytics_ack_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
    db.commit()
    start = datetime(2026, 12, 2, 12, 0, tzinfo=SYD).astimezone(timezone.utc)  # trading hours
    _segment(db, world, cam, _video(tmp_path / "walk.mp4", "walk"), start)
    r = vision.run_analysis(db)
    assert r["analysed"] == 1 and r["alerts"] == 0, r
    s = client.get(f"/api/analytics/summary?location_id={world.loc.id}&date=2026-12-02", headers=world.h).json()
    by_zone = {x["zone_id"]: x for x in s["series"] if x["camera_id"] == cam.id}
    assert by_zone[line["id"]]["totals"]["entries"] == 1 and by_zone[line["id"]]["totals"]["exits"] == 0
    assert by_zone[None]["totals"]["people_max"] == 1
    qb = [b for b in by_zone[queue["id"]]["buckets"] if b["covered"]]
    assert qb and qb[0]["people_max"] == 1 and "est_wait_minutes" in qb[0]
    evs = client.get(f"/api/analytics/events?camera_id={cam.id}", headers=world.h).json()["items"]
    kinds = {(e["event_type"], e["zone_name"]) for e in evs}
    assert ("person", None) in kinds and ("person", "Queue") in kinds
    assert all(e["thumbnail_url"] is None for e in evs if e["event_type"] == "person")  # no images kept for ordinary presence
    # nothing per person is stored: aggregates and episodes only
    assert db.scalar(select(AnalyticsSample).where(AnalyticsSample.camera_id == cam.id)) is not None
    e = evs[0]
    r = client.post(f"/api/analytics/events/{e['id']}/review", headers=world.h, json={"review_status": "false_positive"})
    assert r.status_code == 200 and r.json()["review_status"] == "false_positive"


@needs_models
def test_after_hours_alert_with_blurred_thumbnail(world, client, db, tmp_path):
    cam = world.cam
    client.patch(f"/api/analytics/cameras/{cam.id}", headers=world.h, json={"enabled": True, "acknowledge_privacy": True})
    db.refresh(cam)
    cam.analytics_ack_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
    db.commit()
    start = datetime(2026, 12, 3, 3, 0, tzinfo=SYD).astimezone(timezone.utc)  # closed
    _segment(db, world, cam, _video(tmp_path / "night.mp4", "walk"), start)
    r = vision.run_analysis(db)
    assert r["alerts"] == 1, r
    ev = db.scalar(select(VideoEvent).where(VideoEvent.camera_id == cam.id, VideoEvent.event_type == "after_hours_person"))
    assert ev.thumbnail_path and Path(ev.thumbnail_path).is_file()
    n = db.scalar(select(Notification).where(Notification.organisation_id == world.org.id, Notification.kind == "after_hours"))
    assert n is not None and "Possible person" in n.title and "can be wrong" in n.body
    th = client.get(f"/api/analytics/events/{ev.id}/thumbnail", headers=world.h)
    assert th.status_code == 200 and th.headers["content-type"] == "image/jpeg"
    # the store manager of the other store cannot fetch it
    mh = login(client, world.mgr_email)
    assert client.get(f"/api/analytics/events/{ev.id}/thumbnail", headers=mh).status_code in (403, 404)
    # retention removes old detection events and their thumbnails
    from app.models import RetentionPolicy
    from app.services.retention import enforce_org
    pol = db.scalar(select(RetentionPolicy).where(RetentionPolicy.organisation_id == world.org.id,
                                                  RetentionPolicy.data_type == "analytics_events"))
    pol.retain_days = 1
    db.commit()
    path = Path(ev.thumbnail_path)
    enforce_org(db, world.org.id)
    assert db.get(VideoEvent, ev.id) is None and not path.exists()


@needs_models
def test_redaction_blurs_faces_automatically(world, client, db, tmp_path):
    import hashlib

    import cv2
    from app.models import SavedClip
    out_dir = get_settings().data_dir / "clips" / str(world.org.id)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = _video(out_dir / f"face-{uuid.uuid4().hex[:6]}.mp4", "face", seconds=2)
    now = datetime.now(timezone.utc)
    c = SavedClip(organisation_id=world.org.id, camera_id=world.cam.id, start_at=now - timedelta(seconds=2), end_at=now,
                  file_path=str(path), status="ready", sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                  size_bytes=path.stat().st_size, duration_seconds=2.0, title="Counter")
    db.add(c)
    db.commit()
    r = client.post(f"/api/media/clips/{c.id}/redact", headers=world.h,
                    json={"regions": [], "auto_faces": True, "reason": "Customer faces for insurer"})
    assert r.status_code == 201, r.text
    red = db.get(SavedClip, r.json()["id"])
    af = red.derivation["auto_faces"]
    assert af["frames"] == 30 and af["frames_with_faces"] >= 25 and af["model_verified"]
    assert "can miss faces" in af["note"]
    import json
    assert "automatic detector" in json.loads(Path(red.manifest_path).read_text())["warning"]

    def first(p):
        cap = cv2.VideoCapture(str(p))
        ok, img = cap.read()
        cap.release()
        return img
    a, b = first(path), first(red.file_path)
    face = (slice(93, 133), slice(226, 257))  # where the detector finds the face in the sample photo
    assert b[face].std() < a[face].std() * 0.7
    assert abs(a[250:, :150].astype(int) - b[250:, :150]).mean() < 6  # the rest of the picture is unchanged
    streams = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", red.file_path],
                             capture_output=True, text=True).stdout.split()
    assert streams == ["video"]
    # without regions and without auto_faces there is nothing to redact
    assert client.post(f"/api/media/clips/{c.id}/redact", headers=world.h,
                       json={"regions": [], "reason": "nothing selected"}).status_code == 422
