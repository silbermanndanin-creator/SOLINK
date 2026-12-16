import hashlib
import json
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import Scope, require
from app.api.serializers import iso
from app.core.config import get_settings
from app.core.db import get_db
from app.core.security import decrypt_secret, encrypt_secret, new_token, verify_webhook
from app.core.timeutil import LocalTimeError, parse_timestamp
from app.models import Location, PosImportJob, PosIntegration, RawPosRecord
from app.models.pos import POS_CAPABILITIES
from app.pos import lightspeed
from app.pos.adapters import SourceRow, _mail_error, adapter_for, read_csv_bytes
from app.pos.importer import FINAL_ONLY_WARNING, import_rows
from app.pos.mapping import DEFAULT_EVENT_VALUES, TARGET_FIELDS, MappingConfig, row_hash, suggest_mapping
from app.services.audit import audit
from app.services.sync import pull_sync, scan_folder, scan_mailbox

router = APIRouter(prefix="/api", tags=["pos"])
KINDS = ("csv", "folder", "email", "webhook", "rest", "database")


def integ_out(i: PosIntegration) -> dict:
    return {"id": i.id, "name": i.name, "kind": i.kind, "location_id": i.location_id, "export_mode": i.export_mode,
            "capabilities": i.capabilities, "config": i.config, "has_secret": bool(i.secret_enc), "enabled": i.enabled,
            "last_sync_at": iso(i.last_sync_at), "is_demo": i.is_demo, "created_at": iso(i.created_at),
            "warning": lightspeed.WARNING if (i.config or {}).get("preset") == lightspeed.PRESET
            else FINAL_ONLY_WARNING if i.export_mode == "final_only" else None}


def job_out(j: PosImportJob) -> dict:
    return {"id": j.id, "integration_id": j.integration_id, "status": j.status, "source_name": j.source_name,
            "file_sha256": j.file_sha256, "rows_total": j.rows_total, "rows_inserted": j.rows_inserted,
            "rows_duplicate": j.rows_duplicate, "rows_failed": j.rows_failed, "events_created": j.events_created,
            "exceptions_created": j.exceptions_created, "errors": j.errors[:50], "error_count": len(j.errors),
            "warnings": j.warnings, "attempts": j.attempts, "created_at": iso(j.created_at),
            "started_at": iso(j.started_at), "finished_at": iso(j.finished_at)}


@router.get("/pos/meta")
def pos_meta(scope: Scope = Depends(require("pos.import"))):
    return {"capabilities": POS_CAPABILITIES, "target_fields": TARGET_FIELDS, "kinds": KINDS,
            "default_event_values": DEFAULT_EVENT_VALUES, "final_only_warning": FINAL_ONLY_WARNING,
            "presets": [{"key": lightspeed.PRESET, "label": lightspeed.LABEL, "capabilities": lightspeed.CAPABILITIES,
                         "warning": lightspeed.WARNING}]}


@router.get("/integrations")
def list_integrations(scope: Scope = Depends(require("pos.import")), db: Session = Depends(get_db)):
    rows = db.scalars(select(PosIntegration).where(PosIntegration.organisation_id == scope.org_id).order_by(PosIntegration.id))
    return [integ_out(i) for i in rows if i.location_id is None or scope.can_access_location(i.location_id)]


class IntegrationIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    kind: str
    location_id: int | None = None
    export_mode: str = "final_only"
    capabilities: list[str] = Field(default_factory=list)
    config: dict = Field(default_factory=dict)
    enabled: bool = True


def _check(body, scope, db):
    if body.kind not in KINDS:
        raise HTTPException(422, f"kind must be one of {KINDS}")
    preset = (body.config or {}).get("preset")
    if preset is not None:
        if preset != lightspeed.PRESET:
            raise HTTPException(422, f"unknown preset {preset!r}")
        if body.kind not in ("csv", "folder", "email"):
            raise HTTPException(422, "the Lightspeed preset reads CSV report exports (csv, folder or email)")
        site_codes = ((body.config or {}).get("lightspeed") or {}).get("site_codes")
        if body.location_id is None and not site_codes:
            raise HTTPException(422, "choose the store: Deleted Orders exports have no site column")
        # Its reports are final sales plus a separate deleted-orders report, so only these capabilities are claimed.
        body.export_mode = "final_only"
        body.capabilities = list(lightspeed.CAPABILITIES) + [c for c in body.capabilities if c == "operator_ids"]
    if body.export_mode not in ("final_only", "event_stream"):
        raise HTTPException(422, "export_mode must be final_only or event_stream")
    bad = [c for c in body.capabilities if c not in POS_CAPABILITIES]
    if bad:
        raise HTTPException(422, f"unknown capabilities {bad}")
    if body.export_mode == "final_only":
        lifecycle = {"deletion_events", "void_events", "line_void_events", "modification_events"}
        if preset == lightspeed.PRESET:
            lifecycle.discard("deletion_events")  # from the separate Deleted Orders report
        if lifecycle & set(body.capabilities):
            raise HTTPException(422, "a final-only export cannot provide lifecycle events "
                                     f"({sorted(lifecycle & set(body.capabilities))})")
    if body.kind == "folder":
        pats = [x.strip() for x in str((body.config or {}).get("pattern") or "*.csv").split(",") if x.strip()]
        if any("/" in x or "\\" in x or ".." in x for x in pats):
            raise HTTPException(422, "file name patterns cannot contain folders")
    if body.kind == "email":
        cfg = body.config or {}
        if not str(cfg.get("imap_host", "")).strip() or not str(cfg.get("imap_username", "")).strip():
            raise HTTPException(422, "an email source needs the mail server (IMAP) and the mailbox username")
        if cfg.get("imap_security", "ssl") not in ("ssl", "starttls"):
            raise HTTPException(422, "imap_security must be ssl or starttls")
        try:
            port = int(cfg.get("imap_port") or 993)
            days = int(cfg.get("lookback_days") or 3)
        except (TypeError, ValueError):
            raise HTTPException(422, "imap_port and lookback_days must be numbers") from None
        if not (1 <= port <= 65535 and 1 <= days <= 31):
            raise HTTPException(422, "imap_port must be 1-65535 and lookback_days 1-31")
    if body.location_id is not None:
        scope.check_object(db.get(Location, body.location_id), location_attr="id")
    if any(k in json.dumps(body.config).lower() for k in ("password", "secret", "token", "apikey", "api_key")):
        raise HTTPException(422, "credentials must be set via the secret endpoint, not in config")


@router.post("/integrations", status_code=201)
def create_integration(body: IntegrationIn, scope: Scope = Depends(require("integrations.manage")), db: Session = Depends(get_db)):
    _check(body, scope, db)
    i = PosIntegration(organisation_id=scope.org_id, **body.model_dump())
    db.add(i)
    audit(db, action="integration.created", org_id=scope.org_id, user_id=scope.user.id, entity_type="integration",
          ip=scope.ip, details={"name": body.name, "kind": body.kind})
    db.commit()
    return integ_out(i)


def _get_integ(db, scope, iid) -> PosIntegration:
    i = db.get(PosIntegration, iid)
    scope.check_object(i)
    return i


@router.put("/integrations/{iid}")
def update_integration(iid: int, body: IntegrationIn, scope: Scope = Depends(require("integrations.manage")),
                       db: Session = Depends(get_db)):
    i = _get_integ(db, scope, iid)
    _check(body, scope, db)
    cfg = {**(i.config or {}), **body.config}
    for k, v in body.model_dump().items():
        setattr(i, k, v)
    i.config = cfg
    audit(db, action="integration.updated", org_id=scope.org_id, user_id=scope.user.id, entity_type="integration",
          entity_id=i.id, ip=scope.ip)
    db.commit()
    return integ_out(i)


class SecretIn(BaseModel):
    secret: str | None = Field(default=None, max_length=4000)
    generate: bool = False


@router.post("/integrations/{iid}/secret")
def set_secret(iid: int, body: SecretIn, scope: Scope = Depends(require("integrations.manage")), db: Session = Depends(get_db)):
    i = _get_integ(db, scope, iid)
    value = new_token(32) if body.generate else body.secret
    if not value:
        raise HTTPException(422, "secret required")
    i.secret_enc = encrypt_secret(value)
    audit(db, action="integration.secret_set", org_id=scope.org_id, user_id=scope.user.id, entity_type="integration",
          entity_id=i.id, ip=scope.ip)
    db.commit()
    # A generated secret is shown exactly once; stored secrets are never returned.
    return {"ok": True, "secret": value if body.generate else None}


@router.post("/integrations/{iid}/test")
def test_integration(iid: int, scope: Scope = Depends(require("integrations.manage")), db: Session = Depends(get_db)):
    i = _get_integ(db, scope, iid)
    r = adapter_for(i).test_connection()
    return {"ok": r.ok, "message": r.message}


@router.post("/integrations/{iid}/sync")
def sync_integration(iid: int, scope: Scope = Depends(require("integrations.manage")), db: Session = Depends(get_db)):
    i = _get_integ(db, scope, iid)
    if i.kind == "folder":
        return {"files_imported": scan_folder(db, i)}
    if i.kind == "email":
        try:
            return {"files_imported": scan_mailbox(db, i)}
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, _mail_error(exc)) from None
    if i.kind in ("rest", "database"):
        return job_out(pull_sync(db, i, user_id=scope.user.id))
    raise HTTPException(422, f"{i.kind} integrations are not pulled")


def _preview(content: bytes, integ: PosIntegration) -> dict:
    headers, rows = read_csv_bytes(content)
    if not headers:
        raise HTTPException(422, "CSV has no header row")
    if (integ.config or {}).get("preset") == lightspeed.PRESET:
        kind = lightspeed.detect(headers)
        if kind is None:
            raise ValueError("this is not a Lightspeed O-Series Sales Feed or Deleted Orders export")
        return {"headers": headers, "row_count": len(rows), "sample": [lightspeed.minimise(r.data) for r in rows[:20]],
                "preset": lightspeed.PRESET, "report": kind, "suggested_mapping": {}, "distinct_values": {},
                "has_lifecycle_columns": kind == lightspeed.DELETED_ORDERS}
    saved = (integ.config or {}).get("mapping", {}).get("columns", {})
    suggested = {k: v for k, v in saved.items() if v in headers} or suggest_mapping(headers)
    distinct: dict[str, list[str]] = {}
    for target in ("event_type", "status", "payment_method", "drawer_event"):
        col = suggested.get(target)
        if col:
            distinct[target] = sorted({r.data.get(col, "").strip() for r in rows[:5000] if r.data.get(col, "").strip()})[:50]
    return {"headers": headers, "row_count": len(rows), "sample": [r.data for r in rows[:20]],
            "suggested_mapping": suggested, "distinct_values": distinct,
            "has_lifecycle_columns": "event_type" in suggested}


@router.post("/integrations/{iid}/uploads", status_code=201)
async def upload_csv(iid: int, file: UploadFile = File(...), scope: Scope = Depends(require("pos.import")),
                     db: Session = Depends(get_db)):
    i = _get_integ(db, scope, iid)
    if i.kind not in ("csv", "folder", "email"):
        raise HTTPException(422, "uploads are only for CSV integrations")
    content = await file.read()
    try:
        preview = _preview(content, i)
    except (UnicodeDecodeError, ValueError) as exc:
        raise HTTPException(422, f"could not read CSV: {exc}") from exc
    sha = hashlib.sha256(content).hexdigest()
    dest = Path(get_settings().data_dir) / "imports" / str(scope.org_id) / f"{uuid.uuid4().hex}.csv"
    dest.parent.mkdir(parents=True, exist_ok=True)
    preset = (i.config or {}).get("preset") == lightspeed.PRESET
    dest.write_bytes(lightspeed.minimise_csv_bytes(content) if preset else content)  # no customer names kept
    prior = db.scalar(select(PosImportJob.id).where(PosImportJob.integration_id == i.id, PosImportJob.file_sha256 == sha,
                                                    PosImportJob.status.in_(["completed", "completed_with_errors"])))
    job = PosImportJob(organisation_id=scope.org_id, integration_id=i.id, status="uploaded",
                       source_name=(file.filename or "upload.csv")[:255], source_path=str(dest), file_sha256=sha,
                       created_by=scope.user.id)
    db.add(job)
    audit(db, action="pos.upload", org_id=scope.org_id, user_id=scope.user.id, entity_type="integration", entity_id=i.id,
          ip=scope.ip, details={"file": job.source_name, "sha256": sha})
    db.commit()
    return {"job": job_out(job), "preview": preview,
            "previously_imported_job_id": prior,
            "note": "This exact file was imported before; re-running will not duplicate records." if prior else None}


class RunIn(BaseModel):
    mapping: dict = Field(default_factory=dict)  # not used by preset integrations
    save_mapping: bool = True


@router.post("/imports/{job_id}/validate")
def validate_mapping(job_id: int, body: RunIn, scope: Scope = Depends(require("pos.import")), db: Session = Depends(get_db)):
    """Parse the first rows with a proposed mapping and report problems without importing."""
    job = db.get(PosImportJob, job_id)
    scope.check_object(job, location_attr="")
    from app.pos.mapping import RowError, RowMapper
    integ = db.get(PosIntegration, job.integration_id)
    if (integ.config or {}).get("preset") == lightspeed.PRESET:
        return _validate_lightspeed(job, integ)
    cfg = MappingConfig.from_dict(body.mapping)
    errs = cfg.validate()
    if errs:
        return {"ok": False, "errors": [{"line": None, "error": e} for e in errs], "parsed": []}
    _, rows = read_csv_bytes(Path(job.source_path).read_bytes())
    mapper, out, problems = RowMapper(cfg), [], []
    for r in rows[:50]:
        try:
            p = mapper.parse_row(r.data, r.line, None)
            out.append({"line": r.line, "transaction_id": p.tx_id, "event_type": p.event_type,
                        "event_time_utc": p.parsed_time.isoformat(), "ambiguous_time": p.ambiguous,
                        "gross_cents": p.values["gross_cents"], "payment_method": p.values["payment_method"],
                        "product": p.values["product_name"]})
        except RowError as exc:
            problems.append({"line": r.line, "error": str(exc)})
    warnings = [] if cfg.has_lifecycle_columns else [FINAL_ONLY_WARNING]
    return {"ok": not problems, "errors": problems, "parsed": out[:20], "warnings": warnings}


def _validate_lightspeed(job: PosImportJob, integ: PosIntegration) -> dict:
    from app.pos.mapping import RowError
    headers, rows = read_csv_bytes(Path(job.source_path).read_bytes())
    kind = lightspeed.detect(headers)
    if kind is None:
        return {"ok": False, "errors": [{"line": None, "error": "not a Lightspeed O-Series Sales Feed or Deleted Orders export"}],
                "parsed": [], "warnings": []}
    parser = lightspeed.LightspeedParser(lightspeed.LightspeedConfig.from_integration(integ.config))
    out, problems = [], []
    for r in rows[:50]:
        try:
            for e in parser.parse(kind, lightspeed.minimise(r.data), r.line, None):
                out.append({"line": r.line, "transaction_id": e.external_transaction_id, "event_type": e.event_type,
                            "event_time_utc": e.event_time.isoformat(), "ambiguous_time": e.time_ambiguous,
                            "gross_cents": e.amount_cents, "payment_method": None, "product": None})
        except RowError as exc:
            problems.append({"line": r.line, "error": str(exc)})
    return {"ok": not problems, "errors": problems, "parsed": out[:20], "warnings": [lightspeed.WARNING], "report": kind}


@router.post("/imports/{job_id}/run")
def run_import(job_id: int, body: RunIn, scope: Scope = Depends(require("pos.import")), db: Session = Depends(get_db)):
    job = db.get(PosImportJob, job_id)
    scope.check_object(job, location_attr="")
    if job.status in ("running",):
        raise HTTPException(409, "import already running")
    integ = db.get(PosIntegration, job.integration_id)
    if (integ.config or {}).get("preset") != lightspeed.PRESET:
        cfg = MappingConfig.from_dict(body.mapping)
        errs = cfg.validate()
        if errs:
            raise HTTPException(422, "; ".join(errs))
        if body.save_mapping or not (integ.config or {}).get("mapping"):
            integ.config = {**(integ.config or {}), "mapping": body.mapping}
    job.status = "pending"
    audit(db, action="pos.import_started", org_id=scope.org_id, user_id=scope.user.id, entity_type="import_job",
          entity_id=job.id, ip=scope.ip)
    db.commit()
    from app.workers.tasks import dispatch_import
    dispatch_import(job.id)
    db.expire_all()
    return job_out(db.get(PosImportJob, job.id))


@router.post("/imports/{job_id}/retry")
def retry_import(job_id: int, scope: Scope = Depends(require("pos.import")), db: Session = Depends(get_db)):
    job = db.get(PosImportJob, job_id)
    scope.check_object(job, location_attr="")
    if job.status not in ("failed", "completed_with_errors"):
        raise HTTPException(409, "only failed imports can be retried")
    from app.workers.tasks import dispatch_import
    dispatch_import(job.id)
    db.expire_all()
    return job_out(db.get(PosImportJob, job.id))


@router.get("/imports")
def list_imports(integration_id: int | None = None, scope: Scope = Depends(require("pos.import")), db: Session = Depends(get_db)):
    q = select(PosImportJob).where(PosImportJob.organisation_id == scope.org_id)
    if integration_id:
        q = q.where(PosImportJob.integration_id == integration_id)
    return [job_out(j) for j in db.scalars(q.order_by(PosImportJob.id.desc()).limit(100))]


@router.get("/imports/{job_id}")
def get_import(job_id: int, scope: Scope = Depends(require("pos.import")), db: Session = Depends(get_db)):
    job = db.get(PosImportJob, job_id)
    scope.check_object(job, location_attr="")
    out = job_out(job)
    out["errors"] = job.errors
    return out


# ------------------------------------------------------------------ webhook (no session; HMAC-signed)
@router.post("/webhooks/pos/{iid}", tags=["webhooks"])
async def pos_webhook(iid: int, request: Request, db: Session = Depends(get_db)):
    """Accepts {"records": [ {<source fields>} ... ]} signed with header X-StoreVision-Signature.

    Records are mapped with the integration's saved field mapping (same as CSV)."""
    body = await request.body()
    if len(body) > 5 * 1024 * 1024:
        raise HTTPException(413, "payload too large")
    i = db.get(PosIntegration, iid)
    if i is None or i.kind != "webhook" or not i.enabled or not i.secret_enc:
        raise HTTPException(404, "not found")
    if not verify_webhook(decrypt_secret(i.secret_enc), body, request.headers.get("x-storevision-signature"),
                          get_settings().webhook_tolerance_seconds):
        audit(db, action="webhook.signature_rejected", org_id=i.organisation_id, entity_type="integration", entity_id=i.id,
              ip=request.client.host if request.client else None)
        db.commit()
        raise HTTPException(401, "invalid signature")
    try:
        payload = json.loads(body)
        records = payload["records"]
        assert isinstance(records, list) and all(isinstance(r, dict) for r in records)
    except (ValueError, KeyError, AssertionError) as exc:
        raise HTTPException(422, "body must be JSON {\"records\": [ {...} ]}") from exc
    rows = [SourceRow(n, {k: ("" if v is None else str(v)) for k, v in r.items()}) for n, r in enumerate(records, 1)]
    job = PosImportJob(organisation_id=i.organisation_id, integration_id=i.id, status="running", source_name="webhook",
                       attempts=1)
    db.add(job)
    db.flush()
    try:
        res = import_rows(db, i, rows, job=job)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from exc
    job.rows_total, job.rows_inserted, job.rows_duplicate, job.rows_failed = (res.rows_total, res.rows_inserted,
                                                                              res.rows_duplicate, res.rows_failed)
    job.errors, job.warnings, job.status = res.errors, res.warnings, "completed_with_errors" if res.rows_failed else "completed"
    job.events_created = res.ingest.events_created if res.ingest else 0
    job.exceptions_created = res.exceptions_created
    from app.core.timeutil import utcnow
    job.finished_at = utcnow()
    db.commit()
    return {"accepted": res.rows_inserted, "duplicates": res.rows_duplicate, "failed": res.rows_failed,
            "errors": res.errors[:20]}
