from datetime import date

from sqlalchemy import func, select

from app.models import ExceptionEvent, ExceptionReview
from app.rules.engine import evaluate_range
from tests.conftest import login
from tests.helpers import HEADER, SAMPLE


def _count(db, org_id, code=None):
    q = select(func.count()).where(ExceptionEvent.organisation_id == org_id)
    if code:
        q = q.where(ExceptionEvent.rule_code == code)
    return db.scalar(q)


def test_reevaluation_does_not_duplicate(world, client, db):
    world.csv_integration()
    world.import_csv(SAMPLE)
    n = _count(db, world.org.id)
    r = client.post("/api/rules/evaluate", headers=world.h, json={"date_from": "2026-03-01", "date_to": "2026-03-05"})
    assert r.status_code == 200 and r.json()["created"] == 0
    assert _count(db, world.org.id) == n


def test_aggregate_rule_fires_once_per_window(world, db):
    world.csv_integration()
    rows = []
    for i in range(5):  # 5 deletions by E9 within 25 minutes (threshold 3 in 60)
        rows.append(f"H{i},S1,R1,E9,CREATED,03/03/2026 15:{i * 5:02d}:00,Card,,,,Chips,1,4.50,,")
        rows.append(f"H{i},S1,R1,E9,DELETED,03/03/2026 15:{i * 5 + 1:02d}:00,Card,4.50,,,,,,,")
    world.import_csv(HEADER + "\n".join(rows) + "\n")
    assert _count(db, world.org.id, "H_REPEATED_CANCELLATIONS") == 1
    x = db.scalar(select(ExceptionEvent).where(ExceptionEvent.organisation_id == world.org.id,
                                               ExceptionEvent.rule_code == "H_REPEATED_CANCELLATIONS"))
    assert "Operator E9 had 3 matching events" in x.explanation
    # importing overlapping data again in a separate batch must not produce another exception in the cooldown window
    world.import_csv(HEADER + "H9,S1,R1,E9,DELETED,03/03/2026 15:40:00,Card,4.50,,,,,,,\n")
    assert _count(db, world.org.id, "H_REPEATED_CANCELLATIONS") == 1


def test_trading_hours_and_custom_rule(world, client, db):
    world.csv_integration()
    world.import_csv(HEADER + "K1,S1,R1,E1,COMPLETED,03/03/2026 22:15:00,Card,30.00,,,,,,,\n")
    assert _count(db, world.org.id, "K_OUTSIDE_TRADING_HOURS") == 1
    definition = {"event_types": ["completed"], "conditions": {"op": "and", "items": [
        {"field": "amount_cents", "cmp": "gte", "value": 2500}, {"field": "payment_method", "cmp": "eq", "value": "card"}]}}
    dry = client.post("/api/rules/test", headers=world.h, json={"date_from": "2026-03-03", "date_to": "2026-03-03",
                                                                 "definition": definition})
    assert dry.status_code == 200 and dry.json()["matches"] == 1
    r = client.post("/api/rules", headers=world.h, json={"name": "Large card sale", "severity": "low", "definition": definition})
    assert r.status_code == 201, r.text
    bad = client.post("/api/rules", headers=world.h, json={"name": "Bad rule", "definition": {
        "conditions": {"op": "and", "items": [{"field": "employee_guilt", "cmp": "eq", "value": 1}]}}})
    assert bad.status_code == 422


def test_review_workflow_requires_authority(world, client, db):
    world.csv_integration()
    world.import_csv(SAMPLE)
    x = db.scalar(select(ExceptionEvent).where(ExceptionEvent.organisation_id == world.org.id,
                                               ExceptionEvent.rule_code == "A_DELETED_CASH_ORDER"))
    # store manager cannot see Store One at all
    mh = login(client, world.mgr_email)
    assert client.post(f"/api/exceptions/{x.id}/review", headers=mh, json={"status": "legitimate", "note": "ok"}).status_code == 404
    # outcome requires a note; adverse finding requires justification
    assert client.post(f"/api/exceptions/{x.id}/review", headers=world.h, json={"status": "legitimate"}).status_code == 422
    r = client.post(f"/api/exceptions/{x.id}/review", headers=world.h,
                    json={"status": "substantiated_policy_breach", "note": "short"})
    assert r.status_code == 422
    r = client.post(f"/api/exceptions/{x.id}/review", headers=world.h,
                    json={"status": "under_investigation", "note": "pulling footage"})
    assert r.status_code == 200
    r = client.post(f"/api/exceptions/{x.id}/review", headers=world.h,
                    json={"status": "substantiated_policy_breach", "note": "Footage reviewed with area manager; cash retained.",
                          "substantiated_loss": "22.90"})
    assert r.status_code == 200
    db.expire_all()
    x = db.get(ExceptionEvent, x.id)
    assert x.substantiated_loss_cents == 2290
    hist = list(db.scalars(select(ExceptionReview).where(ExceptionReview.exception_id == x.id).order_by(ExceptionReview.id)))
    assert [h.to_status for h in hist] == ["under_investigation", "substantiated_policy_breach"]


def test_rates_are_normalised(world, client):
    world.csv_integration()
    world.import_csv(SAMPLE)
    r = client.get("/api/exceptions/rates?group_by=register&date_from=2026-03-01&date_to=2026-03-05", headers=world.h)
    item = r.json()["items"][0]
    assert item["transactions"] == 2 and item["per_100_transactions"] == round(100 * item["exceptions"] / 2, 2)
    assert item["low_volume"] is True
