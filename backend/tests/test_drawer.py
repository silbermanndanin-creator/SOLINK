"""Cash drawer check (experimental): a drawer seen open on the POS camera with no sale on that register is flagged."""
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
from sqlalchemy import select

from app.models import Camera, CameraZone, ExceptionEvent, VideoEvent
from app.rules.engine import evaluate_drawers
from app.services import vision
from tests.helpers import HEADER
from tests.test_analytics import SYD, _enable_direct, _segment

DRAWER = [[0.3125, 0.5556], [0.6875, 0.5556], [0.6875, 0.8333], [0.3125, 0.8333]]  # 200..440 x 200..300 at 640x360


def _scene(path: Path, seconds: int, *, open_: str = "0", light: str = "0") -> Path:
    """A counter with a shut drawer; `open_` (ffmpeg enable expression over t) slides the cash tray out."""
    f = ("drawbox=x=200:y=200:w=240:h=100:color=0x303030:t=fill,"
         f"drawbox=x=205:y=205:w=230:h=90:color=0xb8b8b8:t=fill:enable='{open_}',"
         f"drawbox=x=260:y=205:w=8:h=90:color=0x202020:t=fill:enable='{open_}',"
         f"drawbox=x=330:y=205:w=8:h=90:color=0x202020:t=fill:enable='{open_}',"
         f"eq=brightness=0.08:enable='{light}'")
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"color=c=0x707070:size=640x360:duration={seconds}:rate=10", "-vf", f,
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-t", str(seconds), str(path)], check=True)
    return path


def test_drawer_watcher():
    w = vision.DrawerWatcher()
    t = 0.0
    for c in [0.0] * 4 + [0.6] + [0.0] * 4 + [0.6] * 10 + [0.1] * 3 + [0.7] * 2 + [0.0] * 6:
        w.update(t, c)
        t += 0.5
    # a single open-looking sample is ignored; a short dip back to shut (1.5 s) does not end the opening
    assert [(o.start, o.end, o.still_open) for o in w.finish(t)] == [(4.5, 11.5, False)]
    w = vision.DrawerWatcher()
    for i in range(6):
        w.update(i * 0.5, 0.5)
    o = w.finish(2.5)
    assert len(o) == 1 and o[0].still_open and o[0].end == 2.5
    w = vision.DrawerWatcher(open_at_start=True)  # still open from the previous recording
    for i in range(10):
        w.update(i * 0.5, 0.6 if i < 4 else 0.0)
    o = w.finish(4.5)
    assert len(o) == 1 and o[0].continues and not o[0].still_open and o[0].end == 1.5


def test_changed_fraction_ignores_lighting():
    import cv2
    frame = np.full((360, 640, 3), 110, np.uint8)
    cv2.rectangle(frame, (200, 200), (440, 300), (48, 48, 48), -1)
    ref, mask = vision.zone_crop(frame, DRAWER)
    brighter = cv2.convertScaleAbs(frame, alpha=1.0, beta=25)
    assert vision.changed_fraction(vision.zone_crop(brighter, DRAWER)[0], ref, mask) < 0.01
    cv2.rectangle(frame, (205, 205), (435, 295), (184, 184, 184), -1)
    assert vision.changed_fraction(vision.zone_crop(frame, DRAWER)[0], ref, mask) > vision.DRAWER_OPEN_FRACTION


def _sales(world, *times: str) -> None:
    rows = [f"S{i},S1,R1,E1,COMPLETED,03/12/2026 {t},Cash,10.00,0.91,,,,,," for i, t in enumerate(times)]
    world.import_csv(HEADER + "\n".join(rows) + "\n")


def test_drawer_open_without_sale_is_flagged(world, client, db, tmp_path):
    cam, reg = world.cam, world.reg
    reg.clock_offset_seconds = 7.0  # the till's clock runs 7 s behind the recorder (calibrated)
    db.commit()
    world.csv_integration()
    r = client.post(f"/api/analytics/cameras/{cam.id}/zones", headers=world.h,
                    json={"name": "Drawer POS 1", "zone_type": "cash_drawer", "polygon": DRAWER, "register_id": reg.id})
    assert r.status_code == 201, r.text
    zid = r.json()["id"]
    assert r.json()["config"] == {"register_id": reg.id}
    other = client.post(f"/api/analytics/cameras/{cam.id}/zones", headers=world.h,
                        json={"name": "x", "zone_type": "cash_drawer", "polygon": DRAWER, "register_id": 999999})
    assert other.status_code == 422
    t0 = datetime(2026, 12, 3, 12, 0, tzinfo=SYD).astimezone(timezone.utc)
    _segment(db, world, cam, _scene(tmp_path / "shut.mp4", 4), t0 - timedelta(minutes=10), 4)
    r = client.post(f"/api/analytics/zones/{zid}/mark-shut", headers=world.h)
    assert r.status_code == 200, r.text
    assert r.json()["config"]["reference_at"] and "reference" not in r.json()["config"]  # no server path in responses
    _enable_direct(db, cam, detect_people=False)  # drawer checks need no person detector
    # 12:00:10 drawer opens for 8 s (a cash sale at 12:00:12); 12:05:10 it opens again with no sale near it,
    # with the lights changing at 12:05:30 (must not look like an opening)
    _segment(db, world, cam, _scene(tmp_path / "a.mp4", 30, open_="between(t,10,18)"), t0, 30)
    _segment(db, world, cam, _scene(tmp_path / "b.mp4", 40, open_="between(t,10,16)", light="gte(t,30)"),
             t0 + timedelta(minutes=5), 40)
    _sales(world, "12:00:05")  # 12:00:12 on the recorder's clock
    r = vision.run_analysis(db)
    assert r["errors"] == 0, r
    evs = list(db.scalars(select(VideoEvent).where(VideoEvent.zone_id == zid).order_by(VideoEvent.start_at)))
    assert len(evs) == 2, [(e.start_at, e.end_at, e.details) for e in evs]
    assert abs((evs[0].start_at - (t0 + timedelta(seconds=10))).total_seconds()) <= 1.5
    assert abs((evs[1].start_at - (t0 + timedelta(minutes=5, seconds=10))).total_seconds()) <= 1.5
    # the POS has not reported past either opening's window yet: nothing is judged, nothing flagged
    assert all("pos_check" not in e.details for e in evs)
    assert db.scalar(select(ExceptionEvent).where(ExceptionEvent.rule_code == "R_DRAWER_OPEN_NO_SALE",
                                                  ExceptionEvent.organisation_id == world.org.id)) is None
    _sales(world, "12:12:00")  # the next hourly report: sales up to 12:12 settle both openings
    db.expire_all()
    evs = list(db.scalars(select(VideoEvent).where(VideoEvent.zone_id == zid).order_by(VideoEvent.start_at)))
    assert [e.details.get("pos_check") for e in evs] == ["sale", "flagged"]
    exc = list(db.scalars(select(ExceptionEvent).where(ExceptionEvent.rule_code == "R_DRAWER_OPEN_NO_SALE",
                                                       ExceptionEvent.organisation_id == world.org.id)))
    assert len(exc) == 1
    e = exc[0]
    assert e.register_id == reg.id and e.status == "unreviewed" and e.transaction_id is None
    assert abs((e.occurred_at - evs[1].start_at).total_seconds()) < 1
    assert "no sale, refund or no-sale was recorded on Register 1" in e.explanation
    assert "12:00:12 (5 min before)" in e.explanation and "not a finding" in e.explanation
    assert evaluate_drawers(db, world.org.id, t0 - timedelta(days=1), t0 + timedelta(days=1)) == 0  # judged once
    d = client.get(f"/api/exceptions/{e.id}", headers=world.h).json()
    seek = datetime.fromisoformat(d["video"]["cameras"][0]["seek_time"])
    assert abs((seek - evs[1].start_at).total_seconds()) < 1  # the footage opens at the drawer opening
    listed = client.get("/api/exceptions?rule_code=R_DRAWER_OPEN_NO_SALE", headers=world.h)
    assert listed.status_code == 200 and e.public_id in listed.text
    s = client.get(f"/api/analytics/summary?location_id={world.loc.id}&date=2026-12-03", headers=world.h).json()
    d = next(x for x in s["drawers"] if x["zone_id"] == zid)
    assert (d["openings"], d["matched_to_sale"], d["flagged"], d["register_name"]) == (2, 1, 1, "Register 1")
    # moving the zone drops the shut picture
    moved = [[x + 0.01, y] for x, y in DRAWER]
    r = client.put(f"/api/analytics/zones/{zid}", headers=world.h,
                   json={"name": "Drawer POS 1", "zone_type": "cash_drawer", "polygon": moved, "register_id": reg.id})
    assert r.status_code == 200 and r.json()["config"] == {"register_id": reg.id}
    assert not vision.reference_path(cam, zid).exists()


def test_keep_analytics_only(world, db):
    cam, cam2 = world.cam, world.cam2
    for c in (cam, cam2):
        c.analytics_enabled = True
    zs = [CameraZone(camera_id=cam.id, name="Drawer", zone_type="cash_drawer", polygon=DRAWER, config={}),
          CameraZone(camera_id=cam.id, name="Queue", zone_type="queue", polygon=DRAWER, config={}),
          CameraZone(camera_id=cam2.id, name="Dining", zone_type="occupancy", polygon=DRAWER, config={})]
    db.add_all(zs)
    db.flush()
    t = datetime(2026, 12, 3, 1, 0, tzinfo=timezone.utc)
    db.add_all([VideoEvent(organisation_id=world.org.id, camera_id=cam2.id, zone_id=zs[2].id, event_type="person",
                           start_at=t, end_at=t, details={}),
                VideoEvent(organisation_id=world.org.id, camera_id=cam.id, zone_id=zs[0].id, event_type="drawer_open",
                           start_at=t, end_at=t, details={})])
    db.commit()
    try:
        vision.keep_analytics_only(db, "nope", org_id=world.org.id)
        raise AssertionError("expected an error")
    except ValueError as exc:
        assert "Counter Cam" in str(exc)
    r = vision.keep_analytics_only(db, "counter cam", org_id=world.org.id)
    db.commit()
    assert r["analytics_turned_off"] == ["Entrance Cam"] and r["zones_deleted"] == 2 and r["drawer_zones_left"] == 1
    db.expire_all()
    assert db.get(Camera, cam.id).analytics_enabled and not db.get(Camera, cam2.id).analytics_enabled
    assert [z.name for z in db.scalars(select(CameraZone).where(CameraZone.camera_id.in_([cam.id, cam2.id])))] == ["Drawer"]
    assert [e.event_type for e in db.scalars(select(VideoEvent).where(VideoEvent.organisation_id == world.org.id))] == \
        ["drawer_open"]
