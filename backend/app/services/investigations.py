"""Investigation case management: evidence linking, retention holds and case findings.

An investigation collects POS records, exceptions and CCTV clips for human review. Nothing here decides guilt:
a finding is recorded by an authorised person with a written summary, and adverse findings need
`exceptions.finalize` (enforced in the API layer).
"""
from __future__ import annotations

from sqlalchemy import false, select, true, update
from sqlalchemy.orm import Session

from app.core.timeutil import utcnow
from app.models import (ExceptionEvent, ExceptionReview, Investigation, InvestigationEvidence, SavedClip, Transaction,
                        TransactionEvent, VideoSegment)
from app.services.playback import resolve_for_event

STATUSES = ("open", "in_review", "resolved", "closed")
PRIORITIES = ("low", "medium", "high")
# Case findings mirror exception review outcomes so reports can compare them.
FINDINGS = ("legitimate", "operational_error", "substantiated_policy_breach", "insufficient_evidence")
ADVERSE_FINDINGS = {"substantiated_policy_breach"}
# Allowed status changes. Re-opening needs a reason (enforced in the API).
TRANSITIONS = {
    "open": {"in_review", "resolved"},
    "in_review": {"open", "resolved"},
    "resolved": {"in_review", "closed"},
    "closed": {"in_review"},
}
HOLDING_STATUSES = ("open", "in_review", "resolved")  # evidence stays held until a case is closed


def assign_reference(inv: Investigation) -> None:
    """Human-readable, globally unique reference derived from the row id (call after flush)."""
    year = (inv.created_at or utcnow()).year
    inv.reference = f"INV-{year}-{inv.id:05d}"


def active_evidence(db: Session, inv_id: int) -> list[InvestigationEvidence]:
    return list(db.scalars(select(InvestigationEvidence).where(InvestigationEvidence.investigation_id == inv_id,
                                                               InvestigationEvidence.removed_at.is_(None))
                           .order_by(InvestigationEvidence.added_at, InvestigationEvidence.id)))


def find_active(db: Session, inv_id: int, kind: str, target_id: int) -> InvestigationEvidence | None:
    col = {"transaction": InvestigationEvidence.transaction_id, "exception": InvestigationEvidence.exception_id,
           "clip": InvestigationEvidence.clip_id}[kind]
    return db.scalar(select(InvestigationEvidence).where(InvestigationEvidence.investigation_id == inv_id,
                                                         InvestigationEvidence.evidence_type == kind, col == target_id,
                                                         InvestigationEvidence.removed_at.is_(None)))


def mark_exception_under_investigation(db: Session, exc: ExceptionEvent, inv: Investigation, user_id: int) -> bool:
    """An unreviewed exception linked to a case moves to `under_investigation` (recorded as a normal review)."""
    if exc.status != "unreviewed":
        return False
    db.add(ExceptionReview(exception_id=exc.id, user_id=user_id, from_status=exc.status, to_status="under_investigation",
                           note=f"Linked to investigation {inv.reference}"))
    exc.status = "under_investigation"
    exc.reviewed_by, exc.reviewed_at = user_id, utcnow()
    return True


def _segments_for_transaction(db: Session, tx_id: int) -> set[int]:
    ids: set[int] = set()
    for ev in db.scalars(select(TransactionEvent).where(TransactionEvent.transaction_id == tx_id)):
        if ev.register_id is None:
            continue
        res = resolve_for_event(db, register_id=ev.register_id, source_time=ev.source_event_time,
                                time_ambiguous=ev.time_ambiguous, ingested_at=ev.ingested_at)
        for cam in res.get("cameras", []):
            ids.update(s["id"] for s in cam.get("segments", []))
    return ids


def _segments_for_clip(db: Session, clip: SavedClip) -> set[int]:
    return set(db.scalars(select(VideoSegment.id).where(VideoSegment.camera_id == clip.camera_id,
                                                        VideoSegment.end_at > clip.start_at,
                                                        VideoSegment.start_at < clip.end_at)))


def held_items(db: Session, org_id: int) -> tuple[set[int], set[int]]:
    """Clips and recording segments that evidence in any not-yet-closed case of the organisation depends on."""
    clips: set[int] = set()
    segs: set[int] = set()
    rows = db.execute(select(InvestigationEvidence).join(Investigation, Investigation.id == InvestigationEvidence.investigation_id)
                      .where(Investigation.organisation_id == org_id, Investigation.status.in_(HOLDING_STATUSES),
                             InvestigationEvidence.removed_at.is_(None))).scalars()
    for ev in rows:
        if ev.evidence_type == "clip" and ev.clip_id:
            clip = db.get(SavedClip, ev.clip_id)
            if clip is None:
                continue
            clips.add(clip.id)
            if clip.derived_from_clip_id:  # keep the original a derivative was made from
                clips.add(clip.derived_from_clip_id)
            segs |= _segments_for_clip(db, clip)
        elif ev.evidence_type == "transaction" and ev.transaction_id:
            segs |= _segments_for_transaction(db, ev.transaction_id)
        elif ev.evidence_type == "exception" and ev.exception_id:
            exc = db.get(ExceptionEvent, ev.exception_id)
            if exc and exc.transaction_id:
                segs |= _segments_for_transaction(db, exc.transaction_id)
    return clips, segs


def refresh_holds(db: Session, org_id: int) -> dict:
    """Recompute retention holds for an organisation from its open cases. Holds on recording segments and clips
    are owned by investigations: anything no longer needed by a case is released (retention applies again)."""
    db.flush()  # sessions run with autoflush off: make pending status/evidence changes visible to the query
    clips, segs = held_items(db, org_id)
    db.execute(update(SavedClip).where(SavedClip.organisation_id == org_id, SavedClip.id.in_(clips) if clips else false())
               .values(retention_hold=True))
    released_clips = db.execute(update(SavedClip).where(SavedClip.organisation_id == org_id, SavedClip.retention_hold.is_(True),
                                                        SavedClip.id.not_in(clips) if clips else true())
                                .values(retention_hold=False)).rowcount
    db.execute(update(VideoSegment).where(VideoSegment.organisation_id == org_id, VideoSegment.id.in_(segs) if segs else false())
               .values(retention_hold=True))
    released_segs = db.execute(update(VideoSegment).where(VideoSegment.organisation_id == org_id,
                                                          VideoSegment.retention_hold.is_(True),
                                                          VideoSegment.id.not_in(segs) if segs else true())
                               .values(retention_hold=False)).rowcount
    return {"held_clips": len(clips), "held_segments": len(segs), "released_clips": released_clips,
            "released_segments": released_segs}


def transaction_of(db: Session, ev: InvestigationEvidence) -> Transaction | None:
    if ev.transaction_id:
        return db.get(Transaction, ev.transaction_id)
    if ev.exception_id:
        exc = db.get(ExceptionEvent, ev.exception_id)
        return db.get(Transaction, exc.transaction_id) if exc and exc.transaction_id else None
    return None
