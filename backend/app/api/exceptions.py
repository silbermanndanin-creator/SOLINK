from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import asc, desc, func, select
from sqlalchemy.orm import Session

from app.api.deps import Scope, require, resolve_location_ids
from app.api.serializers import event_out, exception_out, iso, tx_summary
from app.core.db import get_db
from app.core.money import MoneyParseError, parse_money_to_cents
from app.core.timeutil import local_day_bounds_utc, utcnow
from app.models import (ExceptionEvent, ExceptionReview, ExceptionRule, Location, Organisation, Register, Transaction,
                        TransactionEvent)
from app.models.exceptions import ADVERSE_STATUSES, EXCEPTION_STATUSES, SEVERITIES
from app.models.pos import POS_CAPABILITIES
from app.rules.engine import evaluate_range, org_capabilities, rule_availability
from app.rules.schema import CMPS, FIELDS, RuleDefinition
from app.services.audit import audit
from app.services.analytics import exception_rates
from app.services.playback import resolve_for_event

router = APIRouter(prefix="/api", tags=["exceptions"])


def _range(db, scope, location_id, date_from, date_to):
    tz = db.get(Location, location_id).timezone if location_id else db.get(Organisation, scope.org_id).timezone
    start = local_day_bounds_utc(date_from, tz)[0] if date_from else None
    end = local_day_bounds_utc(date_to, tz)[1] if date_to else None
    return start, end


@router.get("/exceptions")
def list_exceptions(location_id: int | None = None, register_id: int | None = None, rule: str | None = None,
                    status: str | None = None, severity: str | None = None, operator: str | None = None,
                    date_from: date | None = None, date_to: date | None = None, q: str | None = None,
                    sort: str = "time", direction: str = "desc", page: int = Query(1, ge=1),
                    page_size: int = Query(50, ge=1, le=200),
                    scope: Scope = Depends(require("exceptions.view")), db: Session = Depends(get_db)):
    loc_ids = resolve_location_ids(scope, db, location_id)
    conds = [ExceptionEvent.organisation_id == scope.org_id, ExceptionEvent.location_id.in_(loc_ids)]
    start, end = _range(db, scope, location_id, date_from, date_to)
    if start:
        conds.append(ExceptionEvent.occurred_at >= start)
    if end:
        conds.append(ExceptionEvent.occurred_at < end)
    if register_id:
        conds.append(ExceptionEvent.register_id == register_id)
    if rule:
        conds.append(ExceptionEvent.rule_code.in_(rule.split(",")))
    if status:
        conds.append(ExceptionEvent.status.in_(status.split(",")))
    if severity:
        conds.append(ExceptionEvent.severity.in_(severity.split(",")))
    if operator:
        conds.append(ExceptionEvent.operator_ref == operator)
    if q:
        conds.append(ExceptionEvent.public_id.ilike(f"%{q}%"))
    col = {"time": ExceptionEvent.occurred_at, "score": ExceptionEvent.score, "amount": ExceptionEvent.amount_cents,
           "severity": ExceptionEvent.severity, "status": ExceptionEvent.status}.get(sort, ExceptionEvent.occurred_at)
    total, value = db.execute(select(func.count(ExceptionEvent.id), func.coalesce(func.sum(func.abs(ExceptionEvent.amount_cents)), 0))
                              .where(*conds)).one()
    by_status = dict(db.execute(select(ExceptionEvent.status, func.count()).where(*conds).group_by(ExceptionEvent.status)).all())
    rows = list(db.scalars(select(ExceptionEvent).where(*conds).order_by(desc(col) if direction == "desc" else asc(col),
                                                                         desc(ExceptionEvent.id))
                           .offset((page - 1) * page_size).limit(page_size)))
    rules = {r.id: r.name for r in db.scalars(select(ExceptionRule).where(ExceptionRule.organisation_id == scope.org_id))}
    regs = {r.id: r.name for r in db.scalars(select(Register).where(Register.organisation_id == scope.org_id))}
    locs = {l.id: l.name for l in db.scalars(select(Location).where(Location.organisation_id == scope.org_id))}
    txids = [x.transaction_id for x in rows if x.transaction_id]
    exts = dict(db.execute(select(Transaction.id, Transaction.external_id).where(Transaction.id.in_(txids))).all()) if txids else {}
    return {"items": [exception_out(x, rule_name=rules.get(x.rule_id), register_name=regs.get(x.register_id),
                                    location_name=locs.get(x.location_id),
                                    transaction_external_id=exts.get(x.transaction_id)) for x in rows],
            "total": int(total), "flagged_value_cents": int(value), "by_status": by_status, "page": page,
            "page_size": page_size,
            "note": "Exceptions are flags for review. Flagged value is not a loss."}


@router.get("/exceptions/rates")
def rates(group_by: str = Query("register", pattern="^(register|operator)$"), location_id: int | None = None,
          date_from: date | None = None, date_to: date | None = None,
          scope: Scope = Depends(require("exceptions.view")), db: Session = Depends(get_db)):
    loc_ids = resolve_location_ids(scope, db, location_id)
    start, end = _range(db, scope, location_id, date_from or (utcnow().date() - timedelta(days=30)), date_to or utcnow().date())
    return {"group_by": group_by, "items": exception_rates(db, scope.org_id, loc_ids, start, end, group_by),
            "note": "Rates are exceptions per 100 completed transactions. Low-volume groups are flagged because "
                    "small samples are unreliable. Rates describe exception frequency, not individual conduct."}


def _get_exc(db, scope, exc_id: int) -> ExceptionEvent:
    x = db.get(ExceptionEvent, exc_id)
    scope.check_object(x)
    return x


@router.get("/exceptions/{exc_id}")
def get_exception(exc_id: int, scope: Scope = Depends(require("exceptions.view")), db: Session = Depends(get_db)):
    x = _get_exc(db, scope, exc_id)
    rule = db.get(ExceptionRule, x.rule_id)
    reg = db.get(Register, x.register_id) if x.register_id else None
    tx = db.get(Transaction, x.transaction_id) if x.transaction_id else None
    ev = db.get(TransactionEvent, x.transaction_event_id) if x.transaction_event_id else None
    reviews = list(db.scalars(select(ExceptionReview).where(ExceptionReview.exception_id == x.id).order_by(ExceptionReview.created_at)))
    video = None
    if ev is not None:
        video = resolve_for_event(db, register_id=ev.register_id, source_time=ev.source_event_time,
                                  time_ambiguous=ev.time_ambiguous, ingested_at=ev.ingested_at)
    elif x.register_id:
        src = x.occurred_at
        if (rule.definition or {}).get("source") == "video_drawer" and reg is not None:
            src -= timedelta(seconds=reg.clock_offset_seconds)  # drawer openings are stored on the corrected clock
        video = resolve_for_event(db, register_id=x.register_id, source_time=src)
    return {"exception": exception_out(x, rule_name=rule.name, register_name=reg.name if reg else None,
                                       transaction_external_id=tx.external_id if tx else None),
            "rule": {"id": rule.id, "code": rule.code, "name": rule.name, "description": rule.description,
                     "definition": rule.definition, "version": rule.version},
            "transaction": tx_summary(tx) if tx else None, "event": event_out(ev) if ev else None,
            "reviews": [{"id": r.id, "user_id": r.user_id, "from_status": r.from_status, "to_status": r.to_status,
                         "note": r.note, "substantiated_loss_cents": r.substantiated_loss_cents,
                         "created_at": iso(r.created_at)} for r in reviews],
            "video": video}


class ReviewIn(BaseModel):
    status: str
    note: str | None = Field(default=None, max_length=5000)
    substantiated_loss: str | None = None  # dollars, only with an adverse finding


@router.post("/exceptions/{exc_id}/review")
def review_exception(exc_id: int, body: ReviewIn, scope: Scope = Depends(require("exceptions.review")),
                     db: Session = Depends(get_db)):
    x = _get_exc(db, scope, exc_id)
    if body.status not in EXCEPTION_STATUSES:
        raise HTTPException(422, f"status must be one of {EXCEPTION_STATUSES}")
    if body.status in ADVERSE_STATUSES:
        scope.require("exceptions.finalize")
        if not body.note or len(body.note.strip()) < 10:
            raise HTTPException(422, "an adverse finding requires a written justification (min 10 characters)")
    if body.status != "unreviewed" and body.status != "under_investigation" and not body.note:
        raise HTTPException(422, "a note is required when recording an outcome")
    loss = None
    if body.substantiated_loss not in (None, ""):
        if body.status not in ADVERSE_STATUSES:
            raise HTTPException(422, "a substantiated loss can only be recorded with a substantiated policy breach")
        try:
            loss = parse_money_to_cents(body.substantiated_loss)
        except MoneyParseError as exc:
            raise HTTPException(422, str(exc)) from exc
        if loss is None or loss < 0:
            raise HTTPException(422, "substantiated loss must be a positive amount")
    prev = x.status
    db.add(ExceptionReview(exception_id=x.id, user_id=scope.user.id, from_status=prev, to_status=body.status,
                           note=body.note, substantiated_loss_cents=loss))
    x.status = body.status
    x.substantiated_loss_cents = loss if body.status in ADVERSE_STATUSES else None
    x.reviewed_by, x.reviewed_at = scope.user.id, utcnow()
    audit(db, action="exception.reviewed", org_id=scope.org_id, user_id=scope.user.id, entity_type="exception",
          entity_id=x.public_id, ip=scope.ip, details={"from": prev, "to": body.status})
    db.commit()
    return {"ok": True, "status": x.status}


# ------------------------------------------------------------------ rules
def _rule_out(r: ExceptionRule, caps: set[str], counts: dict) -> dict:
    ok, missing = rule_availability(r, caps)
    return {"id": r.id, "code": r.code, "name": r.name, "description": r.description, "is_builtin": r.is_builtin,
            "definition": r.definition, "severity": r.severity, "enabled": r.enabled, "notify": r.notify,
            "version": r.version, "available": ok, "missing_capabilities": missing,
            "missing_capability_labels": [POS_CAPABILITIES[m] for m in missing],
            "exception_count_30d": counts.get(r.id, 0), "updated_at": iso(r.updated_at)}


@router.get("/rules")
def list_rules(scope: Scope = Depends(require("exceptions.view")), db: Session = Depends(get_db)):
    caps = org_capabilities(db, scope.org_id)
    since = utcnow() - timedelta(days=30)
    counts = dict(db.execute(select(ExceptionEvent.rule_id, func.count()).where(
        ExceptionEvent.organisation_id == scope.org_id, ExceptionEvent.occurred_at >= since).group_by(ExceptionEvent.rule_id)).all())
    rules = db.scalars(select(ExceptionRule).where(ExceptionRule.organisation_id == scope.org_id).order_by(ExceptionRule.code))
    return {"capabilities": sorted(caps), "items": [_rule_out(r, caps, counts) for r in rules]}


@router.get("/rules/schema")
def rules_schema(scope: Scope = Depends(require("exceptions.view"))):
    from app.pos.canonical import EVENT_TYPES
    return {"fields": FIELDS, "comparators": CMPS, "event_types": EVENT_TYPES, "severities": SEVERITIES,
            "capabilities": POS_CAPABILITIES, "group_by": ["operator_ref", "register_id", "location_id"]}


class RuleIn(BaseModel):
    code: str | None = Field(default=None, pattern=r"^[A-Z0-9_]{3,60}$")
    name: str = Field(min_length=3, max_length=200)
    description: str = ""
    severity: str = "medium"
    enabled: bool = True
    definition: dict
    notify: dict = Field(default_factory=lambda: {"in_app": True, "email": False, "cooldown_minutes": 30})


def _validate_def(d: dict) -> dict:
    try:
        return RuleDefinition.model_validate(d).model_dump(exclude_none=True)
    except ValidationError as exc:
        raise HTTPException(422, f"invalid rule definition: {exc.errors()[0]['msg']} at {exc.errors()[0]['loc']}") from exc


@router.post("/rules", status_code=201)
def create_rule(body: RuleIn, scope: Scope = Depends(require("rules.manage")), db: Session = Depends(get_db)):
    if body.severity not in SEVERITIES:
        raise HTTPException(422, "invalid severity")
    code = body.code or ("CUSTOM_" + "".join(ch for ch in body.name.upper().replace(" ", "_") if ch.isalnum() or ch == "_")[:40])
    if db.scalar(select(ExceptionRule.id).where(ExceptionRule.organisation_id == scope.org_id, ExceptionRule.code == code)):
        raise HTTPException(409, "rule code already exists")
    r = ExceptionRule(organisation_id=scope.org_id, code=code, name=body.name, description=body.description,
                      severity=body.severity, enabled=body.enabled, definition=_validate_def(body.definition),
                      notify=body.notify, is_builtin=False, created_by=scope.user.id)
    db.add(r)
    audit(db, action="rule.created", org_id=scope.org_id, user_id=scope.user.id, entity_type="rule", entity_id=code, ip=scope.ip)
    db.commit()
    return _rule_out(r, org_capabilities(db, scope.org_id), {})


class RulePatch(BaseModel):
    name: str | None = None
    description: str | None = None
    severity: str | None = None
    enabled: bool | None = None
    definition: dict | None = None
    notify: dict | None = None


@router.patch("/rules/{rule_id}")
def update_rule(rule_id: int, body: RulePatch, scope: Scope = Depends(require("rules.manage")), db: Session = Depends(get_db)):
    r = db.get(ExceptionRule, rule_id)
    scope.check_object(r, location_attr="")
    if body.severity is not None and body.severity not in SEVERITIES:
        raise HTTPException(422, "invalid severity")
    changes = body.model_dump(exclude_none=True)
    if "definition" in changes:
        changes["definition"] = _validate_def(changes["definition"])
        r.version += 1  # existing exceptions keep the version they were raised under (via dedupe key/rule history)
    for k, v in changes.items():
        setattr(r, k, v)
    r.updated_at = utcnow()
    audit(db, action="rule.updated", org_id=scope.org_id, user_id=scope.user.id, entity_type="rule", entity_id=r.code,
          ip=scope.ip, details={"fields": sorted(changes)})
    db.commit()
    return _rule_out(r, org_capabilities(db, scope.org_id), {})


class EvalIn(BaseModel):
    date_from: date
    date_to: date
    rule_ids: list[int] | None = None
    definition: dict | None = None  # dry-run an unsaved definition
    severity: str = "medium"


@router.post("/rules/test")
def test_rule(body: EvalIn, scope: Scope = Depends(require("rules.manage")), db: Session = Depends(get_db)):
    """Dry-run: how many exceptions would a definition raise over a period? Nothing is saved."""
    if body.definition is None:
        raise HTTPException(422, "definition required")
    tz = db.get(Organisation, scope.org_id).timezone
    start, end = local_day_bounds_utc(body.date_from, tz)[0], local_day_bounds_utc(body.date_to, tz)[1]
    if end - start > timedelta(days=92):
        raise HTTPException(422, "dry-run limited to 92 days")
    tmp = ExceptionRule(id=-1, organisation_id=scope.org_id, code="DRY_RUN", name="Dry run", description="",
                        definition=_validate_def(body.definition), severity=body.severity, enabled=True, notify={})
    cands = evaluate_range(db, scope.org_id, start, end, dry_run_rule=tmp)
    cands = [c for c in cands if scope.can_access_location(c.location_id)]
    return {"matches": len(cands), "sample": [{"occurred_at": iso(c.occurred_at), "explanation": c.explanation,
                                                "score": c.score} for c in cands[:20]]}


@router.post("/rules/evaluate")
def reevaluate(body: EvalIn, scope: Scope = Depends(require("rules.manage")), db: Session = Depends(get_db)):
    tz = db.get(Organisation, scope.org_id).timezone
    start, end = local_day_bounds_utc(body.date_from, tz)[0], local_day_bounds_utc(body.date_to, tz)[1]
    if end - start > timedelta(days=400):
        raise HTTPException(422, "re-evaluation limited to 400 days")
    created = evaluate_range(db, scope.org_id, start, end, rule_ids=body.rule_ids)
    audit(db, action="rules.evaluated", org_id=scope.org_id, user_id=scope.user.id, ip=scope.ip,
          details={"from": body.date_from.isoformat(), "to": body.date_to.isoformat(), "created": created})
    db.commit()
    return {"created": created}
