"""Dirty-table timing (experimental): a table compared with a picture of it clean, only while nobody is at it."""
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.models import VideoEvent
from app.services import vision
from tests.test_analytics import SYD, _models_ready, _segment

needs_models = pytest.mark.skipif(not _models_ready(), reason="analytics models not installed "
                                  "(scripts/fetch-models.sh yolox_tiny yunet test_image)")
TABLE = [[0.3125, 0.5556], [0.6875, 0.5556], [0.6875, 0.8333], [0.3125, 0.8333]]  # 200..440 x 200..300 at 640x360


def _scene(path: Path, seconds: int, *, cup: str = "0", person: str = "0", light: str = "0") -> Path:
    """A grey room with a light table. `cup`/`person`/`light` are ffmpeg enable expressions over t (seconds)."""
    img = get_settings().models_dir / "test_person.jpg"
    f = ("[0:v]drawbox=x=200:y=200:w=240:h=100:color=0xc8c8c8:t=fill,"
         f"drawbox=x=290:y=230:w=44:h=34:color=0x202020:t=fill:enable='{cup}',"
         f"eq=brightness=0.08:enable='{light}'[bg];[1:v]scale=230:-2[p];[bg][p]overlay=x=205:y=130:enable='{person}'")
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"color=c=0x505050:size=640x360:duration={seconds}:rate=10", "-i", str(img), "-filter_complex", f,
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-t", str(seconds), str(path)], check=True)
    return path


def test_table_watcher_states():
    w = vision.TableWatcher()
    t = 0.0
    for _ in range(30):  # people at the table: never "left dirty"
        w.update(t, True, None); t += 1
    for _ in range(40):  # they leave a mess
        w.update(t, False, 0.2); t += 1
    for _ in range(5):   # someone clears it
        w.update(t, True, None); t += 1
    for _ in range(20):
        w.update(t, False, 0.0); t += 1
    eps = w.finish(t)
    assert [(e.start, e.end, e.outcome) for e in eps] == [(30.0, 75.0, "cleared")]
    # people sit down at a table nobody cleared
    w = vision.TableWatcher()
    for i in range(30):
        w.update(i, False, 0.3)
    for i in range(30, 200):
        w.update(i, True, None)
    assert [(e.start, e.end, e.outcome) for e in w.finish(200)] == [(0.0, 30.0, "reoccupied")]
    # brief dirt (someone puts a bag down for a moment) is ignored; an open episode carries over
    w = vision.TableWatcher()
    for i in range(10):
        w.update(i, False, 0.3)
    for i in range(10, 20):
        w.update(i, False, 0.0)
    assert w.finish(20) == []
    w = vision.TableWatcher(open_episode=True)
    for i in range(15):
        w.update(i, False, 0.0)
    eps = w.finish(15)
    assert len(eps) == 1 and eps[0].continues and eps[0].outcome == "cleared" and eps[0].end == 0.0


def test_changed_fraction_ignores_lighting():
    import cv2
    frame = np.full((360, 640, 3), 80, np.uint8)
    cv2.rectangle(frame, (200, 200), (440, 300), (200, 200, 200), -1)
    ref, mask = vision.table_crop(frame, TABLE)
    brighter = cv2.convertScaleAbs(frame, alpha=1.0, beta=25)
    assert vision.table_changed_fraction(vision.table_crop(brighter, TABLE)[0], ref, mask) < 0.01
    cv2.rectangle(frame, (290, 230), (334, 264), (30, 30, 30), -1)
    assert vision.table_changed_fraction(vision.table_crop(frame, TABLE)[0], ref, mask) > vision.TABLE_DIRTY_FRACTION


@needs_models
def test_table_left_dirty_until_cleared(world, client, db, tmp_path):
    cam = world.cam
    client.patch(f"/api/analytics/cameras/{cam.id}", headers=world.h, json={"enabled": True, "acknowledge_privacy": True})
    z = client.post(f"/api/analytics/cameras/{cam.id}/zones", headers=world.h,
                    json={"name": "Table 4", "zone_type": "table", "polygon": TABLE})
    assert z.status_code == 201, z.text
    zid = z.json()["id"]
    t0 = datetime(2026, 12, 3, 12, 0, tzinfo=SYD).astimezone(timezone.utc)
    # marking clean needs an empty table in the latest recording
    _segment(db, world, cam, _scene(tmp_path / "busy.mp4", 4, person="1"), t0 - timedelta(minutes=10), 4)
    r = client.post(f"/api/analytics/zones/{zid}/mark-clean", headers=world.h)
    assert r.status_code == 409 and "someone is at this table" in r.text
    _segment(db, world, cam, _scene(tmp_path / "clean.mp4", 4), t0 - timedelta(minutes=5), 4)
    r = client.post(f"/api/analytics/zones/{zid}/mark-clean", headers=world.h)
    assert r.status_code == 200, r.text
    assert r.json()["config"]["reference_at"] and "reference" not in r.json()["config"]  # no server path in responses
    db.refresh(cam)
    cam.analytics_ack_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
    db.commit()
    # 0–15 s people at the table; 15 s they leave a cup; 45 s lights change; 60–66 s someone clears it.
    # The scene is split over two recordings at 40 s, so the open episode must carry over.
    _segment(db, world, cam, _scene(tmp_path / "a.mp4", 40, cup="gte(t,15)", person="lt(t,15)"), t0, 40)
    _segment(db, world, cam, _scene(tmp_path / "b.mp4", 50, cup="lt(t,20)", person="between(t,20,26)",
                                    light="gte(t,5)"), t0 + timedelta(seconds=40), 50)
    r = vision.run_analysis(db)
    assert r["errors"] == 0, r
    evs = list(db.scalars(select(VideoEvent).where(VideoEvent.zone_id == zid, VideoEvent.event_type == "table_dirty")))
    assert len(evs) == 1, [(e.start_at, e.end_at, e.details) for e in evs]
    e = evs[0]
    assert e.details["outcome"] == "cleared" and e.details["experimental"]
    assert abs((e.start_at - (t0 + timedelta(seconds=15))).total_seconds()) <= 3
    assert abs((e.end_at - (t0 + timedelta(seconds=66))).total_seconds()) <= 4
    s = client.get(f"/api/analytics/summary?location_id={world.loc.id}&date=2026-12-03", headers=world.h).json()
    tab = next(t for t in s["tables"] if t["zone_id"] == zid)
    assert tab["times_left"] == 1 and tab["cleared"] == 1 and tab["not_clear_since"] is None
    assert 0.7 <= tab["avg_minutes_to_clear"] <= 0.95
    assert any("Table timing is experimental" in n for n in s["notes"])
    # moving the zone drops the clean picture; deleting it removes the file
    moved = [[x + 0.01, y] for x, y in TABLE]
    r = client.put(f"/api/analytics/zones/{zid}", headers=world.h, json={"name": "Table 4", "zone_type": "table", "polygon": moved})
    assert r.status_code == 200 and "reference_at" not in r.json()["config"]
    assert not vision.table_reference_path(cam, zid).exists()
