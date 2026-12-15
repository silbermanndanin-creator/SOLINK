"""Acceptance tests 5-7: register-camera linkage, calibrated seek, missing footage."""
from datetime import datetime, timedelta

from sqlalchemy import select

from app.models import ExceptionEvent, Transaction, TransactionEvent, VideoSegment
from tests.helpers import SAMPLE


def _setup(world, db):
    world.csv_integration()
    world.import_csv(SAMPLE)
    return db.scalar(select(ExceptionEvent).where(ExceptionEvent.organisation_id == world.org.id,
                                                  ExceptionEvent.rule_code == "A_DELETED_CASH_ORDER"))


def test_exception_links_register_cameras(world, client, db):  # AT5
    x = _setup(world, db)
    v = client.get(f"/api/exceptions/{x.id}", headers=world.h).json()["video"]
    cams = v["cameras"]
    assert [c["camera_id"] for c in cams] == [world.cam.id, world.cam2.id]
    assert cams[0]["is_primary"] is True


def test_seek_uses_calibrated_offsets(world, client, db):  # AT6
    x = _setup(world, db)
    ev = db.get(TransactionEvent, x.transaction_event_id)
    pos = ev.source_event_time  # 2026-03-03T01:06:30Z
    # operator observed the deletion on camera 4 seconds after the POS clock said
    r = client.post(f"/api/registers/{world.reg.id}/calibrations", headers=world.h,
                    json={"transaction_event_id": ev.id, "video_time": (pos + timedelta(seconds=4)).isoformat()})
    assert r.status_code == 201, r.text
    assert r.json()["clock_offset_seconds"] == 4.0
    v = client.get(f"/api/transactions/{x.transaction_id}/playback?event_id={ev.id}", headers=world.h).json()
    primary, secondary = v["cameras"]
    assert datetime.fromisoformat(primary["seek_time"]) == pos + timedelta(seconds=4)
    assert datetime.fromisoformat(secondary["seek_time"]) == pos + timedelta(seconds=5.5)  # +1.5s camera offset
    assert datetime.fromisoformat(primary["window_start"]) == pos + timedelta(seconds=4 - 30)
    assert datetime.fromisoformat(primary["window_end"]) == pos + timedelta(seconds=4 + 60)
    assert primary["confidence"]["level"] in ("medium", "high")


def test_missing_and_partial_footage_reported(world, client, db):  # AT7
    x = _setup(world, db)
    v = client.get(f"/api/transactions/{x.transaction_id}/playback", headers=world.h).json()
    assert v["status"] == "missing" and "No recorded footage" in v["message"]
    assert all(c["coverage"]["status"] == "missing" for c in v["cameras"])
    assert v["cameras"][0]["confidence"]["level"] == "low"  # never calibrated
    seek = datetime.fromisoformat(v["cameras"][0]["seek_time"])
    # primary camera has footage only for the first part of the window
    db.add(VideoSegment(organisation_id=world.org.id, camera_id=world.cam.id, start_at=seek - timedelta(minutes=5),
                        end_at=seek + timedelta(seconds=10), file_path="/nonexistent/seg.mp4"))
    db.commit()
    v = client.get(f"/api/transactions/{x.transaction_id}/playback", headers=world.h).json()
    c = v["cameras"][0]
    assert c["coverage"]["status"] == "partial" and c["coverage"]["covered_seconds"] == 40.0
    assert c["coverage"]["gaps"][0]["seconds"] == 50.0
    assert v["status"] == "partial"


def test_unmapped_register(world, client, db):
    world.csv_integration()
    world.import_csv(SAMPLE.replace(",R1,", ",R9,"))
    t = db.scalar(select(Transaction).where(Transaction.organisation_id == world.org.id, Transaction.external_id == "T1"))
    v = client.get(f"/api/transactions/{t.id}/playback", headers=world.h).json()
    assert v["status"] == "no_camera_mapped"
