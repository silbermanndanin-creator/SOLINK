"""Recording schedule (trading hours) and the recording storage guard. No running relay needed."""
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select, update

from app.core.config import get_settings
from app.models import AuditLog, Camera, VideoSegment
from app.services import media

SYD = ZoneInfo("Australia/Sydney")
DAILY = {d: [["08:30", "22:00"]] for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")}


def syd(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi, tzinfo=SYD)


def test_within_trading_hours():
    f = media.within_trading_hours
    assert f({}, "Australia/Sydney", syd(2026, 12, 16, 3, 0)) is None
    assert f(DAILY, "Australia/Sydney", syd(2026, 12, 16, 8, 29)) is False
    assert f(DAILY, "Australia/Sydney", syd(2026, 12, 16, 8, 30)) is True
    assert f(DAILY, "Australia/Sydney", syd(2026, 12, 16, 21, 59)) is True
    assert f(DAILY, "Australia/Sydney", syd(2026, 12, 16, 22, 0)) is False
    # margin widens both ends
    assert f(DAILY, "Australia/Sydney", syd(2026, 12, 16, 8, 0), 30) is True
    assert f(DAILY, "Australia/Sydney", syd(2026, 12, 16, 7, 59), 30) is False
    assert f(DAILY, "Australia/Sydney", syd(2026, 12, 16, 22, 29), 30) is True
    assert f(DAILY, "Australia/Sydney", syd(2026, 12, 16, 22, 30), 30) is False
    # a span past midnight (Friday 18:00 to 02:00) still applies early on Saturday; closed days are closed
    late = {"fri": [["18:00", "02:00"]]}
    assert f(late, "Australia/Sydney", syd(2026, 12, 19, 1, 30)) is True   # Saturday 01:30
    assert f(late, "Australia/Sydney", syd(2026, 12, 19, 2, 30)) is False
    assert f(late, "Australia/Sydney", syd(2026, 12, 16, 19, 0)) is False  # Wednesday
    # 24:00 means midnight; UTC input is converted to the location's time
    assert f({"wed": [["20:00", "24:00"]]}, "Australia/Sydney", syd(2026, 12, 16, 23, 59)) is True
    assert f(DAILY, "Australia/Sydney", datetime(2026, 12, 16, 0, 0, tzinfo=UTC)) is True  # 11:00 Sydney
    # daylight saving starts 4 Oct 2026 in Sydney: opening hour is still local time
    assert f(DAILY, "Australia/Sydney", syd(2026, 10, 4, 8, 45)) is True


def test_recording_follows_schedule(db, world, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "record_trading_margin_minutes", 30)
    world.loc.trading_hours = DAILY
    cam = world.cam
    cam.source_type, cam.record_schedule = "simulated", "trading_hours"
    db.commit()
    at = {"t": syd(2026, 12, 16, 7, 59)}
    monkeypatch.setattr(media, "utcnow", lambda: at["t"].astimezone(UTC))
    assert media.recording_now(db, cam) is False
    assert media.desired_conf(db, cam)["record"] is False   # the camera path stays up: live view still works
    at["t"] = syd(2026, 12, 16, 8, 0)
    assert media.recording_now(db, cam) is True and media.desired_conf(db, cam)["record"] is True
    at["t"] = syd(2026, 12, 16, 22, 30)
    assert media.recording_now(db, cam) is False
    cam.record_schedule = "always"
    assert media.recording_now(db, cam) is True
    cam.record_schedule, cam.recording_enabled = "trading_hours", False
    assert media.recording_now(db, cam) is False
    # no trading hours on the location: never silently stop recording
    cam.recording_enabled = True
    world.loc.trading_hours = {}
    assert media.recording_now(db, cam) is True
    db.rollback()


def test_paused_camera_is_not_degraded(db, world, monkeypatch):
    cam = world.cam
    cam.record_schedule, cam.status = "trading_hours", "unknown"
    world.loc.trading_hours = DAILY
    db.commit()
    night = syd(2026, 12, 16, 3, 0).astimezone(UTC)
    monkeypatch.setattr(media, "utcnow", lambda: night)

    class FakeRelay:
        def runtime_paths(self):
            return {media.path_name(cam.id): {"ready": True, "readyTime": (night - timedelta(hours=5)).isoformat()}}

    res = {r.camera_id: r for r in media.check_health(db, FakeRelay())}
    assert res[cam.id].status == "online"
    assert "paused outside trading hours" in res[cam.id].reason
    cam.record_schedule = "always"
    db.commit()
    res = {r.camera_id: r for r in media.check_health(db, FakeRelay())}
    assert res[cam.id].status == "degraded"   # should be recording, nothing written


def _segments(db, world, tmp_path, n=4, size=1000):
    out = []
    for i in range(n):
        f = tmp_path / f"seg{i}.mp4"
        f.write_bytes(b"\0" * size)
        start = datetime(2000, 1, 1, tzinfo=UTC) + timedelta(hours=i)   # older than anything else in the test DB
        seg = VideoSegment(organisation_id=world.org.id, camera_id=world.cam.id, start_at=start,
                           end_at=start + timedelta(minutes=5), file_path=str(f), size_bytes=size, complete=True)
        db.add(seg)
        out.append(seg)
    db.commit()
    return out


def test_storage_cap_deletes_oldest_footage_but_never_held(db, world, tmp_path, monkeypatch):
    s = get_settings()
    segs = _segments(db, world, tmp_path)
    segs[0].retention_hold = True   # oldest, but held for a case
    db.commit()
    used = media.storage_status(db, tmp_path)["used_bytes"]
    monkeypatch.setattr(s, "recording_min_free_gb", 0)
    monkeypatch.setattr(s, "recording_max_gb", (used - 1500) / media.GB)   # need to free 1500 bytes
    out = media.enforce_storage(db, tmp_path)
    assert out["deleted"] == 2 and out["freed_bytes"] == 2000 and out["short_bytes"] == 0
    left = {v.file_path for v in db.scalars(select(VideoSegment).where(VideoSegment.camera_id == world.cam.id))}
    assert left == {segs[0].file_path, segs[3].file_path}
    assert (tmp_path / "seg0.mp4").exists() and not (tmp_path / "seg1.mp4").exists()
    assert not (tmp_path / "seg2.mp4").exists() and (tmp_path / "seg3.mp4").exists()
    log = db.scalar(select(AuditLog).where(AuditLog.organisation_id == world.org.id,
                                           AuditLog.action == "recordings.pruned_for_space"))
    assert log is not None and log.details["segments"] == 2
    # under the cap now: nothing more happens
    assert media.enforce_storage(db, tmp_path)["deleted"] == 0


def test_storage_low_free_space_and_nothing_deletable(db, world, tmp_path, monkeypatch):
    s = get_settings()
    _segments(db, world, tmp_path, n=2)
    monkeypatch.setattr(s, "recording_max_gb", 0)
    monkeypatch.setattr(s, "recording_min_free_gb", 1)

    class DU:
        total, used, free = 10 * media.GB, 0, media.GB - 1000   # 1000 bytes short of the minimum free space

    monkeypatch.setattr(media.shutil, "disk_usage", lambda _p: DU)
    assert media.enforce_storage(db, tmp_path)["deleted"] == 1   # oldest 1000-byte segment frees enough

    # everything held: nothing is deleted, the shortfall is reported
    unheld = list(db.scalars(select(VideoSegment.id).where(VideoSegment.retention_hold.is_(False))))
    db.execute(update(VideoSegment).where(VideoSegment.id.in_(unheld)).values(retention_hold=True))
    db.commit()
    try:
        out = media.enforce_storage(db, tmp_path)
        assert out["deleted"] == 0 and out["short_bytes"] == 1000
    finally:
        db.execute(update(VideoSegment).where(VideoSegment.id.in_(unheld)).values(retention_hold=False))
        db.commit()


def test_schedule_and_storage_api(db, world):
    c = world.client
    r = c.post("/api/cameras", headers=world.h, json={"location_id": world.loc.id, "name": "Sched Cam",
                                                     "record_schedule": "trading_hours"})
    assert r.status_code == 201 and r.json()["record_schedule"] == "trading_hours"
    cid = r.json()["id"]
    assert c.patch(f"/api/cameras/{cid}", headers=world.h, json={"record_schedule": "always"}).json()["record_schedule"] == "always"
    assert c.patch(f"/api/cameras/{cid}", headers=world.h, json={"record_schedule": "sometimes"}).status_code == 422
    assert db.get(Camera, cid) is not None
    st = c.get("/api/media/storage", headers=world.h)
    assert st.status_code == 200 and {"used_bytes", "max_bytes", "free_bytes", "estimated_days"} <= st.json().keys()
    bad = c.put(f"/api/locations/{world.loc.id}", headers=world.h, json={
        "code": "S1", "name": "Store One", "trading_hours": {"mon": [["08:30", "25:00"]]}})
    assert bad.status_code == 422


def test_storage_endpoint_needs_settings_permission(world):
    from tests.conftest import login
    h = login(world.client, world.mgr_email)
    assert world.client.get("/api/media/storage", headers=h).status_code == 403


def test_storage_estimate_uses_the_smaller_of_cap_and_disk(db, world, tmp_path, monkeypatch):
    s = get_settings()
    now = datetime.now(UTC)
    f = tmp_path / "today.mp4"
    f.write_bytes(b"\0")
    db.add(VideoSegment(organisation_id=world.org.id, camera_id=world.cam.id, start_at=now - timedelta(hours=1),
                        end_at=now, file_path=str(f), size_bytes=media.GB, complete=True))
    db.commit()

    class DU:
        total, used, free = 100 * media.GB, 0, 20 * media.GB

    monkeypatch.setattr(media.shutil, "disk_usage", lambda _p: DU)
    monkeypatch.setattr(s, "recording_min_free_gb", 10)
    monkeypatch.setattr(s, "recording_max_gb", 200)
    d = world.client.get("/api/media/storage", headers=world.h).json()
    last = d["last_24h_bytes"]
    # disk allows used + 20 GB free - 10 GB kept free, far less than the 200 GB cap
    assert d["estimated_days"] == round((d["used_bytes"] + 10 * media.GB) / last, 1)
    monkeypatch.setattr(s, "recording_max_gb", 0.5)
    d = world.client.get("/api/media/storage", headers=world.h).json()
    assert d["estimated_days"] == round(0.5 * media.GB / last, 1)


def test_camera_edit_changes_password_only_and_uses_backoff_script(db, world):
    from app.core.security import decrypt_secret
    c = world.client
    r = c.post("/api/cameras", headers=world.h, json={
        "location_id": world.loc.id, "name": "Hik ch1", "username": "coogee", "password": "first-pass",
        "streams": [{"kind": "main", "url": "rtsp://192.168.1.6:554/Streaming/Channels/102"}]})
    cid = r.json()["id"]
    r = c.patch(f"/api/cameras/{cid}", headers=world.h, json={"password": "second-pass"})
    assert r.status_code == 200 and "second-pass" not in r.text
    db.expire_all()
    cam = db.get(Camera, cid)
    assert decrypt_secret(cam.username_enc) == "coogee" and decrypt_secret(cam.password_enc) == "second-pass"
    run = media.desired_conf(db, cam)["runOnInit"]
    assert run.startswith("sh ") and "sv-pull.sh" in run
    assert run.endswith("rtsp://coogee:second-pass@192.168.1.6:554/Streaming/Channels/102")
    audit = db.scalar(select(AuditLog).where(AuditLog.entity_id == str(cid), AuditLog.action == "camera.updated"))
    assert "second-pass" not in str(audit.details)


def test_delete_camera_only_without_footage(db, world, tmp_path):
    c = world.client
    r = c.post("/api/cameras", headers=world.h, json={
        "location_id": world.loc.id, "name": "Wrong channel", "username": "coogee", "password": "pw",
        "streams": [{"kind": "sub", "url": "rtsp://192.168.1.6:554/Streaming/Channels/102"}]})
    cid = r.json()["id"]
    assert c.delete(f"/api/cameras/{cid}", headers=world.h).status_code == 204
    db.expire_all()
    assert db.get(Camera, cid) is None
    assert db.scalar(select(AuditLog).where(AuditLog.entity_id == str(cid), AuditLog.action == "camera.deleted"))
    assert c.delete(f"/api/cameras/{cid}", headers=world.h).status_code == 404
    # a camera with footage is evidence-bearing: disable, never delete
    now = datetime.now(UTC)
    db.add(VideoSegment(organisation_id=world.org.id, camera_id=world.cam.id, start_at=now - timedelta(minutes=5),
                        end_at=now, file_path=str(tmp_path / "x.mp4"), size_bytes=1, complete=True))
    db.commit()
    r = c.delete(f"/api/cameras/{world.cam.id}", headers=world.h)
    assert r.status_code == 409 and "Disable it instead" in r.json()["detail"]
