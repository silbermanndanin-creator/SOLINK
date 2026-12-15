"""Evidence packages for an investigation: a zip of case records, POS data, camera details, clips, notes, a
chain-of-custody log and a manifest with SHA-256 of every file.

Original clips are copied byte for byte (their stored SHA-256 is verified first). Redacted clips are derivatives:
they live under video/redacted/ and the manifest names the original each was made from.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.money import format_aud
from app.core.timeutil import format_au, utcnow
from app.models import (AuditLog, Camera, EvidenceExport, ExceptionEvent, ExceptionReview, ExceptionRule, Investigation,
                        InvestigationNote, Location, Payment, Register, SavedClip, Transaction, TransactionEvent,
                        TransactionItem, User)
from app.services import investigations as svc

NOTICE = ("This package was exported from StoreVision for review. Exceptions and linked records are prompts for "
          "human review; their presence here is not a finding of wrongdoing. Only the case finding recorded by an "
          "authorised reviewer (case.json) states an outcome. Flagged transaction values are not losses.")


class IntegrityError(RuntimeError):
    """A stored file no longer matches the hash recorded when it was created."""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).isoformat() if dt else None


def _json(obj) -> bytes:
    return json.dumps(obj, indent=2, sort_keys=True, default=str).encode()


class _Pkg:
    """Collects files for the zip and their hashes."""

    def __init__(self, zf: zipfile.ZipFile):
        self.zf, self.files = zf, []

    def add_bytes(self, name: str, data: bytes, kind: str, **meta) -> None:
        self.zf.writestr(zipfile.ZipInfo(name, date_time=utcnow().timetuple()[:6]), data, compress_type=zipfile.ZIP_DEFLATED)
        self.files.append({"path": name, "kind": kind, "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), **meta})

    def add_file(self, name: str, path: Path, kind: str, **meta) -> None:
        self.zf.write(path, name, compress_type=zipfile.ZIP_STORED)  # video is already compressed
        self.files.append({"path": name, "kind": kind, "size_bytes": path.stat().st_size, "sha256": sha256_file(path), **meta})


def _tx_record(db: Session, t: Transaction, tz: str) -> dict:
    reg = db.get(Register, t.register_id) if t.register_id else None
    items = db.scalars(select(TransactionItem).where(TransactionItem.transaction_id == t.id).order_by(TransactionItem.line_no))
    pays = db.scalars(select(Payment).where(Payment.transaction_id == t.id))
    evs = db.scalars(select(TransactionEvent).where(TransactionEvent.transaction_id == t.id)
                     .order_by(TransactionEvent.normalized_event_time, TransactionEvent.id))
    return {
        "id": t.id, "external_id": t.external_id, "order_id": t.order_id,
        "register": {"id": reg.id, "code": reg.code, "name": reg.name, "clock_offset_seconds": reg.clock_offset_seconds} if reg else None,
        "operator_ref": t.operator_ref, "status": t.status, "transaction_type": t.transaction_type,
        "payment_method": t.payment_method, "currency": "AUD",
        "amounts_cents": {"gross": t.gross_cents, "net": t.net_cents, "gst": t.gst_cents, "discount": t.discount_cents,
                          "refund": t.refund_cents, "cash_received": t.cash_received_cents, "change_given": t.change_given_cents},
        "gross_display": format_aud(t.gross_cents) if t.gross_cents is not None else None,
        "started_at_utc": _iso(t.started_at), "completed_at_utc": _iso(t.completed_at),
        "items": [{"line_no": i.line_no, "product": i.product_name, "sku": i.sku, "quantity": str(i.quantity),
                   "line_total_cents": i.line_total_cents, "voided": i.is_voided, "void_reason": i.void_reason} for i in items],
        "payments": [{"method": p.method, "amount_cents": p.amount_cents, "tendered_cents": p.tendered_cents,
                      "change_cents": p.change_cents, "card_scheme": p.card_scheme} for p in pays],
        "events": [{"id": e.id, "type": e.event_type, "source_time_raw": e.source_event_time_raw,
                    "source_time_utc": _iso(e.source_event_time), "normalized_time_utc": _iso(e.normalized_event_time),
                    "ingested_at_utc": _iso(e.ingested_at), "local_time": format_au(e.source_event_time, tz),
                    "time_ambiguous": e.time_ambiguous, "amount_cents": e.amount_cents, "operator_ref": e.operator_ref,
                    "manager_ref": e.manager_ref, "reason": e.reason, "derived": bool((e.details or {}).get("derived")),
                    "raw_record_id": e.raw_record_id} for e in evs],
    }


def _exc_record(db: Session, x: ExceptionEvent, names: dict[int, str]) -> dict:
    rule = db.get(ExceptionRule, x.rule_id)
    reviews = db.scalars(select(ExceptionReview).where(ExceptionReview.exception_id == x.id).order_by(ExceptionReview.created_at))
    return {"public_id": x.public_id, "rule": {"code": x.rule_code, "name": rule.name if rule else None,
                                               "version": rule.version if rule else None},
            "occurred_at_utc": _iso(x.occurred_at), "transaction_id": x.transaction_id, "register_id": x.register_id,
            "operator_ref": x.operator_ref, "severity": x.severity, "score": x.score, "explanation": x.explanation,
            "data_completeness": x.data_completeness, "status": x.status,
            "flagged_amount_cents": x.amount_cents, "flagged_amount_note": "Flagged value, not a loss.",
            "review_history": [{"from": r.from_status, "to": r.to_status, "by": names.get(r.user_id, r.user_id),
                                "note": r.note, "substantiated_loss_cents": r.substantiated_loss_cents,
                                "at_utc": _iso(r.created_at)} for r in reviews]}


def build_package(db: Session, inv: Investigation, *, user: User, include_notes: bool = True,
                  clip_ids: list[int] | None = None, include_original_clips: bool = True,
                  purpose: str | None = None) -> EvidenceExport:
    s = get_settings()
    loc = db.get(Location, inv.location_id)
    tz = loc.timezone
    evidence = svc.active_evidence(db, inv.id)
    tx_ids: list[int] = []
    exc_ids: list[int] = []
    clips: list[SavedClip] = []
    for ev in evidence:
        if ev.evidence_type == "transaction" and ev.transaction_id and ev.transaction_id not in tx_ids:
            tx_ids.append(ev.transaction_id)
        elif ev.evidence_type == "exception" and ev.exception_id:
            exc_ids.append(ev.exception_id)
            x = db.get(ExceptionEvent, ev.exception_id)
            if x and x.transaction_id and x.transaction_id not in tx_ids:
                tx_ids.append(x.transaction_id)
        elif ev.evidence_type == "clip" and ev.clip_id and (clip_ids is None or ev.clip_id in clip_ids):
            c = db.get(SavedClip, ev.clip_id)
            if c:
                clips.append(c)
    withheld = [c for c in clips if not c.is_redacted and not include_original_clips]
    clips = [c for c in clips if c not in withheld]
    unavailable = [c for c in clips if c.status != "ready" or not c.file_path or not Path(c.file_path).exists()]
    clips = [c for c in clips if c not in unavailable]
    for c in clips:  # verify before packaging: never ship a file that changed since export
        if sha256_file(Path(c.file_path)) != c.sha256:
            raise IntegrityError(f"clip {c.id} no longer matches its recorded SHA-256")

    user_ids = {inv.assigned_to, inv.created_by, inv.resolved_by}
    notes = list(db.scalars(select(InvestigationNote).where(InvestigationNote.investigation_id == inv.id)
                            .order_by(InvestigationNote.created_at, InvestigationNote.id))) if include_notes else []
    user_ids |= {n.author_id for n in notes}
    exc_objs = [db.get(ExceptionEvent, i) for i in exc_ids]
    for x in exc_objs:
        user_ids |= set(db.scalars(select(ExceptionReview.user_id).where(ExceptionReview.exception_id == x.id)))
    custody = list(db.scalars(select(AuditLog).where(AuditLog.organisation_id == inv.organisation_id, or_(
        (AuditLog.entity_type == "investigation") & (AuditLog.entity_id == str(inv.id)),
        (AuditLog.entity_type == "saved_clip") & AuditLog.entity_id.in_([str(c.id) for c in clips] or ["-"]),
        (AuditLog.entity_type == "evidence_export") & AuditLog.entity_id.in_(
            [str(i) for i in db.scalars(select(EvidenceExport.id).where(EvidenceExport.investigation_id == inv.id))] or ["-"]),
    )).order_by(AuditLog.created_at, AuditLog.id)))
    user_ids |= {a.user_id for a in custody}
    names = {u.id: u.full_name for u in db.scalars(select(User).where(User.id.in_({i for i in user_ids if i})))}

    now = utcnow()
    out_dir = s.data_dir / "evidence" / str(inv.organisation_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    base = f"evidence-{inv.reference}-{now:%Y%m%dT%H%M%SZ}"
    zpath = out_dir / f"{base}.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        pkg = _Pkg(zf)
        case = {"reference": inv.reference, "title": inv.title, "description": inv.description, "status": inv.status,
                "priority": inv.priority, "location": {"name": loc.name, "code": loc.code, "timezone": tz},
                "assigned_to": names.get(inv.assigned_to), "created_by": names.get(inv.created_by),
                "created_at_utc": _iso(inv.created_at),
                "finding": {"outcome": inv.finding, "summary": inv.finding_summary,
                            "substantiated_loss_cents": inv.substantiated_loss_cents,
                            "recorded_by": names.get(inv.resolved_by), "recorded_at_utc": _iso(inv.resolved_at)}
                if inv.finding else None,
                "finding_note": None if inv.finding else "No finding has been recorded for this case."}
        pkg.add_bytes("case.json", _json(case), "case")
        txs = [_tx_record(db, db.get(Transaction, i), tz) for i in tx_ids]
        pkg.add_bytes("pos/transactions.json", _json(txs), "pos_records")
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["transaction_id", "order_id", "register", "operator_ref", "status", "payment_method",
                    "gross_cents", "gross_aud", "event_type", "event_source_time_raw", "event_source_time_utc",
                    "event_local_time", "event_amount_cents", "derived"])
        for t in txs:
            for e in t["events"] or [{}]:
                w.writerow([t["external_id"], t["order_id"], (t["register"] or {}).get("name"), t["operator_ref"], t["status"],
                            t["payment_method"], t["amounts_cents"]["gross"], t["gross_display"], e.get("type"),
                            e.get("source_time_raw"), e.get("source_time_utc"), e.get("local_time"), e.get("amount_cents"),
                            e.get("derived")])
        pkg.add_bytes("pos/transaction_events.csv", buf.getvalue().encode(), "pos_records")
        pkg.add_bytes("exceptions.json", _json([_exc_record(db, x, names) for x in exc_objs]), "exceptions")
        cam_ids = {c.camera_id for c in clips}
        cams = [db.get(Camera, i) for i in sorted(cam_ids)]
        pkg.add_bytes("cameras.json", _json([{"id": c.id, "name": c.name, "area": c.area, "location": loc.name,
                                              "manufacturer": c.manufacturer, "model": c.model,
                                              "audio": "recorded" if c.audio_enabled else "not recorded",
                                              "time_basis": "video relay receive time (UTC)"} for c in cams]), "cameras")
        for c in clips:
            folder = "video/redacted" if c.is_redacted else "video/original"
            meta = {"clip_id": c.id, "camera_id": c.camera_id, "start_utc": _iso(c.start_at), "end_utc": _iso(c.end_at),
                    "original": not c.is_redacted, "derived_from_clip_id": c.derived_from_clip_id,
                    "recorded_sha256": c.sha256}
            pkg.add_file(f"{folder}/clip-{c.id}.mp4", Path(c.file_path), "video_redacted" if c.is_redacted else "video_original", **meta)
            if c.manifest_path and Path(c.manifest_path).exists():
                pkg.add_file(f"{folder}/clip-{c.id}.manifest.json", Path(c.manifest_path), "clip_manifest", clip_id=c.id)
        if include_notes:
            pkg.add_bytes("notes.json", _json([{"id": n.id, "author": names.get(n.author_id), "at_utc": _iso(n.created_at),
                                                "body": n.body} for n in notes]), "notes")
        pkg.add_bytes("chain_of_custody.json", _json([{"at_utc": _iso(a.created_at), "action": a.action,
                                                       "user": names.get(a.user_id), "ip": a.ip, "entity": a.entity_type,
                                                       "entity_id": a.entity_id, "details": a.details} for a in custody]),
                      "chain_of_custody")
        manifest = {
            "manifest_version": 1, "generator": "StoreVision", "case_reference": inv.reference,
            "generated_at_utc": _iso(now), "generated_by": user.full_name, "timezone": tz,
            "options": {"include_notes": include_notes, "include_original_clips": include_original_clips,
                        "clip_ids": clip_ids, "purpose": purpose},
            "contents": {"transactions": len(txs), "exceptions": len(exc_objs), "clips": len(clips), "notes": len(notes)},
            "clips_not_included": [{"clip_id": c.id, "reason": "original withheld (redacted-only export)", "sha256": c.sha256}
                                   for c in withheld] + [{"clip_id": c.id, "reason": f"not available ({c.status})"}
                                                         for c in unavailable],
            "contains_original_footage": any(not c.is_redacted for c in clips),
            "contains_redacted_footage": any(c.is_redacted for c in clips),
            "files": pkg.files,
            "hash_algorithm": "SHA-256",
            "verification": "Recompute SHA-256 of each file and compare with 'files'. Original clips also match the "
                            "SHA-256 recorded when each clip was exported (recorded_sha256).",
            "derivatives": "Files under video/redacted/ are re-encoded derivatives with regions obscured; they are not "
                           "original footage. Each names the clip it was derived from.",
            "notice": NOTICE,
        }
        mbytes = _json(manifest)
        zf.writestr(zipfile.ZipInfo("manifest.json", date_time=now.timetuple()[:6]), mbytes, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr(zipfile.ZipInfo("README.txt", date_time=now.timetuple()[:6]),
                    (f"Evidence package {inv.reference}\nGenerated {format_au(now, tz)} by {user.full_name}\n\n{NOTICE}\n\n"
                     "manifest.json lists every file with its SHA-256. Times are stored in UTC; local times are "
                     f"{tz}.\n").encode(), compress_type=zipfile.ZIP_DEFLATED)
    exp = EvidenceExport(organisation_id=inv.organisation_id, investigation_id=inv.id, file_path=str(zpath),
                         file_name=zpath.name, size_bytes=zpath.stat().st_size, sha256=sha256_file(zpath), manifest=manifest,
                         manifest_sha256=hashlib.sha256(mbytes).hexdigest(),
                         options=manifest["options"], contains_redacted=any(c.is_redacted for c in clips),
                         created_by=user.id)
    db.add(exp)
    db.flush()
    return exp
