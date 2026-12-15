"""Acceptance tests 13 (daily report) and 16 (retention)."""
from datetime import timedelta

from sqlalchemy import select

from app.core.timeutil import utcnow
from app.models import ExceptionEvent, RetentionPolicy, VideoSegment
from app.services.retention import enforce_org
from tests.helpers import SAMPLE


def test_daily_exception_report_accuracy(world, client, db):  # AT13
    world.csv_integration()
    world.import_csv(SAMPLE)
    x = db.scalar(select(ExceptionEvent).where(ExceptionEvent.organisation_id == world.org.id,
                                               ExceptionEvent.rule_code == "A_DELETED_CASH_ORDER"))
    client.post(f"/api/exceptions/{x.id}/review", headers=world.h,
                json={"status": "substantiated_policy_breach", "note": "Reviewed footage and drawer count.",
                      "substantiated_loss": "22.90"})
    rep = client.get(f"/api/reports/exceptions?location_id={world.loc.id}&date=2026-03-03", headers=world.h).json()
    t = rep["totals"]
    assert t["transactions"] == 2 and t["sales_cents"] == 1970 + 1190
    assert t["cash_sales_cents"] == 1970 and t["card_sales_cents"] == 1190
    assert t["void_and_deleted_count"] == 1 and t["void_and_deleted_value_cents"] == 2290
    total = db.scalar(select(__import__("sqlalchemy").func.count()).where(ExceptionEvent.organisation_id == world.org.id))
    assert rep["exceptions"]["total"] == total
    assert rep["exceptions"]["reviewed"] == 1 and rep["exceptions"]["unreviewed"] == total - 1
    assert rep["verified_losses"]["substantiated_loss_cents"] == 2290
    assert "not a loss" in rep["suspicious_activity"]["note"]
    assert rep["period_start_utc"] == "2026-03-02T13:00:00+00:00"  # Sydney midnight in AEDT
    # the day before has nothing
    empty = client.get(f"/api/reports/exceptions?location_id={world.loc.id}&date=2026-03-02", headers=world.h).json()
    assert empty["totals"]["transactions"] == 0 and empty["exceptions"]["total"] == 0
    text = client.get(f"/api/reports/exceptions?location_id={world.loc.id}&date=2026-03-03&format=text", headers=world.h).text
    assert "SUSPICIOUS ACTIVITY (not losses)" in text and "$22.90" in text


def test_retention_enforced(world, db, tmp_path):  # AT16
    old_file = tmp_path / "old.mp4"
    old_file.write_bytes(b"x")
    held_file = tmp_path / "held.mp4"
    held_file.write_bytes(b"x")
    now = utcnow()
    old = VideoSegment(organisation_id=world.org.id, camera_id=world.cam.id, start_at=now - timedelta(days=40),
                       end_at=now - timedelta(days=40) + timedelta(minutes=10), file_path=str(old_file))
    held = VideoSegment(organisation_id=world.org.id, camera_id=world.cam.id, start_at=now - timedelta(days=41),
                        end_at=now - timedelta(days=41) + timedelta(minutes=10), file_path=str(held_file), retention_hold=True)
    recent = VideoSegment(organisation_id=world.org.id, camera_id=world.cam.id, start_at=now - timedelta(days=1),
                          end_at=now - timedelta(days=1) + timedelta(minutes=10), file_path="/nonexistent")
    db.add_all([old, held, recent])
    db.commit()
    pol = db.scalar(select(RetentionPolicy).where(RetentionPolicy.organisation_id == world.org.id,
                                                  RetentionPolicy.data_type == "video"))
    assert pol.retain_days == 30
    out = enforce_org(db, world.org.id)
    assert out["video"] == 1
    ids = set(db.scalars(select(VideoSegment.id).where(VideoSegment.organisation_id == world.org.id)))
    assert ids == {held.id, recent.id}
    assert not old_file.exists() and held_file.exists()
