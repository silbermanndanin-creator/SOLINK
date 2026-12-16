from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import Scope, require, resolve_location_ids
from app.api.serializers import exception_out
from app.core.db import get_db
from app.core.timeutil import local_day_bounds_utc, to_local, utcnow
from app.models import ExceptionEvent, ExceptionRule, Location, Organisation, Register, ReportSchedule, Transaction
from app.services.analytics import camera_health_summary, daily_series, exception_report, hourly, kpis
from app.services.audit import audit
from app.services.reports import render_text

router = APIRouter(prefix="/api", tags=["dashboard"])


def _tz(db, scope, location_id):
    return db.get(Location, location_id).timezone if location_id else db.get(Organisation, scope.org_id).timezone


@router.get("/dashboard/overview")
def overview(location_id: int | None = None, date_from: date | None = None, date_to: date | None = None,
             scope: Scope = Depends(require("dashboard.view")), db: Session = Depends(get_db)):
    loc_ids = resolve_location_ids(scope, db, location_id)
    tz = _tz(db, scope, location_id)
    today = to_local(utcnow(), tz).date()
    # Default to the most recent local day with data (demo data may end before "today").
    if date_to is None:
        last = db.scalar(select(func.max(Transaction.completed_at)).where(Transaction.organisation_id == scope.org_id,
                                                                          Transaction.location_id.in_(loc_ids)))
        date_to = min(today, to_local(last, tz).date()) if last else today
    date_from = date_from or date_to
    if date_from > date_to:
        raise HTTPException(422, "date_from after date_to")
    start, end = local_day_bounds_utc(date_from, tz)[0], local_day_bounds_utc(date_to, tz)[1]
    trend_start = local_day_bounds_utc(date_to - timedelta(days=55), tz)[0]
    recent = list(db.scalars(select(ExceptionEvent).where(ExceptionEvent.organisation_id == scope.org_id,
                                                          ExceptionEvent.location_id.in_(loc_ids),
                                                          ExceptionEvent.occurred_at < end)
                             .order_by(ExceptionEvent.occurred_at.desc()).limit(8)))
    rules = {r.id: r.name for r in db.scalars(select(ExceptionRule).where(ExceptionRule.organisation_id == scope.org_id))}
    regs = {r.id: r.name for r in db.scalars(select(Register).where(Register.organisation_id == scope.org_id))}
    demo = bool(db.scalar(select(func.count(Location.id)).where(Location.id.in_(loc_ids), Location.is_demo.is_(True))))
    daily = daily_series(db, scope.org_id, loc_ids, trend_start, end, tz)
    weekly: dict[str, dict] = {}
    for d in daily:
        dd = date.fromisoformat(d["date"])
        wk = (dd - timedelta(days=dd.weekday())).isoformat()
        w = weekly.setdefault(wk, {"week_start": wk, "label": (dd - timedelta(days=dd.weekday())).strftime("%d/%m"),
                                   "exceptions": 0, "transactions": 0, "high_severity": 0})
        w["exceptions"] += d["exceptions"]
        w["transactions"] += d["transactions"]
        w["high_severity"] += d["high_severity"]
    for w in weekly.values():
        w["exceptions_per_100"] = round(100 * w["exceptions"] / w["transactions"], 2) if w["transactions"] else None
    # Some POS sources (e.g. Lightspeed report exports) carry no payment method or discounts: say so rather than $0.
    from app.rules.engine import org_capabilities
    has_payments = db.scalar(select(Transaction.id).where(Transaction.organisation_id == scope.org_id,
                                                          Transaction.location_id.in_(loc_ids),
                                                          Transaction.payment_method.is_not(None)).limit(1)) is not None
    has_discounts = "discount_events" in org_capabilities(db, scope.org_id) or db.scalar(
        select(Transaction.id).where(Transaction.organisation_id == scope.org_id, Transaction.location_id.in_(loc_ids),
                                     Transaction.discount_cents > 0).limit(1)) is not None
    return {"period": {"date_from": date_from.isoformat(), "date_to": date_to.isoformat(), "timezone": tz},
            "contains_demo_data": demo, "kpis": kpis(db, scope.org_id, loc_ids, start, end),
            "pos_data": {"payment_methods": has_payments, "discounts": has_discounts},
            "hourly": hourly(db, scope.org_id, loc_ids, start, end, tz),
            "daily": [d for d in daily if d["date"] >= (date_to - timedelta(days=29)).isoformat()],
            "weekly_exceptions": sorted(weekly.values(), key=lambda w: w["week_start"]),
            "camera_health": camera_health_summary(db, scope.org_id, loc_ids),
            "recent_exceptions": [exception_out(x, rule_name=rules.get(x.rule_id), register_name=regs.get(x.register_id))
                                  for x in recent],
            "labels": {"flagged_value": "Flagged transaction value - under review, not a confirmed loss"}}


@router.get("/reports/exceptions")
def report(location_id: int, date_: date = Query(alias="date"), days: int = Query(1, ge=1, le=31),
           format: str = Query("json", pattern="^(json|text)$"),
           scope: Scope = Depends(require("reports.view")), db: Session = Depends(get_db)):
    loc = db.get(Location, location_id)
    scope.check_object(loc, location_attr="id")
    rep = exception_report(db, scope.org_id, loc, date_, days)
    audit(db, action="report.generated", org_id=scope.org_id, user_id=scope.user.id, ip=scope.ip,
          details={"location_id": location_id, "date": date_.isoformat(), "days": days})
    db.commit()
    if format == "text":
        return PlainTextResponse(render_text(rep))
    return rep


@router.get("/reports/comparison")
def comparison(date_: date = Query(alias="date"), days: int = Query(7, ge=1, le=31),
               format: str = Query("json", pattern="^(json|csv)$"),
               scope: Scope = Depends(require("reports.view")), db: Session = Depends(get_db)):
    """Side-by-side figures for every location the user can access. Flagged values are not losses."""
    from app.services.analytics import location_comparison
    locs = list(db.scalars(select(Location).where(Location.organisation_id == scope.org_id,
                                                  scope.loc_filter(Location.id)).order_by(Location.name)))
    rows = location_comparison(db, scope.org_id, locs, date_, days)
    audit(db, action="report.generated", org_id=scope.org_id, user_id=scope.user.id, ip=scope.ip,
          details={"report": "comparison", "date": date_.isoformat(), "days": days, "locations": len(rows)})
    db.commit()
    if format == "csv":
        import csv
        import io
        buf = io.StringIO()
        if rows:
            w = csv.DictWriter(buf, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        return PlainTextResponse(buf.getvalue(), media_type="text/csv",
                                 headers={"Content-Disposition": f'attachment; filename="comparison-{date_}.csv"'})
    return {"date": date_.isoformat(), "days": days, "rows": rows,
            "labels": {"flagged_value_cents": "Flagged transaction value - under review, not a loss",
                       "substantiated_loss_cents": "Losses recorded on exception reviews by authorised reviewers",
                       "case_substantiated_loss_cents": "Losses recorded on resolved investigations"}}


@router.get("/report-schedules")
def list_schedules(scope: Scope = Depends(require("reports.view")), db: Session = Depends(get_db)):
    return [{"id": s.id, "location_id": s.location_id, "report_type": s.report_type, "frequency": s.frequency,
             "send_hour_local": s.send_hour_local, "recipients": s.recipients, "enabled": s.enabled,
             "last_run_at": s.last_run_at.isoformat() if s.last_run_at else None}
            for s in db.scalars(select(ReportSchedule).where(ReportSchedule.organisation_id == scope.org_id))]


class ScheduleIn(BaseModel):
    location_id: int | None = None
    frequency: str = Field(pattern="^(daily|weekly)$")
    send_hour_local: int = Field(7, ge=0, le=23)
    recipients: list[str] = Field(default_factory=list)
    enabled: bool = True


@router.post("/report-schedules", status_code=201)
def create_schedule(body: ScheduleIn, scope: Scope = Depends(require("reports.manage")), db: Session = Depends(get_db)):
    if body.location_id:
        scope.check_object(db.get(Location, body.location_id), location_attr="id")
    s = ReportSchedule(organisation_id=scope.org_id, report_type="daily_exceptions" if body.frequency == "daily"
                       else "weekly_loss_prevention", **body.model_dump())
    db.add(s)
    db.commit()
    return {"id": s.id}
