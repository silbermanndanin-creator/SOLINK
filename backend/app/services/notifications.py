"""In-app (and optional email) notifications with deduplication, cooldown, acknowledgement and escalation."""
import logging
import smtplib
from collections import defaultdict
from datetime import timedelta
from email.message import EmailMessage

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timeutil import utcnow
from app.models import ExceptionEvent, ExceptionRule, Location, Notification, User, UserLocationAccess

log = logging.getLogger(__name__)
RECENT_HOURS = 24  # historical back-fills must not flood managers with alerts


def _recipients(db: Session, org_id: int, location_id: int, permission: str) -> list[User]:
    users = [u for u in db.scalars(select(User).where(User.organisation_id == org_id, User.is_active.is_(True)))
             if permission in u.permission_codes]
    out = []
    for u in users:
        if u.all_locations or db.scalar(select(UserLocationAccess.user_id).where(
                UserLocationAccess.user_id == u.id, UserLocationAccess.location_id == location_id)):
            out.append(u)
    return out


def upsert_notification(db: Session, *, org_id: int, user_id: int, kind: str, title: str, body: str, link: str | None,
                        dedupe_key: str, severity: str = "medium") -> Notification | None:
    existing = db.scalar(select(Notification).where(Notification.user_id == user_id, Notification.dedupe_key == dedupe_key))
    if existing:
        return None
    n = Notification(organisation_id=org_id, user_id=user_id, kind=kind, title=title, body=body, link=link,
                     dedupe_key=dedupe_key, severity=severity)
    db.add(n)
    return n


def notify_new_exceptions(db: Session, org_id: int) -> int:
    """Create one notification per (rule, location, cooldown bucket) for recent unreviewed exceptions."""
    since = utcnow() - timedelta(hours=RECENT_HOURS)
    rows = db.scalars(select(ExceptionEvent).where(ExceptionEvent.organisation_id == org_id,
                                                   ExceptionEvent.created_at >= since,
                                                   ExceptionEvent.occurred_at >= since,
                                                   ExceptionEvent.status == "unreviewed")).all()
    if not rows:
        return 0
    rules = {r.id: r for r in db.scalars(select(ExceptionRule).where(ExceptionRule.organisation_id == org_id))}
    buckets: dict[tuple, list[ExceptionEvent]] = defaultdict(list)
    for x in rows:
        rule = rules[x.rule_id]
        if not (rule.notify or {}).get("in_app", True):
            continue
        cd = int((rule.notify or {}).get("cooldown_minutes", 30)) * 60
        buckets[(rule.id, x.location_id, int(x.occurred_at.timestamp() // max(cd, 60)))].append(x)
    made = 0
    for (rule_id, loc_id, bucket), xs in buckets.items():
        rule = rules[rule_id]
        loc = db.get(Location, loc_id)
        title = f"{rule.name} - {loc.name}"
        body = f"{len(xs)} new exception(s) awaiting review. Most recent: {xs[-1].public_id}."
        for u in _recipients(db, org_id, loc_id, "exceptions.view"):
            if upsert_notification(db, org_id=org_id, user_id=u.id, kind="exception", title=title, body=body,
                                   link=f"/exceptions?rule={rule.code}", dedupe_key=f"exc:{rule_id}:{loc_id}:{bucket}",
                                   severity=rule.severity):
                made += 1
    db.flush()
    return made


def notify_location(db: Session, *, org_id: int, location_id: int, kind: str, title: str, body: str, link: str | None,
                    dedupe_key: str, severity: str = "high", permission: str = "cameras.view") -> int:
    made = 0
    for u in _recipients(db, org_id, location_id, permission):
        if upsert_notification(db, org_id=org_id, user_id=u.id, kind=kind, title=title, body=body, link=link,
                               dedupe_key=dedupe_key, severity=severity):
            made += 1
    db.flush()
    return made


def escalate_unacknowledged(db: Session, *, older_than_minutes: int = 60) -> int:
    """Raise the escalation level of high-severity notifications nobody has acknowledged."""
    cutoff = utcnow() - timedelta(minutes=older_than_minutes)
    n = 0
    for note in db.scalars(select(Notification).where(Notification.acknowledged_at.is_(None),
                                                      Notification.severity.in_(["high", "critical"]),
                                                      Notification.created_at < cutoff,
                                                      Notification.escalation_level == 0)):
        note.escalation_level = 1
        n += 1
    db.flush()
    return n


def send_email(to: list[str], subject: str, body: str) -> bool:
    """Send email via SMTP configured with SV_SMTP_* env vars. Returns False (and logs) if not configured."""
    import os
    host = os.environ.get("SV_SMTP_HOST")
    if not host or not to:
        log.info("email not sent (SMTP not configured): %s", subject)
        return False
    msg = EmailMessage()
    msg["From"] = os.environ.get("SV_SMTP_FROM", "storevision@localhost")
    msg["To"] = ", ".join(to)
    msg["Subject"] = subject
    msg.set_content(body)
    with smtplib.SMTP(host, int(os.environ.get("SV_SMTP_PORT", "587")), timeout=15) as s:
        if os.environ.get("SV_SMTP_STARTTLS", "true").lower() == "true":
            s.starttls()
        if os.environ.get("SV_SMTP_USER"):
            s.login(os.environ["SV_SMTP_USER"], os.environ.get("SV_SMTP_PASSWORD", ""))
        s.send_message(msg)
    return True
