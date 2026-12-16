"""Evidence packages, expiring share links and clip redaction.

Share links let an authorised user give a package to someone without a StoreVision account (for example police or
an insurer). A link is bound to one package, expires (at most `share_link_max_hours`), allows a limited number of
downloads, may require a passcode, can be revoked, and every access (successful or not) is written to the audit log.
Only a SHA-256 of the link token is stored.
"""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import Scope, client_ip, require
from app.api.investigations import get_case
from app.api.media import _clip, clip_out
from app.api.serializers import iso
from app.core.config import get_settings
from app.core.db import get_db
from app.core.ratelimit import limiter
from app.core.security import hash_password, new_token, token_hash, verify_password
from app.core.timeutil import utcnow
from app.models import Camera, EvidenceExport, EvidenceShareLink, Investigation, User
from app.services import evidence as ev_svc
from app.services import investigations as inv_svc
from app.services.audit import audit
from app.services.redaction import Region, redact_clip

router = APIRouter(prefix="/api", tags=["evidence"])
MAX_PASSCODE_FAILURES = 5


def link_out(link: EvidenceShareLink, names: dict[int, str]) -> dict:
    now = utcnow()
    state = ("revoked" if link.revoked_at else "expired" if link.expires_at <= now
             else "used_up" if link.download_count >= link.max_downloads else "active")
    return {"id": link.id, "recipient": link.recipient, "purpose": link.purpose, "state": state,
            "expires_at": iso(link.expires_at), "max_downloads": link.max_downloads, "download_count": link.download_count,
            "requires_passcode": link.passcode_hash is not None, "last_accessed_at": iso(link.last_accessed_at),
            "revoked_at": iso(link.revoked_at), "created_by_name": names.get(link.created_by), "created_at": iso(link.created_at)}


def export_out(db: Session, x: EvidenceExport, names: dict[int, str]) -> dict:
    links = list(db.scalars(select(EvidenceShareLink).where(EvidenceShareLink.export_id == x.id)
                            .order_by(EvidenceShareLink.created_at.desc())))
    extra = {u.id: u.full_name for u in db.scalars(select(User).where(User.id.in_({l.created_by for l in links} - set(names))))}
    m = x.manifest or {}
    return {"id": x.id, "file_name": x.file_name, "size_bytes": x.size_bytes, "sha256": x.sha256,
            "manifest_sha256": x.manifest_sha256, "options": x.options, "contents": m.get("contents"),
            "contains_original_footage": m.get("contains_original_footage", False),
            "contains_redacted_footage": x.contains_redacted, "clips_not_included": m.get("clips_not_included", []),
            "created_by_name": names.get(x.created_by), "created_at": iso(x.created_at),
            "download_url": f"/api/investigations/{x.investigation_id}/exports/{x.id}/download",
            "links": [link_out(l, {**names, **extra}) for l in links]}


class ExportIn(BaseModel):
    include_notes: bool = True
    include_original_clips: bool = True
    clip_ids: list[int] | None = Field(default=None, max_length=200)
    purpose: str = Field(min_length=3, max_length=500)


@router.post("/investigations/{inv_id}/exports", status_code=201)
def create_export(inv_id: int, body: ExportIn, scope: Scope = Depends(require("investigations.manage")),
                  db: Session = Depends(get_db)):
    scope.require("video.export")
    inv = get_case(db, scope, inv_id)
    try:
        exp = ev_svc.build_package(db, inv, user=scope.user, include_notes=body.include_notes, clip_ids=body.clip_ids,
                                   include_original_clips=body.include_original_clips, purpose=body.purpose.strip())
    except ev_svc.IntegrityError as e:
        audit(db, action="evidence.integrity_failure", org_id=scope.org_id, user_id=scope.user.id,
              entity_type="investigation", entity_id=inv.id, ip=scope.ip, details={"error": str(e)})
        db.commit()
        raise HTTPException(409, str(e)) from None
    for action, etype, eid in (("evidence.exported", "evidence_export", exp.id), ("investigation.exported", "investigation", inv.id)):
        audit(db, action=action, org_id=scope.org_id, user_id=scope.user.id, entity_type=etype, entity_id=eid, ip=scope.ip,
              details={"export_id": exp.id, "sha256": exp.sha256, "purpose": body.purpose, **exp.manifest["contents"]})
    db.commit()
    return export_out(db, exp, {scope.user.id: scope.user.full_name})


def _export(db: Session, scope: Scope, inv_id: int, exp_id: int) -> tuple[Investigation, EvidenceExport]:
    inv = get_case(db, scope, inv_id)
    exp = db.get(EvidenceExport, exp_id)
    if exp is None or exp.investigation_id != inv.id:
        raise HTTPException(404, "not found")
    return inv, exp


def _file_response(exp: EvidenceExport) -> FileResponse:
    p = Path(exp.file_path)
    if not p.exists():
        raise HTTPException(410, "the package file is no longer available")
    return FileResponse(p, media_type="application/zip", filename=exp.file_name or p.name,
                        headers={"X-Content-SHA256": exp.sha256, "Cache-Control": "no-store"})


@router.get("/investigations/{inv_id}/exports/{exp_id}/download")
def download_export(inv_id: int, exp_id: int, scope: Scope = Depends(require("investigations.view")),
                    db: Session = Depends(get_db)):
    scope.require("video.export")
    inv, exp = _export(db, scope, inv_id, exp_id)
    audit(db, action="evidence.downloaded", org_id=scope.org_id, user_id=scope.user.id, entity_type="evidence_export",
          entity_id=exp.id, ip=scope.ip, details={"investigation": inv.reference, "sha256": exp.sha256})
    db.commit()
    return _file_response(exp)


class LinkIn(BaseModel):
    recipient: str = Field(min_length=2, max_length=200)
    purpose: str = Field(min_length=5, max_length=1000)
    expires_in_hours: int = Field(default=72, ge=1)
    max_downloads: int = Field(default=3, ge=1, le=20)
    passcode: str | None = Field(default=None, min_length=8, max_length=128)
    acknowledge_unredacted: bool = False


@router.post("/investigations/{inv_id}/exports/{exp_id}/links", status_code=201)
def create_link(inv_id: int, exp_id: int, body: LinkIn, request: Request,
                scope: Scope = Depends(require("investigations.manage")), db: Session = Depends(get_db)):
    scope.require("video.export")
    s = get_settings()
    inv, exp = _export(db, scope, inv_id, exp_id)
    if body.expires_in_hours > s.share_link_max_hours:
        raise HTTPException(422, f"links can last at most {s.share_link_max_hours} hours")
    if (exp.manifest or {}).get("contains_original_footage") and not body.acknowledge_unredacted:
        raise HTTPException(422, "this package contains unredacted footage; confirm acknowledge_unredacted to share it, "
                                 "or export a redacted-only package")
    token = new_token(32)
    link = EvidenceShareLink(organisation_id=scope.org_id, export_id=exp.id, token_hash=token_hash(token),
                             recipient=body.recipient.strip(), purpose=body.purpose.strip(),
                             passcode_hash=hash_password(body.passcode) if body.passcode else None,
                             expires_at=utcnow() + timedelta(hours=body.expires_in_hours),
                             max_downloads=body.max_downloads, created_by=scope.user.id)
    db.add(link)
    db.flush()
    for etype, eid in (("evidence_export", exp.id), ("investigation", inv.id)):
        audit(db, action="evidence.link_created", org_id=scope.org_id, user_id=scope.user.id, entity_type=etype,
              entity_id=eid, ip=scope.ip, details={"link_id": link.id, "recipient": link.recipient, "purpose": link.purpose,
                                                   "expires_at": iso(link.expires_at), "max_downloads": link.max_downloads,
                                                   "passcode": link.passcode_hash is not None,
                                                   "unredacted": bool((exp.manifest or {}).get("contains_original_footage"))})
    db.commit()
    path = f"/share/evidence/{token}"
    return {**link_out(link, {scope.user.id: scope.user.full_name}),
            "url": (s.public_base_url.rstrip("/") + path) if s.public_base_url else path,
            "note": "The link is shown only once. Send the passcode separately from the link."}


@router.post("/evidence-links/{link_id}/revoke")
def revoke_link(link_id: int, scope: Scope = Depends(require("investigations.manage")), db: Session = Depends(get_db)):
    link = db.get(EvidenceShareLink, link_id)
    scope.check_object(link, location_attr=None)
    exp = db.get(EvidenceExport, link.export_id)
    inv = get_case(db, scope, exp.investigation_id)
    if link.revoked_at is None:
        link.revoked_at, link.revoked_by = utcnow(), scope.user.id
        for etype, eid in (("evidence_export", exp.id), ("investigation", inv.id)):
            audit(db, action="evidence.link_revoked", org_id=scope.org_id, user_id=scope.user.id, entity_type=etype,
                  entity_id=eid, ip=scope.ip, details={"link_id": link.id, "recipient": link.recipient})
        db.commit()
    return link_out(link, {})


# ----------------------------------------------------------------------------------------- public share access
GONE = "This link is invalid, has expired or has been revoked."


def _public_link(db: Session, token: str, ip: str | None) -> tuple[EvidenceShareLink, EvidenceExport, Investigation]:
    if not limiter.hit(f"share:{ip}", 30):
        raise HTTPException(429, "too many requests")
    link = db.scalar(select(EvidenceShareLink).where(EvidenceShareLink.token_hash == token_hash(token)))
    if link is None:
        raise HTTPException(404, GONE)
    exp = db.get(EvidenceExport, link.export_id)
    inv = db.get(Investigation, exp.investigation_id)
    if link.revoked_at or link.expires_at <= utcnow() or link.download_count >= link.max_downloads:
        audit(db, action="evidence.link_refused", org_id=link.organisation_id, entity_type="evidence_export",
              entity_id=exp.id, ip=ip, details={"link_id": link.id, "reason": "revoked" if link.revoked_at else
                                                "expired" if link.expires_at <= utcnow() else "download limit reached"})
        db.commit()
        raise HTTPException(404, GONE)
    return link, exp, inv


@router.get("/share/evidence/{token}")
def share_info(token: str, request: Request, db: Session = Depends(get_db)):
    link, exp, inv = _public_link(db, token, client_ip(request))
    return {"case_reference": inv.reference, "file_name": exp.file_name, "size_bytes": exp.size_bytes,
            "sha256": exp.sha256, "expires_at": iso(link.expires_at), "recipient": link.recipient,
            "downloads_remaining": link.max_downloads - link.download_count,
            "requires_passcode": link.passcode_hash is not None,
            "contains_original_footage": bool((exp.manifest or {}).get("contains_original_footage")),
            "notice": ev_svc.NOTICE + " This material may contain personal information: store it securely, use it only "
                                      "for the stated purpose and do not share it further."}


class ShareDownloadIn(BaseModel):
    passcode: str | None = Field(default=None, max_length=128)


@router.post("/share/evidence/{token}/download")
def share_download(token: str, body: ShareDownloadIn, request: Request, db: Session = Depends(get_db)):
    ip = client_ip(request)
    link, exp, inv = _public_link(db, token, ip)
    if link.passcode_hash and not (body.passcode and verify_password(link.passcode_hash, body.passcode)):
        link.failed_attempts += 1
        details = {"link_id": link.id, "failed_attempts": link.failed_attempts}
        if link.failed_attempts >= MAX_PASSCODE_FAILURES:
            link.revoked_at = utcnow()
            details["revoked"] = "too many failed passcode attempts"
        audit(db, action="evidence.link_passcode_failed", org_id=link.organisation_id, entity_type="evidence_export",
              entity_id=exp.id, ip=ip, details=details)
        db.commit()
        raise HTTPException(403, "incorrect passcode")
    link.download_count += 1
    link.last_accessed_at = utcnow()
    for etype, eid in (("evidence_export", exp.id), ("investigation", inv.id)):
        audit(db, action="evidence.link_downloaded", org_id=link.organisation_id, entity_type=etype, entity_id=eid, ip=ip,
              details={"link_id": link.id, "recipient": link.recipient, "download": link.download_count,
                       "user_agent": (request.headers.get("user-agent") or "")[:200]})
    db.commit()
    return _file_response(exp)


# ------------------------------------------------------------------------------------------------ redaction
class RegionIn(BaseModel):
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    w: float = Field(gt=0, le=1)
    h: float = Field(gt=0, le=1)
    start: float | None = Field(default=None, ge=0)
    end: float | None = Field(default=None, gt=0)


class RedactIn(BaseModel):
    regions: list[RegionIn] = Field(default_factory=list, max_length=20)
    mode: str = Field(default="blur", pattern="^(blur|box)$")
    auto_faces: bool = False  # also blur faces found by the on-premises face detector
    reason: str = Field(min_length=5, max_length=1000)
    title: str | None = Field(default=None, max_length=200)
    investigation_id: int | None = None  # link the redacted copy to this case


@router.post("/media/clips/{clip_id}/redact", status_code=201)
def redact(clip_id: int, body: RedactIn, scope: Scope = Depends(require("video.export")), db: Session = Depends(get_db)):
    orig, cam = _clip(db, scope, clip_id)
    if orig.is_redacted:
        raise HTTPException(422, "redact the original clip, not a redacted copy")
    inv = get_case(db, scope, body.investigation_id) if body.investigation_id else None
    if inv:
        scope.require("investigations.manage")
        if inv.status == "closed":
            raise HTTPException(409, "the investigation is closed")
    try:
        clip = redact_clip(orig, [Region(**r.model_dump()) for r in body.regions], body.mode, user_id=scope.user.id,
                           reason=body.reason.strip(), title=body.title, auto_faces=body.auto_faces)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    db.add(clip)
    db.flush()
    audit(db, action="video.redacted", org_id=scope.org_id, user_id=scope.user.id, entity_type="saved_clip",
          entity_id=clip.id, ip=scope.ip, details={"original_clip_id": orig.id, "original_sha256": orig.sha256,
                                                   "sha256": clip.sha256, "mode": body.mode, "regions": len(body.regions),
                                                   "auto_faces": body.auto_faces,
                                                   "reason": body.reason.strip()})
    if inv:
        from app.api.investigations import EvidenceRef, _add_evidence
        _add_evidence(db, scope, inv, EvidenceRef(type="clip", id=clip.id, notes=f"Redacted copy of clip {orig.id}"))
        inv_svc.refresh_holds(db, scope.org_id)
    db.commit()
    return clip_out(clip, db.get(Camera, cam.id))
