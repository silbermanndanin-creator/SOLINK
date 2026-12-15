"""Dashboard metrics and reports, computed from database records only."""
from datetime import date, datetime, timedelta

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from app.core.timeutil import local_day_bounds_utc
from app.models import (Camera, CameraHealthEvent, ExceptionEvent, ExceptionRule, Location, Refund, Register,
                        Transaction)

SALE_STATUSES = ("completed", "refunded", "partially_refunded")
OPEN_STATUSES = ("unreviewed", "under_investigation")


def _sale_filter(loc_ids, start, end):
    return and_(Transaction.location_id.in_(loc_ids), Transaction.completed_at >= start, Transaction.completed_at < end,
                Transaction.status.in_(SALE_STATUSES))


def kpis(db: Session, org_id: int, loc_ids: list[int], start: datetime, end: datetime) -> dict:
    if not loc_ids:
        return {}
    row = db.execute(select(
        func.count(Transaction.id), func.coalesce(func.sum(Transaction.gross_cents), 0),
        func.coalesce(func.sum(case((Transaction.payment_method == "cash", Transaction.gross_cents), else_=0)), 0),
        func.coalesce(func.sum(case((Transaction.payment_method == "card", Transaction.gross_cents), else_=0)), 0),
        func.coalesce(func.sum(case((Transaction.payment_method == "cash", 1), else_=0)), 0),
        func.coalesce(func.sum(Transaction.discount_cents), 0),
        func.coalesce(func.sum(Transaction.gst_cents), 0),
    ).where(Transaction.organisation_id == org_id, _sale_filter(loc_ids, start, end))).one()
    count, gross, cash, card, cash_count, disc, gst = row
    status_counts = dict(db.execute(select(Transaction.status, func.count()).where(
        Transaction.organisation_id == org_id, Transaction.location_id.in_(loc_ids),
        Transaction.first_event_at >= start, Transaction.first_event_at < end,
        Transaction.status.in_(["deleted", "voided"])).group_by(Transaction.status)).all())
    void_value = db.scalar(select(func.coalesce(func.sum(Transaction.gross_cents), 0)).where(
        Transaction.organisation_id == org_id, Transaction.location_id.in_(loc_ids),
        Transaction.first_event_at >= start, Transaction.first_event_at < end,
        Transaction.status.in_(["deleted", "voided"])))
    refunds = db.execute(select(func.count(Refund.id), func.coalesce(func.sum(Refund.amount_cents), 0))
                         .join(Transaction, Transaction.id == Refund.transaction_id)
                         .where(Transaction.organisation_id == org_id, Transaction.location_id.in_(loc_ids),
                                Refund.occurred_at >= start, Refund.occurred_at < end)).one()
    exc = db.execute(select(
        func.count(ExceptionEvent.id),
        func.coalesce(func.sum(case((ExceptionEvent.status.in_(OPEN_STATUSES), 1), else_=0)), 0),
        func.coalesce(func.sum(func.abs(ExceptionEvent.amount_cents)), 0),
        func.coalesce(func.sum(case((ExceptionEvent.status == "unreviewed", 1), else_=0)), 0),
        func.coalesce(func.sum(ExceptionEvent.substantiated_loss_cents), 0),
    ).where(ExceptionEvent.organisation_id == org_id, ExceptionEvent.location_id.in_(loc_ids),
            ExceptionEvent.occurred_at >= start, ExceptionEvent.occurred_at < end)).one()
    return {
        "sales_cents": int(gross), "transaction_count": int(count),
        "average_transaction_cents": int(gross) // int(count) if count else 0,
        "cash_sales_cents": int(cash), "card_sales_cents": int(card), "cash_transaction_count": int(cash_count),
        "discount_cents": int(disc), "gst_reported_cents": int(gst),
        "deleted_count": int(status_counts.get("deleted", 0)), "voided_count": int(status_counts.get("voided", 0)),
        "deleted_voided_value_cents": int(void_value or 0),
        "refund_count": int(refunds[0]), "refund_cents": int(refunds[1]),
        "exception_count": int(exc[0]), "open_exception_count": int(exc[1]), "unreviewed_exception_count": int(exc[3]),
        # Flagged value is the total value of transactions under review. It is NOT a confirmed loss.
        "flagged_value_cents": int(exc[2]),
        "substantiated_loss_cents": int(exc[4]),
        "exceptions_per_100_transactions": round(100 * exc[0] / count, 2) if count else None,
    }


def hourly(db: Session, org_id: int, loc_ids: list[int], start, end, tz: str) -> list[dict]:
    hour = func.extract("hour", func.timezone(tz, Transaction.completed_at))
    rows = db.execute(select(hour.label("h"), func.count(), func.coalesce(func.sum(Transaction.gross_cents), 0),
                             func.coalesce(func.sum(case((Transaction.payment_method == "cash", 1), else_=0)), 0))
                      .where(Transaction.organisation_id == org_id, _sale_filter(loc_ids, start, end))
                      .group_by("h").order_by("h")).all()
    by = {int(h): (c, s, cash) for h, c, s, cash in rows}
    return [{"hour": h, "label": f"{(h % 12) or 12}{'am' if h < 12 else 'pm'}", "transactions": int(by.get(h, (0, 0, 0))[0]),
             "sales_cents": int(by.get(h, (0, 0, 0))[1]), "cash_transactions": int(by.get(h, (0, 0, 0))[2])}
            for h in range(24)]


def daily_series(db: Session, org_id: int, loc_ids: list[int], start, end, tz: str) -> list[dict]:
    day_tx = func.date(func.timezone(tz, Transaction.completed_at))
    tx = {d: (c, s) for d, c, s in db.execute(
        select(day_tx.label("d"), func.count(), func.coalesce(func.sum(Transaction.gross_cents), 0))
        .where(Transaction.organisation_id == org_id, _sale_filter(loc_ids, start, end)).group_by("d")).all()}
    day_ex = func.date(func.timezone(tz, ExceptionEvent.occurred_at))
    ex = {d: (c, h) for d, c, h in db.execute(
        select(day_ex.label("d"), func.count(),
               func.coalesce(func.sum(case((ExceptionEvent.severity.in_(["high", "critical"]), 1), else_=0)), 0))
        .where(ExceptionEvent.organisation_id == org_id, ExceptionEvent.location_id.in_(loc_ids),
               ExceptionEvent.occurred_at >= start, ExceptionEvent.occurred_at < end).group_by("d")).all()}
    days = sorted(set(tx) | set(ex))
    out = []
    for d in days:
        c, s = tx.get(d, (0, 0))
        e, h = ex.get(d, (0, 0))
        out.append({"date": d.isoformat(), "label": d.strftime("%d/%m"), "transactions": int(c), "sales_cents": int(s),
                    "exceptions": int(e), "high_severity": int(h),
                    "exceptions_per_100": round(100 * e / c, 2) if c else None})
    return out


def exception_rates(db: Session, org_id: int, loc_ids: list[int], start, end, group_by: str) -> list[dict]:
    """Exception counts normalised by transaction volume (per 100 transactions)."""
    if group_by == "register":
        txq = select(Transaction.register_id, func.count()).where(Transaction.organisation_id == org_id,
                                                                  _sale_filter(loc_ids, start, end)).group_by(Transaction.register_id)
        exq = select(ExceptionEvent.register_id, func.count()).where(
            ExceptionEvent.organisation_id == org_id, ExceptionEvent.location_id.in_(loc_ids),
            ExceptionEvent.occurred_at >= start, ExceptionEvent.occurred_at < end).group_by(ExceptionEvent.register_id)
        names = {r.id: r.name for r in db.scalars(select(Register).where(Register.location_id.in_(loc_ids)))}
    else:
        txq = select(Transaction.operator_ref, func.count()).where(Transaction.organisation_id == org_id,
                                                                   _sale_filter(loc_ids, start, end)).group_by(Transaction.operator_ref)
        exq = select(ExceptionEvent.operator_ref, func.count()).where(
            ExceptionEvent.organisation_id == org_id, ExceptionEvent.location_id.in_(loc_ids),
            ExceptionEvent.occurred_at >= start, ExceptionEvent.occurred_at < end).group_by(ExceptionEvent.operator_ref)
        names = {}
    tx = dict(db.execute(txq).all())
    ex = dict(db.execute(exq).all())
    out = []
    for k in sorted(set(tx) | set(ex), key=lambda x: str(x)):
        if k is None:
            continue
        t, e = int(tx.get(k, 0)), int(ex.get(k, 0))
        out.append({"key": k, "label": names.get(k, str(k)), "transactions": t, "exceptions": e,
                    "per_100_transactions": round(100 * e / t, 2) if t else None,
                    "low_volume": t < 50})
    return out


def camera_health_summary(db: Session, org_id: int, loc_ids: list[int]) -> dict:
    cams = list(db.scalars(select(Camera).where(Camera.organisation_id == org_id, Camera.location_id.in_(loc_ids))))
    return {"total": len(cams), "online": sum(c.status == "online" for c in cams),
            "offline": sum(c.status == "offline" for c in cams), "unknown": sum(c.status == "unknown" for c in cams),
            "cameras": [{"id": c.id, "name": c.name, "status": c.status, "area": c.area, "location_id": c.location_id,
                         "last_seen_at": c.last_seen_at.isoformat() if c.last_seen_at else None, "is_demo": c.is_demo}
                        for c in cams]}


def camera_uptime(db: Session, camera_ids: list[int], start: datetime, end: datetime) -> dict[int, float | None]:
    """Fraction of [start,end) each camera was online, reconstructed from health events (None if no data)."""
    out: dict[int, float | None] = {}
    total = (end - start).total_seconds()
    for cid in camera_ids:
        prev = db.scalar(select(CameraHealthEvent.event_type).where(
            CameraHealthEvent.camera_id == cid, CameraHealthEvent.occurred_at < start,
            CameraHealthEvent.event_type.in_(["online", "offline"])).order_by(CameraHealthEvent.occurred_at.desc()).limit(1))
        evs = list(db.execute(select(CameraHealthEvent.event_type, CameraHealthEvent.occurred_at).where(
            CameraHealthEvent.camera_id == cid, CameraHealthEvent.occurred_at >= start, CameraHealthEvent.occurred_at < end,
            CameraHealthEvent.event_type.in_(["online", "offline"])).order_by(CameraHealthEvent.occurred_at)).all())
        if prev is None and not evs:
            out[cid] = None
            continue
        state, cursor, up = (prev or "online"), start, 0.0
        for et, t in evs:
            if state == "online":
                up += (t - cursor).total_seconds()
            state, cursor = et, t
        if state == "online":
            up += (end - cursor).total_seconds()
        out[cid] = round(up / total, 4)
    return out


def exception_report(db: Session, org_id: int, location: Location, start_day: date, days: int = 1) -> dict:
    start, _ = local_day_bounds_utc(start_day, location.timezone)
    _, end = local_day_bounds_utc(start_day + timedelta(days=days - 1), location.timezone)
    k = kpis(db, org_id, [location.id], start, end)
    by_rule = db.execute(select(ExceptionRule.code, ExceptionRule.name, ExceptionEvent.severity, func.count(),
                                func.coalesce(func.sum(case((ExceptionEvent.status == "unreviewed", 1), else_=0)), 0))
                         .join(ExceptionRule, ExceptionRule.id == ExceptionEvent.rule_id)
                         .where(ExceptionEvent.organisation_id == org_id, ExceptionEvent.location_id == location.id,
                                ExceptionEvent.occurred_at >= start, ExceptionEvent.occurred_at < end)
                         .group_by(ExceptionRule.code, ExceptionRule.name, ExceptionEvent.severity)
                         .order_by(ExceptionRule.code)).all()
    by_status = dict(db.execute(select(ExceptionEvent.status, func.count()).where(
        ExceptionEvent.organisation_id == org_id, ExceptionEvent.location_id == location.id,
        ExceptionEvent.occurred_at >= start, ExceptionEvent.occurred_at < end).group_by(ExceptionEvent.status)).all())
    cams = list(db.scalars(select(Camera).where(Camera.location_id == location.id)))
    up = camera_uptime(db, [c.id for c in cams], start, end)
    reviewed = sum(v for s, v in by_status.items() if s not in OPEN_STATUSES)
    return {
        "report_type": "daily_exceptions" if days == 1 else "loss_prevention_summary",
        "location": {"id": location.id, "name": location.name, "timezone": location.timezone},
        "period_start_local": start_day.strftime("%d/%m/%Y"),
        "period_end_local": (start_day + timedelta(days=days - 1)).strftime("%d/%m/%Y"),
        "period_start_utc": start.isoformat(), "period_end_utc": end.isoformat(),
        "totals": {"sales_cents": k["sales_cents"], "transactions": k["transaction_count"],
                   "cash_sales_cents": k["cash_sales_cents"], "card_sales_cents": k["card_sales_cents"],
                   "refund_cents": k["refund_cents"], "refund_count": k["refund_count"],
                   "void_and_deleted_count": k["deleted_count"] + k["voided_count"],
                   "void_and_deleted_value_cents": k["deleted_voided_value_cents"], "discount_cents": k["discount_cents"]},
        "exceptions": {"total": k["exception_count"], "reviewed": reviewed,
                       "unreviewed": by_status.get("unreviewed", 0),
                       "under_investigation": by_status.get("under_investigation", 0),
                       "by_status": by_status,
                       "by_rule": [{"code": c, "name": n, "severity": s, "count": int(cnt), "unreviewed": int(u)}
                                   for c, n, s, cnt, u in by_rule]},
        "suspicious_activity": {"flagged_value_cents": k["flagged_value_cents"],
                                "note": "Flagged value is the value of transactions that triggered exceptions. "
                                        "It is not a loss figure."},
        "verified_losses": {"substantiated_loss_cents": k["substantiated_loss_cents"],
                            "note": "Only losses recorded by an authorised reviewer after investigation."},
        "camera_availability": [{"camera_id": c.id, "name": c.name, "uptime_fraction": up.get(c.id)} for c in cams],
        "investigations": investigation_summary(db, org_id, location.id, start, end),
    }


def investigation_summary(db: Session, org_id: int, location_id: int, start, end) -> dict:
    """Case activity for a period. Case losses are findings recorded on resolved cases by authorised reviewers."""
    from app.models import Investigation
    base = (Investigation.organisation_id == org_id, Investigation.location_id == location_id)
    opened = db.scalar(select(func.count()).where(*base, Investigation.created_at >= start, Investigation.created_at < end))
    resolved = db.execute(select(Investigation.finding, func.count(), func.coalesce(func.sum(Investigation.substantiated_loss_cents), 0))
                          .where(*base, Investigation.resolved_at >= start, Investigation.resolved_at < end,
                                 Investigation.status.in_(("resolved", "closed")))
                          .group_by(Investigation.finding)).all()
    open_now = db.scalar(select(func.count()).where(*base, Investigation.status.in_(("open", "in_review"))))
    return {"opened": int(opened or 0), "resolved": int(sum(n for _, n, _ in resolved)), "open_at_report_time": int(open_now or 0),
            "resolved_by_finding": {f or "none": int(n) for f, n, _ in resolved},
            "case_substantiated_loss_cents": int(sum(v for _, _, v in resolved)),
            "note": "Case losses are recorded on resolved investigations by authorised reviewers. They may overlap "
                    "with exception-level substantiated losses for the same transactions and are reported separately."}


def location_comparison(db: Session, org_id: int, locations: list[Location], start_day: date, days: int) -> list[dict]:
    rows = []
    for loc in locations:
        r = exception_report(db, org_id, loc, start_day, days)
        t, e = r["totals"], r["exceptions"]
        ups = [c["uptime_fraction"] for c in r["camera_availability"] if c["uptime_fraction"] is not None]
        rows.append({
            "location_id": loc.id, "location": loc.name, "code": loc.code,
            "sales_cents": t["sales_cents"], "transactions": t["transactions"], "cash_sales_cents": t["cash_sales_cents"],
            "refund_cents": t["refund_cents"], "void_and_deleted_count": t["void_and_deleted_count"],
            "discount_cents": t["discount_cents"], "exceptions": e["total"],
            "exceptions_per_100_transactions": round(e["total"] * 100 / t["transactions"], 2) if t["transactions"] else None,
            "reviewed": e["reviewed"], "unreviewed": e["unreviewed"],
            "reviewed_fraction": round(e["reviewed"] / e["total"], 3) if e["total"] else None,
            "flagged_value_cents": r["suspicious_activity"]["flagged_value_cents"],
            "substantiated_loss_cents": r["verified_losses"]["substantiated_loss_cents"],
            "case_substantiated_loss_cents": r["investigations"]["case_substantiated_loss_cents"],
            "open_investigations": r["investigations"]["open_at_report_time"],
            "camera_availability": round(sum(ups) / len(ups), 4) if ups else None,
        })
    return rows
