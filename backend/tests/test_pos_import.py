"""Acceptance tests 1-4 plus import edge cases."""
from sqlalchemy import func, select, text

from app.models import ExceptionEvent, RawPosRecord, Transaction, TransactionEvent, TransactionItem
from tests.helpers import HEADER, SAMPLE


def test_import_persists_transactions(world, db):  # AT1
    world.csv_integration()
    job = world.import_csv(SAMPLE)
    assert job["status"] == "completed", job
    assert job["rows_total"] == 6 and job["rows_failed"] == 0
    txs = {t.external_id: t for t in db.scalars(select(Transaction).where(Transaction.organisation_id == world.org.id))}
    assert set(txs) == {"T1", "T2", "T3"}
    t1 = txs["T1"]
    assert t1.status == "completed" and t1.gross_cents == 1970 and t1.gst_cents == 179 and t1.payment_method == "cash"
    assert t1.completed_at.isoformat() == "2026-03-03T01:01:00+00:00"  # stored in UTC
    assert db.scalar(select(func.count()).where(TransactionItem.transaction_id == t1.id)) == 2
    assert db.scalar(select(func.count()).where(RawPosRecord.integration_id == world.integration_id)) == 6


def test_reimport_is_idempotent(world, db):  # AT2
    world.csv_integration()
    world.import_csv(SAMPLE)
    counts = lambda: (db.scalar(select(func.count()).where(Transaction.organisation_id == world.org.id)),  # noqa: E731
                      db.scalar(select(func.count()).where(TransactionEvent.organisation_id == world.org.id)),
                      db.scalar(select(func.count()).where(ExceptionEvent.organisation_id == world.org.id)))
    before = counts()
    job = world.import_csv(SAMPLE)
    assert job["rows_duplicate"] == 6 and job["rows_inserted"] == 0
    assert counts() == before


def test_deletion_event_preserved(world, db):  # AT3
    world.csv_integration()
    world.import_csv(SAMPLE)
    t2 = db.scalar(select(Transaction).where(Transaction.organisation_id == world.org.id, Transaction.external_id == "T2"))
    evs = [e.event_type for e in db.scalars(select(TransactionEvent).where(TransactionEvent.transaction_id == t2.id)
                                            .order_by(TransactionEvent.normalized_event_time))]
    assert evs == ["created", "deleted"]
    assert t2.status == "deleted"
    # later completion of a different tx then deletion after completion keeps both events
    world.import_csv(HEADER + "T3,S1,R1,E1,DELETED,03/03/2026 13:10:00,EFTPOS,11.90,,,,,,,\n")
    t3 = db.scalar(select(Transaction).where(Transaction.organisation_id == world.org.id, Transaction.external_id == "T3"))
    db.refresh(t3)
    evs = [e.event_type for e in db.scalars(select(TransactionEvent).where(TransactionEvent.transaction_id == t3.id)
                                            .order_by(TransactionEvent.normalized_event_time))]
    assert evs == ["completed", "deleted"] and t3.status == "deleted"


def test_event_log_is_append_only(world, db):
    world.csv_integration()
    world.import_csv(SAMPLE)
    import pytest
    from sqlalchemy.exc import DBAPIError
    with pytest.raises(DBAPIError):
        db.execute(text("UPDATE transaction_events SET amount_cents = 0 WHERE organisation_id = :o"), {"o": world.org.id})
    db.rollback()
    with pytest.raises(DBAPIError):
        db.execute(text("DELETE FROM transaction_events WHERE organisation_id = :o"), {"o": world.org.id})
    db.rollback()


def test_deleted_cash_order_raises_exception(world, db):  # AT4
    world.csv_integration()
    job = world.import_csv(SAMPLE)
    assert job["exceptions_created"] >= 1
    x = db.scalar(select(ExceptionEvent).where(ExceptionEvent.organisation_id == world.org.id,
                                               ExceptionEvent.rule_code == "A_DELETED_CASH_ORDER"))
    assert x is not None and x.status == "unreviewed" and x.amount_cents == 2290 and x.operator_ref == "E2"
    assert "not a finding of wrongdoing" in x.explanation and "payment method = cash" in x.explanation
    assert x.register_id == world.reg.id
    assert x.score_breakdown[0]["factor"] == "rule_severity"


def test_time_fields_kept_separately(world, db):
    world.reg.clock_offset_seconds = 5
    db.commit()
    world.csv_integration()
    world.import_csv(SAMPLE)
    e = db.scalar(select(TransactionEvent).where(TransactionEvent.organisation_id == world.org.id,
                                                 TransactionEvent.event_type == "deleted"))
    assert e.source_event_time_raw == "03/03/2026 12:06:30"
    assert (e.normalized_event_time - e.source_event_time).total_seconds() == 5
    assert e.ingested_at > e.source_event_time


def test_bad_rows_reported_not_fabricated(world, db):
    world.csv_integration()
    bad = HEADER + "\n".join([
        "B1,S1,R1,E1,COMPLETED,,Cash,10.00,,,,,,,",                      # no time
        "B2,S1,R1,E1,COMPLETED,04/10/2026 02:30:00,Cash,10.00,,,,,,,",   # DST gap
        "B3,S1,R1,E1,COMPLETED,03/03/2026 14:00:00,Cash,10.001,,,,,,,",  # sub-cent
        "B4,S1,R1,E1,TELEPORT,03/03/2026 14:00:00,Cash,10.00,,,,,,,",    # unknown event value
        "B5,S1,R1,E1,COMPLETED,03/03/2026 14:00:00,Cash,10.00,,,,,,,",
    ]) + "\n"
    job = world.import_csv(bad)
    assert job["status"] == "completed_with_errors" and job["rows_failed"] == 4
    assert {t.external_id for t in db.scalars(select(Transaction).where(Transaction.organisation_id == world.org.id))} == {"B5"}


def test_final_only_export_warns_and_gates_rules(world, client):
    world.csv_integration(export_mode="final_only", caps=["completed_transactions", "line_items", "operator_ids"])
    mapping = {"columns": {"transaction_id": "txn", "register_id": "till", "completed_time": "time",
                           "payment_method": "payment", "gross_amount": "total", "status": "event"},
               "timezone": "Australia/Sydney"}
    job = world.import_csv(SAMPLE.replace("CREATED", "COMPLETED"), mapping=mapping)
    assert any("may NOT be detectable" in w for w in job["warnings"])
    rules = {r["code"]: r for r in client.get("/api/rules", headers=world.h).json()["items"]}
    assert rules["A_DELETED_CASH_ORDER"]["available"] is False
    assert "deletion_events" in rules["A_DELETED_CASH_ORDER"]["missing_capabilities"]
    r = client.post("/api/integrations", headers=world.h, json={"name": "x", "kind": "csv", "export_mode": "final_only",
                                                                "capabilities": ["deletion_events"]})
    assert r.status_code == 422


def test_ambiguous_dst_time_flagged(world, db):
    world.csv_integration()
    job = world.import_csv(HEADER + "A1,S1,R1,E1,COMPLETED,05/04/2026 02:30:00,Card,10.00,,,,,,,\n")
    assert any("daylight saving" in w for w in job["warnings"])
    e = db.scalar(select(TransactionEvent).where(TransactionEvent.organisation_id == world.org.id))
    assert e.time_ambiguous is True


def test_csv_preview_suggests_mapping(world, client):
    world.csv_integration()
    csv = "Transaction ID,Register,Staff ID,Timestamp,Total,Tender Type,Status\nX1,R1,E1,03/03/2026 12:00,5.00,Cash,Completed\n"
    r = client.post(f"/api/integrations/{world.integration_id}/uploads", headers=world.h,
                    files={"file": ("a.csv", csv.encode(), "text/csv")})
    m = r.json()["preview"]["suggested_mapping"]
    assert m["transaction_id"] == "Transaction ID" and m["register_id"] == "Register"
    assert m["event_time"] == "Timestamp" and m["payment_method"] == "Tender Type" and m["status"] == "Status"
