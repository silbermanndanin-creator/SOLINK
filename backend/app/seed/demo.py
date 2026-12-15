"""Demonstration environment. Everything created here is flagged is_demo and labelled DEMONSTRATION.

Run:  python -m app.cli seed-demo        (or POST /api/demo/reset as a demo owner)
"""
import logging
import random
import time as _time
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import case, delete, func, select, text
from sqlalchemy.orm import Session

from app.core.db import SessionLocal
from app.core.security import encrypt_secret
from app.core.timeutil import local_day_bounds_utc, utcnow
from app.models import (Camera, CameraHealthEvent, CameraStream, ExceptionEvent, Investigation, InvestigationEvidence,
                        InvestigationNote, Organisation, PosIntegration, ReconciliationRecord, Refund, Register,
                        RegisterCameraMapping, Role, Transaction, User, UserLocationAccess)
from app.pos.adapters import SourceRow
from app.pos.importer import import_rows
from app.rules.engine import evaluate_range
from app.seed.bootstrap import add_location, create_organisation, ensure_reference_data
from app.seed.simulator import DEMO_MAPPING, FULL_CAPS, SimConfig, Simulator

log = logging.getLogger(__name__)
DEMO_PASSWORD = "StoreVision-Demo-2026!"
DEMO_SLUG = "demo-chicken-co"
TRADING_HOURS = {d: [["10:00", "21:00"]] for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")}
CAMERAS = [  # name, area, description
    ("Front Counter - Register 1", "front_counter", "Overhead view of register 1 and cash drawer"),
    ("Front Counter - Register 2", "front_counter", "Overhead view of register 2 and cash drawer"),
    ("Catering Counter", "front_counter", "Catering pickup counter and register 3"),
    ("Customer Entrance", "entrance", "Entrance door and queue area"),
    ("Kitchen - Rotisserie Line", "kitchen", "Rotisserie and hot food line (no audio)"),
    ("Storage Room Door", "storage", "Stock room door from corridor side"),
]


def seed_demo(db: Session, *, days: int = 30, seed: int = 20261215) -> dict:
    t0 = _time.time()
    ensure_reference_data(db)
    org, owner = create_organisation(db, name="Demo Chicken Co (DEMONSTRATION DATA)", slug=DEMO_SLUG,
                                     admin_email="demo.owner@storevision.local", admin_password=DEMO_PASSWORD,
                                     admin_name="Demo Owner", is_demo=True)
    main = add_location(db, org, "DEMO-PAR", "Demo Charcoal Chicken - Parramatta (Demo)", trading_hours=TRADING_HOURS,
                        address="Demonstration address only", is_demo=True)
    second = add_location(db, org, "DEMO-PEN", "Demo Charcoal Chicken - Penrith (Demo)", trading_hours=TRADING_HOURS,
                          address="Demonstration address only", is_demo=True)
    roles = {r.name: r for r in db.scalars(select(Role))}
    from app.core.security import hash_password
    pw = hash_password(DEMO_PASSWORD)
    lp = User(organisation_id=org.id, email="demo.lp@storevision.local", full_name="Demo Loss Prevention Manager",
              role_id=roles["lp_manager"].id, password_hash=pw, all_locations=True)
    mgr = User(organisation_id=org.id, email="demo.manager@storevision.local", full_name="Demo Store Manager (Parramatta)",
               role_id=roles["store_manager"].id, password_hash=pw, all_locations=False)
    viewer = User(organisation_id=org.id, email="demo.viewer@storevision.local", full_name="Demo Viewer (Penrith)",
                  role_id=roles["viewer"].id, password_hash=pw, all_locations=False)
    db.add_all([lp, mgr, viewer])
    db.flush()
    db.add_all([UserLocationAccess(user_id=mgr.id, location_id=main.id),
                UserLocationAccess(user_id=viewer.id, location_id=second.id)])

    regs = {}
    for loc, codes in ((main, [("R1", "Register 1 - Front"), ("R2", "Register 2 - Front"), ("R3", "Register 3 - Catering")]),
                       (second, [("R1", "Register 1 - Front"), ("R2", "Register 2 - Front")])):
        for code, name in codes:
            r = Register(organisation_id=org.id, location_id=loc.id, code=code, name=name,
                         clock_offset_seconds=0.0 if loc is second else {"R1": 2.0, "R2": -3.0, "R3": 0.0}[code])
            db.add(r)
            db.flush()
            regs[(loc.code, code)] = r
    cams = {}
    for i, (name, area, desc) in enumerate(CAMERAS, start=1):
        c = Camera(organisation_id=org.id, location_id=main.id, name=name, area=area, description=desc,
                   manufacturer="Simulated", model="Test pattern", source_type="simulated", status="online",
                   recording_enabled=True, is_demo=True, last_seen_at=utcnow())
        db.add(c)
        db.flush()
        db.add(CameraStream(camera_id=c.id, kind="main", url_enc=encrypt_secret(f"rtsp://demo-nvr.invalid:554/cam{i}/main"),
                            codec="h264", width=1920, height=1080, fps=15))
        db.add(CameraStream(camera_id=c.id, kind="sub", url_enc=encrypt_secret(f"rtsp://demo-nvr.invalid:554/cam{i}/sub"),
                            codec="h264", width=640, height=360, fps=10))
        cams[name] = c
    for reg_code, primary, secondary in (("R1", "Front Counter - Register 1", "Customer Entrance"),
                                         ("R2", "Front Counter - Register 2", "Customer Entrance"),
                                         ("R3", "Catering Counter", None)):
        r = regs[("DEMO-PAR", reg_code)]
        db.add(RegisterCameraMapping(register_id=r.id, camera_id=cams[primary].id, is_primary=True, priority=0,
                                     camera_offset_seconds=0.0))
        if secondary:
            db.add(RegisterCameraMapping(register_id=r.id, camera_id=cams[secondary].id, is_primary=False, priority=1,
                                         camera_offset_seconds=1.0))
    # simulated camera health history
    now = utcnow()
    for c in cams.values():
        db.add(CameraHealthEvent(organisation_id=org.id, camera_id=c.id, event_type="online",
                                 occurred_at=now - timedelta(days=days + 1), details={"demo": True}, is_demo=True))
    k = cams["Kitchen - Rotisserie Line"]
    for d0, hrs in ((12, 3), (5, 1)):
        off = now - timedelta(days=d0, hours=4)
        db.add(CameraHealthEvent(organisation_id=org.id, camera_id=k.id, event_type="offline", occurred_at=off,
                                 details={"reason": "RTSP connection timed out (simulated)"}, is_demo=True))
        db.add(CameraHealthEvent(organisation_id=org.id, camera_id=k.id, event_type="online",
                                 occurred_at=off + timedelta(hours=hrs), details={"demo": True}, is_demo=True))
    s = cams["Storage Room Door"]
    db.add(CameraHealthEvent(organisation_id=org.id, camera_id=s.id, event_type="recording_failed",
                             occurred_at=now - timedelta(days=2, hours=3), details={"reason": "disk write error (simulated)"},
                             is_demo=True))
    db.add(CameraHealthEvent(organisation_id=org.id, camera_id=s.id, event_type="offline",
                             occurred_at=now - timedelta(hours=2), details={"reason": "no RTSP response (simulated)"}, is_demo=True))
    s.status, s.last_seen_at = "offline", now - timedelta(hours=2)

    integ = PosIntegration(organisation_id=org.id, location_id=main.id, name="Demo POS simulator (event-stream CSV)",
                           kind="csv", export_mode="event_stream", capabilities=FULL_CAPS, config={"mapping": DEMO_MAPPING},
                           enabled=True, is_demo=True)
    db.add(integ)
    db.commit()

    tz = ZoneInfo(org.timezone)
    today = now.astimezone(tz).date()
    sims = [(Simulator(SimConfig(store_code="DEMO-PAR", registers=["R1", "R2", "R3"], catering_register="R3",
                                 operators_am=["E101", "E102", "E103", "E104"], operators_pm=["E105", "E106", "E107", "E108"],
                                 managers=["M201", "M202"], anomaly_operator="E107", prefix="P"), seed=seed), days),
            (Simulator(SimConfig(store_code="DEMO-PEN", registers=["R1", "R2"], operators_am=["E301", "E302"],
                                 operators_pm=["E303", "E304"], managers=["M401"], daily_min=180, daily_max=240,
                                 prefix="N"), seed=seed + 1), 7)]
    total_rows = 0
    for sim, ndays in sims:
        for i in range(ndays, -1, -1):
            day = today - timedelta(days=i)
            rows = sim.day_rows(day, until=now.astimezone(tz) if i == 0 else None)
            src = [SourceRow(n, r) for n, r in enumerate(rows, start=2)]
            import_rows(db, integ, src, run_rules=False)
            db.commit()
            total_rows += len(rows)
    _seed_reconciliation(db, org.id, today, days, seed)
    start = local_day_bounds_utc(today - timedelta(days=days), org.timezone)[0]
    created = evaluate_range(db, org.id, start, now + timedelta(minutes=1))
    db.commit()
    _seed_investigations(db, org.id, main.id, lp.id, mgr.id)
    db.commit()
    tx = db.scalar(select(func.count(Transaction.id)).where(Transaction.organisation_id == org.id))
    return {"organisation_id": org.id, "rows_imported": total_rows, "transactions": tx, "exceptions": created,
            "seconds": round(_time.time() - t0, 1), "login": {"email": "demo.owner@storevision.local", "password": DEMO_PASSWORD}}


def _seed_reconciliation(db: Session, org_id: int, today: date, days: int, seed: int) -> None:
    rng = random.Random(seed + 7)
    regs = list(db.scalars(select(Register).where(Register.organisation_id == org_id)))
    for r in regs:
        from app.models import Location
        loc = db.get(Location, r.location_id)
        for i in range(days, 0, -1):
            d = today - timedelta(days=i)
            start, end = local_day_bounds_utc(d, loc.timezone)
            cash = db.scalar(select(func.coalesce(func.sum(Transaction.gross_cents), 0)).where(
                Transaction.register_id == r.id, Transaction.payment_method == "cash",
                Transaction.status.in_(["completed", "refunded", "partially_refunded"]),
                Transaction.completed_at >= start, Transaction.completed_at < end))
            if not cash:
                continue
            refunds = db.scalar(select(func.coalesce(func.sum(Refund.amount_cents), 0)).join(
                Transaction, Transaction.id == Refund.transaction_id).where(
                Transaction.register_id == r.id, Refund.method == "cash", Refund.occurred_at >= start, Refund.occurred_at < end))
            expected = 30000 + cash - refunds  # $300 float
            roll = rng.random()
            variance = 0 if roll < 0.8 else rng.choice([-500, -1000, -2000, -4550, 500, 1500, -250])
            db.add(ReconciliationRecord(organisation_id=org_id, location_id=r.location_id, register_id=r.id,
                                        business_date=d, shift_ref="day", expected_cash_cents=expected,
                                        counted_cash_cents=expected + variance, variance_cents=variance,
                                        counted_by=rng.choice(["M201", "M202"]) if loc.code == "DEMO-PAR" else "M401",
                                        counted_at=datetime.combine(d, time(21, 30), tzinfo=ZoneInfo(loc.timezone)),
                                        notes="Synthetic demonstration count", is_demo=True))
    db.commit()


def _seed_investigations(db: Session, org_id: int, loc_id: int, lp_id: int, mgr_id: int) -> None:
    excs = list(db.scalars(select(ExceptionEvent).where(ExceptionEvent.organisation_id == org_id,
                                                        ExceptionEvent.location_id == loc_id,
                                                        ExceptionEvent.rule_code == "A_DELETED_CASH_ORDER")
                           .order_by(ExceptionEvent.score.desc(), ExceptionEvent.occurred_at.desc()).limit(4)))
    if not excs:
        return
    inv = Investigation(organisation_id=org_id, location_id=loc_id, reference="INV-DEMO-0001",
                        title="Review of deleted cash orders - Register cluster (DEMONSTRATION)",
                        description="Synthetic case created by the demonstration seed to illustrate case management.",
                        status="in_review", assigned_to=lp_id, created_by=mgr_id, is_demo=True)
    db.add(inv)
    db.flush()
    for x in excs:
        db.add(InvestigationEvidence(investigation_id=inv.id, evidence_type="exception", exception_id=x.id,
                                     notes="Linked from exception queue", added_by=mgr_id))
        if x.transaction_id:
            db.add(InvestigationEvidence(investigation_id=inv.id, evidence_type="transaction", transaction_id=x.transaction_id,
                                         added_by=mgr_id))
    db.add(InvestigationNote(investigation_id=inv.id, author_id=mgr_id,
                             body="Demo note: footage to be reviewed against each deleted order before any conclusion."))
    db.add(Investigation(organisation_id=org_id, location_id=loc_id, reference="INV-DEMO-0002",
                         title="Cash reconciliation variance follow-up (DEMONSTRATION)", status="open",
                         assigned_to=mgr_id, created_by=lp_id, is_demo=True))


def purge_demo(db: Session) -> int:
    ids = list(db.scalars(select(Organisation.id).where(Organisation.is_demo.is_(True))))
    if not ids:
        return 0
    db.execute(text("SET LOCAL storevision.allow_purge = 'on'"))
    for oid in ids:
        db.execute(delete(Organisation).where(Organisation.id == oid))
    db.commit()
    return len(ids)


def reset_demo(days: int = 30) -> dict:
    with SessionLocal() as db:
        purged = purge_demo(db)
    with SessionLocal() as db:
        out = seed_demo(db, days=days)
    out["purged_organisations"] = purged
    return out
