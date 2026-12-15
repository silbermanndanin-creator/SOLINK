"""Investigation case management API: cases, linked evidence, notes, assignment, findings.

Cases are scoped to one location; evidence must belong to the same location. Evidence is never deleted from a
case (removal is recorded) and notes are append-only, so the case history doubles as a chain of custody.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import Scope, require, resolve_location_ids
from app.api.serializers import exception_out, iso, tx_summary
from app.core.db import get_db
from app.core.money import MoneyParseError, format_aud, parse_money_to_cents
from app.core.timeutil import utcnow
from app.models import (AuditLog, Camera, EvidenceExport, EvidenceShareLink, ExceptionEvent, ExceptionRule, Investigation,
                        InvestigationEvidence, InvestigationNote, Location, Register, SavedClip, Transaction, User,
                        UserLocationAccess)
from app.services import investigations as svc
from app.services.audit import audit
from app.services.notifications import upsert_notification

router = APIRouter(prefix="/api/investigations", tags=["investigations"])


def get_case(db: Session, scope: Scope, inv_id: int) -> Investigation:
    inv = db.get(Investigation, inv_id)
    scope.check_object(inv)
    return inv


def _names(db: Session, ids) -> dict[int, str]:
    ids = {i for i in ids if i}
    if not ids:
        return {}
    return {u.id: u.full_name for u in db.scalars(select(User).where(User.id.in_(ids)))}


def case_out(db: Session, inv: Investigation, *, counts: dict | None = None) -> dict:
    loc = db.get(Location, inv.location_id)
    names = _names(db, [inv.assigned_to, inv.created_by, inv.resolved_by])
    return {"id": inv.id, "reference": inv.reference, "title": inv.title, "description": inv.description,
            "status": inv.status, "priority": inv.priority, "location_id": inv.location_id,
            "location_name": loc.name if loc else None, "timezone": loc.timezone if loc else None,
            "assigned_to": inv.assigned_to, "assigned_to_name": names.get(inv.assigned_to),
            "created_by": inv.created_by, "created_by_name": names.get(inv.created_by),
            "finding": inv.finding, "finding_summary": inv.finding_summary,
            "substantiated_loss_cents": inv.substantiated_loss_cents,
            "substantiated_loss_display": format_aud(inv.substantiated_loss_cents) if inv.substantiated_loss_cents is not None else None,
            "resolved_by_name": names.get(inv.resolved_by), "resolved_at": iso(inv.resolved_at),
            "created_at": iso(inv.created_at), "updated_at": iso(inv.updated_at or inv.created_at),
            "is_demo": inv.is_demo, **({"counts": counts} if counts is not None else {})}


def _counts(db: Session, ids: list[int]) -> dict[int, dict]:
    out = {i: {"transaction": 0, "exception": 0, "clip": 0, "notes": 0} for i in ids}
    if not ids:
        return out
    for inv_id, kind, n in db.execute(select(InvestigationEvidence.investigation_id, InvestigationEvidence.evidence_type,
                                             func.count()).where(InvestigationEvidence.investigation_id.in_(ids),
                                                                 InvestigationEvidence.removed_at.is_(None))
                                      .group_by(InvestigationEvidence.investigation_id, InvestigationEvidence.evidence_type)):
        if kind in out[inv_id]:
            out[inv_id][kind] = n
    for inv_id, n in db.execute(select(InvestigationNote.investigation_id, func.count())
                                .where(InvestigationNote.investigation_id.in_(ids)).group_by(InvestigationNote.investigation_id)):
        out[inv_id]["notes"] = n
    return out


@router.get("")
def list_cases(status: str | None = None, location_id: int | None = None, assigned_to_me: bool = False,
               q: str | None = Query(default=None, max_length=100), transaction_id: int | None = None,
               exception_id: int | None = None, page: int = Query(1, ge=1), page_size: int = Query(50, le=200),
               scope: Scope = Depends(require("investigations.view")), db: Session = Depends(get_db)):
    locs = resolve_location_ids(scope, db, location_id)
    query = select(Investigation).where(Investigation.organisation_id == scope.org_id, Investigation.location_id.in_(locs))
    if status:
        wanted = [s for s in status.split(",") if s in svc.STATUSES]
        query = query.where(Investigation.status.in_(wanted))
    if assigned_to_me:
        query = query.where(Investigation.assigned_to == scope.user.id)
    if q:
        like = f"%{q.strip()}%"
        query = query.where(or_(Investigation.reference.ilike(like), Investigation.title.ilike(like)))
    for col, val in ((InvestigationEvidence.transaction_id, transaction_id), (InvestigationEvidence.exception_id, exception_id)):
        if val is not None:
            query = query.where(Investigation.id.in_(select(InvestigationEvidence.investigation_id)
                                                     .where(col == val, InvestigationEvidence.removed_at.is_(None))))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = list(db.scalars(query.order_by(Investigation.created_at.desc(), Investigation.id.desc())
                           .offset((page - 1) * page_size).limit(page_size)))
    counts = _counts(db, [r.id for r in rows])
    by_status = dict(db.execute(select(Investigation.status, func.count()).where(
        Investigation.organisation_id == scope.org_id, Investigation.location_id.in_(locs)).group_by(Investigation.status)).all())
    return {"items": [case_out(db, r, counts=counts[r.id]) for r in rows], "total": total, "page": page,
            "page_size": page_size, "by_status": by_status}


@router.get("/assignees")
def assignees(location_id: int, scope: Scope = Depends(require("investigations.view")), db: Session = Depends(get_db)):
    loc = db.get(Location, location_id)
    scope.check_object(loc, location_attr="id")
    return [{"id": u.id, "name": u.full_name, "email": u.email} for u in _eligible_users(db, scope.org_id, location_id)]


def _eligible_users(db: Session, org_id: int, location_id: int) -> list[User]:
    out = []
    for u in db.scalars(select(User).where(User.organisation_id == org_id, User.is_active.is_(True)).order_by(User.full_name)):
        if "investigations.view" not in u.permission_codes:
            continue
        if not u.all_locations and not db.scalar(select(UserLocationAccess).where(
                UserLocationAccess.user_id == u.id, UserLocationAccess.location_id == location_id)):
            continue
        out.append(u)
    return out


def _check_assignee(db: Session, scope: Scope, inv: Investigation, user_id: int | None) -> None:
    if user_id is None:
        return
    if user_id not in {u.id for u in _eligible_users(db, scope.org_id, inv.location_id)}:
        raise HTTPException(422, "assignee must be an active user who can view investigations at this location")


def _notify_assignee(db: Session, inv: Investigation, actor_id: int) -> None:
    if inv.assigned_to and inv.assigned_to != actor_id:
        upsert_notification(db, org_id=inv.organisation_id, user_id=inv.assigned_to, kind="investigation",
                            title=f"Investigation {inv.reference} assigned to you", body=inv.title,
                            link=f"/investigations?id={inv.id}", dedupe_key=f"inv-assign:{inv.id}:{inv.assigned_to}:{utcnow():%Y%m%d%H%M}",
                            severity="medium")


class EvidenceRef(BaseModel):
    type: str = Field(pattern="^(transaction|exception|clip)$")
    id: int
    notes: str | None = Field(default=None, max_length=2000)


class CaseIn(BaseModel):
    location_id: int
    title: str = Field(min_length=3, max_length=200)
    description: str | None = Field(default=None, max_length=10000)
    priority: str = Field(default="medium", pattern="^(low|medium|high)$")
    assigned_to: int | None = None
    evidence: list[EvidenceRef] = Field(default_factory=list, max_length=200)


@router.post("", status_code=201)
def create_case(body: CaseIn, scope: Scope = Depends(require("investigations.manage")), db: Session = Depends(get_db)):
    loc = db.get(Location, body.location_id)
    scope.check_object(loc, location_attr="id")
    inv = Investigation(organisation_id=scope.org_id, location_id=loc.id, reference=f"PENDING-{utcnow().timestamp()}",
                        title=body.title.strip(), description=body.description, priority=body.priority, status="open",
                        created_by=scope.user.id, updated_at=utcnow(), is_demo=loc.is_demo)
    _check_assignee(db, scope, inv, body.assigned_to)
    inv.assigned_to = body.assigned_to
    db.add(inv)
    db.flush()
    svc.assign_reference(inv)
    audit(db, action="investigation.created", org_id=scope.org_id, user_id=scope.user.id, entity_type="investigation",
          entity_id=inv.id, ip=scope.ip, details={"reference": inv.reference, "location_id": loc.id})
    for ref in body.evidence:
        _add_evidence(db, scope, inv, ref)
    _notify_assignee(db, inv, scope.user.id)
    svc.refresh_holds(db, scope.org_id)
    db.commit()
    return case_out(db, inv)


class CasePatch(BaseModel):
    title: str | None = Field(default=None, min_length=3, max_length=200)
    description: str | None = Field(default=None, max_length=10000)
    priority: str | None = Field(default=None, pattern="^(low|medium|high)$")
    assigned_to: int | None = None
    unassign: bool = False


def _editable(inv: Investigation) -> None:
    if inv.status == "closed":
        raise HTTPException(409, "the investigation is closed; reopen it to make changes")


@router.patch("/{inv_id}")
def patch_case(inv_id: int, body: CasePatch, scope: Scope = Depends(require("investigations.manage")),
               db: Session = Depends(get_db)):
    inv = get_case(db, scope, inv_id)
    _editable(inv)
    changes = {}
    for f in ("title", "description", "priority"):
        v = getattr(body, f)
        if v is not None and v != getattr(inv, f):
            changes[f] = {"from": getattr(inv, f), "to": v}
            setattr(inv, f, v)
    if body.unassign and inv.assigned_to is not None:
        changes["assigned_to"] = {"from": inv.assigned_to, "to": None}
        inv.assigned_to = None
    elif body.assigned_to is not None and body.assigned_to != inv.assigned_to:
        _check_assignee(db, scope, inv, body.assigned_to)
        changes["assigned_to"] = {"from": inv.assigned_to, "to": body.assigned_to}
        inv.assigned_to = body.assigned_to
        _notify_assignee(db, inv, scope.user.id)
    if changes:
        inv.updated_at = utcnow()
        audit(db, action="investigation.updated", org_id=scope.org_id, user_id=scope.user.id, entity_type="investigation",
              entity_id=inv.id, ip=scope.ip, details={k: v if k != "description" else "changed" for k, v in changes.items()})
    db.commit()
    return case_out(db, inv)


class StatusIn(BaseModel):
    status: str
    note: str | None = Field(default=None, max_length=5000)
    finding: str | None = None
    finding_summary: str | None = Field(default=None, max_length=10000)
    substantiated_loss: str | None = None  # dollars; only with an adverse finding


@router.post("/{inv_id}/status")
def change_status(inv_id: int, body: StatusIn, scope: Scope = Depends(require("investigations.manage")),
                  db: Session = Depends(get_db)):
    inv = get_case(db, scope, inv_id)
    if body.status not in svc.STATUSES:
        raise HTTPException(422, f"status must be one of {svc.STATUSES}")
    if body.status == inv.status:
        raise HTTPException(409, f"investigation is already {inv.status}")
    if body.status not in svc.TRANSITIONS[inv.status]:
        raise HTTPException(409, f"cannot move from {inv.status} to {body.status}")
    reopening = inv.status in ("resolved", "closed") and body.status in ("open", "in_review")
    if reopening and (not body.note or len(body.note.strip()) < 10):
        raise HTTPException(422, "reopening a case requires a reason (min 10 characters)")
    prev = inv.status
    details: dict = {"from": prev, "to": body.status}
    if body.status == "resolved":
        if body.finding not in svc.FINDINGS:
            raise HTTPException(422, f"finding must be one of {svc.FINDINGS}")
        if not body.finding_summary or len(body.finding_summary.strip()) < 10:
            raise HTTPException(422, "resolving a case requires a written summary of the finding (min 10 characters)")
        loss = None
        if body.finding in svc.ADVERSE_FINDINGS:
            scope.require("exceptions.finalize")
        if body.substantiated_loss not in (None, ""):
            if body.finding not in svc.ADVERSE_FINDINGS:
                raise HTTPException(422, "a substantiated loss can only be recorded with a substantiated policy breach")
            try:
                loss = parse_money_to_cents(body.substantiated_loss)
            except MoneyParseError as exc:
                raise HTTPException(422, str(exc)) from exc
            if loss is None or loss < 0:
                raise HTTPException(422, "substantiated loss must be a positive amount")
        inv.finding, inv.finding_summary, inv.substantiated_loss_cents = body.finding, body.finding_summary.strip(), loss
        inv.resolved_at, inv.resolved_by = utcnow(), scope.user.id
        details.update(finding=body.finding, substantiated_loss_cents=loss)
    elif reopening:
        details["reason"] = body.note
    inv.status = body.status
    inv.updated_at = utcnow()
    if body.note:
        db.add(InvestigationNote(investigation_id=inv.id, author_id=scope.user.id,
                                 body=f"[Status {prev} → {body.status}] {body.note.strip()}"))
    audit(db, action="investigation.status_changed", org_id=scope.org_id, user_id=scope.user.id,
          entity_type="investigation", entity_id=inv.id, ip=scope.ip, details=details)
    holds = svc.refresh_holds(db, scope.org_id)
    db.commit()
    return {**case_out(db, inv), "holds": holds}


def _add_evidence(db: Session, scope: Scope, inv: Investigation, ref: EvidenceRef) -> InvestigationEvidence:
    """Validate and link one item. Items must be in the same organisation and location as the case (404 otherwise)."""
    if ref.type == "transaction":
        obj = db.get(Transaction, ref.id)
        scope.check_object(obj)
        loc_id = obj.location_id
    elif ref.type == "exception":
        obj = db.get(ExceptionEvent, ref.id)
        scope.check_object(obj)
        loc_id = obj.location_id
    else:
        obj = db.get(SavedClip, ref.id)
        scope.check_object(obj, location_attr=None)
        cam = db.get(Camera, obj.camera_id)
        scope.check_object(cam)
        loc_id = cam.location_id
        if obj.status != "ready":
            raise HTTPException(409, f"clip {obj.id} is not available (status {obj.status})")
    if loc_id != inv.location_id:
        raise HTTPException(422, "evidence must come from the investigation's location")
    if svc.find_active(db, inv.id, ref.type, ref.id):
        raise HTTPException(409, f"{ref.type} {ref.id} is already linked to this investigation")
    ev = InvestigationEvidence(investigation_id=inv.id, evidence_type=ref.type, notes=ref.notes, added_by=scope.user.id,
                               **{f"{ref.type}_id": ref.id})
    db.add(ev)
    db.flush()
    if ref.type == "exception":
        svc.mark_exception_under_investigation(db, obj, inv, scope.user.id)
    audit(db, action="investigation.evidence_added", org_id=scope.org_id, user_id=scope.user.id,
          entity_type="investigation", entity_id=inv.id, ip=scope.ip,
          details={"evidence_id": ev.id, "type": ref.type, "target_id": ref.id,
                   **({"sha256": obj.sha256} if ref.type == "clip" else {})})
    inv.updated_at = utcnow()
    return ev


@router.post("/{inv_id}/evidence", status_code=201)
def add_evidence(inv_id: int, body: list[EvidenceRef] | EvidenceRef, scope: Scope = Depends(require("investigations.manage")),
                 db: Session = Depends(get_db)):
    inv = get_case(db, scope, inv_id)
    _editable(inv)
    refs = body if isinstance(body, list) else [body]
    if not 1 <= len(refs) <= 200:
        raise HTTPException(422, "between 1 and 200 items")
    added = [_add_evidence(db, scope, inv, r).id for r in refs]
    holds = svc.refresh_holds(db, scope.org_id)
    db.commit()
    return {"added": added, "holds": holds}


class RemoveIn(BaseModel):
    reason: str = Field(min_length=10, max_length=2000)


@router.post("/{inv_id}/evidence/{ev_id}/remove")
def remove_evidence(inv_id: int, ev_id: int, body: RemoveIn, scope: Scope = Depends(require("investigations.manage")),
                    db: Session = Depends(get_db)):
    inv = get_case(db, scope, inv_id)
    _editable(inv)
    ev = db.get(InvestigationEvidence, ev_id)
    if ev is None or ev.investigation_id != inv.id or ev.removed_at is not None:
        raise HTTPException(404, "not found")
    ev.removed_at, ev.removed_by, ev.removal_reason = utcnow(), scope.user.id, body.reason.strip()
    inv.updated_at = utcnow()
    audit(db, action="investigation.evidence_removed", org_id=scope.org_id, user_id=scope.user.id,
          entity_type="investigation", entity_id=inv.id, ip=scope.ip,
          details={"evidence_id": ev.id, "type": ev.evidence_type, "reason": body.reason.strip()})
    holds = svc.refresh_holds(db, scope.org_id)
    db.commit()
    return {"ok": True, "holds": holds}


class NoteIn(BaseModel):
    body: str = Field(min_length=1, max_length=10000)


@router.post("/{inv_id}/notes", status_code=201)
def add_note(inv_id: int, body: NoteIn, scope: Scope = Depends(require("investigations.manage")),
             db: Session = Depends(get_db)):
    inv = get_case(db, scope, inv_id)
    _editable(inv)
    n = InvestigationNote(investigation_id=inv.id, author_id=scope.user.id, body=body.body.strip())
    db.add(n)
    inv.updated_at = utcnow()
    db.flush()
    audit(db, action="investigation.note_added", org_id=scope.org_id, user_id=scope.user.id, entity_type="investigation",
          entity_id=inv.id, ip=scope.ip, details={"note_id": n.id})
    db.commit()
    return {"id": n.id, "body": n.body, "author_id": n.author_id, "created_at": iso(n.created_at)}


def evidence_out(db: Session, scope: Scope, ev: InvestigationEvidence, names: dict[int, str]) -> dict:
    out = {"id": ev.id, "type": ev.evidence_type, "notes": ev.notes, "added_by_name": names.get(ev.added_by),
           "added_at": iso(ev.added_at), "removed_at": iso(ev.removed_at), "removed_by_name": names.get(ev.removed_by),
           "removal_reason": ev.removal_reason, "target": None}
    if ev.evidence_type == "transaction" and ev.transaction_id:
        t = db.get(Transaction, ev.transaction_id)
        reg = db.get(Register, t.register_id) if t and t.register_id else None
        out["target"] = tx_summary(t, register_name=reg.name if reg else None) if t else None
    elif ev.evidence_type == "exception" and ev.exception_id:
        x = db.get(ExceptionEvent, ev.exception_id)
        if x:
            rule = db.get(ExceptionRule, x.rule_id)
            out["target"] = exception_out(x, rule_name=rule.name if rule else None)
    elif ev.evidence_type == "clip" and ev.clip_id:
        from app.api.media import clip_out
        c = db.get(SavedClip, ev.clip_id)
        out["target"] = clip_out(c, db.get(Camera, c.camera_id)) if c else None
    return out


@router.get("/{inv_id}")
def get_detail(inv_id: int, scope: Scope = Depends(require("investigations.view")), db: Session = Depends(get_db)):
    inv = get_case(db, scope, inv_id)
    evs = list(db.scalars(select(InvestigationEvidence).where(InvestigationEvidence.investigation_id == inv.id)
                          .order_by(InvestigationEvidence.added_at, InvestigationEvidence.id)))
    notes = list(db.scalars(select(InvestigationNote).where(InvestigationNote.investigation_id == inv.id)
                            .order_by(InvestigationNote.created_at, InvestigationNote.id)))
    exports = list(db.scalars(select(EvidenceExport).where(EvidenceExport.investigation_id == inv.id)
                              .order_by(EvidenceExport.created_at.desc())))
    history = list(db.scalars(select(AuditLog).where(AuditLog.organisation_id == scope.org_id,
                                                     AuditLog.entity_type == "investigation",
                                                     AuditLog.entity_id == str(inv.id)).order_by(AuditLog.created_at, AuditLog.id)))
    names = _names(db, [e.added_by for e in evs] + [e.removed_by for e in evs] + [n.author_id for n in notes]
                   + [x.created_by for x in exports] + [h.user_id for h in history])
    from app.api.evidence import export_out
    audit(db, action="investigation.viewed", org_id=scope.org_id, user_id=scope.user.id, entity_type="investigation",
          entity_id=inv.id, ip=scope.ip)
    db.commit()
    return {"investigation": case_out(db, inv),
            "evidence": [evidence_out(db, scope, e, names) for e in evs],
            "notes": [{"id": n.id, "body": n.body, "author_name": names.get(n.author_id), "created_at": iso(n.created_at)}
                      for n in notes],
            "exports": [export_out(db, x, names) for x in exports],
            "history": [{"action": h.action, "user_name": names.get(h.user_id), "at": iso(h.created_at),
                         "details": h.details} for h in history if h.action != "investigation.viewed"],
            "can_finalize": scope.can("exceptions.finalize"), "findings": list(svc.FINDINGS),
            "transitions": sorted(svc.TRANSITIONS[inv.status])}
