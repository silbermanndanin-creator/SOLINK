"""Scheduled daily exception summaries and weekly loss-prevention reports."""
import logging
from datetime import timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.money import format_aud
from app.core.timeutil import utcnow
from app.models import Location, ReportSchedule
from app.services.analytics import exception_report
from app.services.notifications import notify_location, send_email

log = logging.getLogger(__name__)


def render_text(rep: dict) -> str:
    t, e = rep["totals"], rep["exceptions"]
    lines = [f"StoreVision report - {rep['location']['name']}",
             f"Period: {rep['period_start_local']} to {rep['period_end_local']} ({rep['location']['timezone']})", "",
             f"Total sales: {format_aud(t['sales_cents'])} across {t['transactions']} transactions",
             f"Cash sales: {format_aud(t['cash_sales_cents'])} | Card sales: {format_aud(t['card_sales_cents'])}",
             f"Refunds: {format_aud(t['refund_cents'])} ({t['refund_count']})",
             f"Voided/deleted: {t['void_and_deleted_count']} ({format_aud(t['void_and_deleted_value_cents'])})",
             f"Discounts: {format_aud(t['discount_cents'])}", "",
             f"Exceptions: {e['total']} (reviewed {e['reviewed']}, unreviewed {e['unreviewed']}, "
             f"under investigation {e['under_investigation']})"]
    for r in e["by_rule"]:
        lines.append(f"  - {r['name']} [{r['severity']}]: {r['count']} ({r['unreviewed']} unreviewed)")
    lines += ["", "SUSPICIOUS ACTIVITY (not losses):",
              f"  Flagged transaction value: {format_aud(rep['suspicious_activity']['flagged_value_cents'])}",
              "VERIFIED LOSSES (recorded by authorised reviewers):",
              f"  Substantiated losses (exception reviews): {format_aud(rep['verified_losses']['substantiated_loss_cents'])}",
              f"  Substantiated losses (resolved investigations): "
              f"{format_aud(rep['investigations']['case_substantiated_loss_cents'])}", "",
              f"Investigations: {rep['investigations']['opened']} opened, {rep['investigations']['resolved']} resolved, "
              f"{rep['investigations']['open_at_report_time']} open", "",
              "Camera availability:"]
    for c in rep["camera_availability"]:
        up = "no data" if c["uptime_fraction"] is None else f"{c['uptime_fraction'] * 100:.1f}%"
        lines.append(f"  - {c['name']}: {up}")
    return "\n".join(lines)


def run_due_schedules(db: Session) -> int:
    n = 0
    now = utcnow()
    for s in db.scalars(select(ReportSchedule).where(ReportSchedule.enabled.is_(True))):
        locs = [db.get(Location, s.location_id)] if s.location_id else \
            list(db.scalars(select(Location).where(Location.organisation_id == s.organisation_id)))
        for loc in locs:
            local = now.astimezone(ZoneInfo(loc.timezone))
            if local.hour != s.send_hour_local:
                continue
            if s.last_run_at and now - s.last_run_at < timedelta(hours=20):
                continue
            if s.frequency == "weekly" and local.weekday() != 0:
                continue
            days = 1 if s.frequency == "daily" else 7
            start_day = local.date() - timedelta(days=days)
            rep = exception_report(db, s.organisation_id, loc, start_day, days)
            body = render_text(rep)
            title = f"{'Daily exception summary' if days == 1 else 'Weekly loss prevention report'} - {loc.name}"
            notify_location(db, org_id=s.organisation_id, location_id=loc.id, kind="report", title=title,
                            body=body[:2000], link=f"/reports?location_id={loc.id}&date={start_day.isoformat()}&days={days}",
                            dedupe_key=f"report:{s.id}:{loc.id}:{start_day.isoformat()}", severity="low",
                            permission="reports.view")
            try:
                send_email(s.recipients, title, body)
            except Exception:  # noqa: BLE001
                log.exception("report email failed")
            n += 1
        s.last_run_at = now
    db.commit()
    return n
