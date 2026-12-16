"""Scheduled folder and mailbox scans and pull-based (REST / database) synchronisation."""
import hashlib
import logging
import uuid
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import PosImportJob, PosIntegration
from app.pos import lightspeed
from app.pos.adapters import EmailInboxAdapter, FolderAdapter, _mail_error, adapter_for
from app.pos.importer import import_rows, run_import_job
from app.core.timeutil import utcnow

log = logging.getLogger(__name__)


def _unreadable_lightspeed(content: bytes) -> str | None:
    """Why a file can't be minimised under the Lightspeed preset (then no copy of it may be kept), else None."""
    from app.pos.adapters import read_csv_bytes
    try:
        headers, _ = read_csv_bytes(content)
    except (ValueError, UnicodeDecodeError) as exc:
        return f"could not read the CSV ({type(exc).__name__})"
    if lightspeed.detect(headers) is None:
        return ("ValueError: not a Lightspeed O-Series Sales Feed or Deleted Orders export (columns not recognised). "
                "No copy of the file was kept.")
    return None


def _import_file(db: Session, integ: PosIntegration, name: str, content: bytes, sha: str) -> None:
    """Store a copy of a dropped/emailed CSV (without customer names for Lightspeed) and import it as a job.

    A file whose earlier import failed is tried again (e.g. after an update that understands it) on the same job, so a
    file that keeps failing leaves one job in the history, not one every 5 minutes."""
    job = db.scalars(select(PosImportJob).where(PosImportJob.integration_id == integ.id,
                                                PosImportJob.file_sha256 == sha, PosImportJob.status == "failed")
                     .order_by(PosImportJob.id.desc())).first()
    preset = (integ.config or {}).get("preset") == lightspeed.PRESET
    reason = _unreadable_lightspeed(content) if preset else None
    old_copy = Path(job.source_path) if job and job.source_path else None
    if reason:
        # Customer names can't be removed from a file we don't recognise, so it is not stored at all.
        if old_copy:
            old_copy.unlink(missing_ok=True)
        now = utcnow()
        if job is None:
            job = PosImportJob(organisation_id=integ.organisation_id, integration_id=integ.id, file_sha256=sha)
            db.add(job)
        job.status, job.source_name, job.source_path = "failed", name[:255], None
        job.started_at = job.finished_at = now
        job.errors = [{"line": None, "error": reason}]
        db.commit()
        return
    dest = old_copy or Path(get_settings().data_dir) / "imports" / str(integ.organisation_id) / f"{uuid.uuid4().hex}.csv"
    dest.parent.mkdir(parents=True, exist_ok=True)
    # a copy (the source is never modified); also replaces an older copy kept before names could be removed
    dest.write_bytes(lightspeed.minimise_csv_bytes(content) if preset else content)
    if job is None:
        job = PosImportJob(organisation_id=integ.organisation_id, integration_id=integ.id, file_sha256=sha)
        db.add(job)
    job.status, job.source_name, job.source_path, job.errors = "pending", name[:255], str(dest), []
    db.commit()
    run_import_job(db, job.id)


def _seen(db: Session, integ: PosIntegration) -> set:
    """Files already imported. Failed imports are not counted, so they are tried again on the next check."""
    return set(db.scalars(select(PosImportJob.file_sha256).where(PosImportJob.integration_id == integ.id,
                                                                 PosImportJob.status != "failed")).all())


def scan_folder(db: Session, integ: PosIntegration) -> int:
    ad = FolderAdapter(integ)
    seen = _seen(db, integ)
    n = 0
    for path, sha in ad.candidate_files():
        if sha in seen:
            continue
        _import_file(db, integ, path.name, path.read_bytes(), sha)
        n += 1
    return n


MAIL_CHECK = "mailbox check"


def scan_mailbox(db: Session, integ: PosIntegration) -> int:
    """Import new CSV attachments from the integration's mailbox. A mailbox problem is recorded once as a failed
    'mailbox check' job (not every 5 minutes) so it shows in the import history."""
    seen = _seen(db, integ)
    n = 0
    try:
        for name, content in EmailInboxAdapter(integ).attachments():
            sha = hashlib.sha256(content).hexdigest()
            if sha in seen:
                continue
            seen.add(sha)
            _import_file(db, integ, f"email: {name}", content, sha)
            n += 1
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        reason = _mail_error(exc)
        last = db.scalars(select(PosImportJob).where(PosImportJob.integration_id == integ.id)
                          .order_by(PosImportJob.id.desc())).first()
        if not (last and last.source_name == MAIL_CHECK and last.status == "failed"
                and (last.errors or [{}])[0].get("error") == reason):
            now = utcnow()
            db.add(PosImportJob(organisation_id=integ.organisation_id, integration_id=integ.id, status="failed",
                                source_name=MAIL_CHECK, started_at=now, finished_at=now,
                                errors=[{"line": None, "error": reason}]))
            db.commit()
        log.warning("mailbox check failed for integration %s: %s", integ.id, reason)
        raise
    integ = db.get(PosIntegration, integ.id)
    integ.last_sync_at = utcnow()
    db.commit()
    return n


def scan_all_folders(db: Session) -> int:
    """Scheduled every 5 minutes: folder drops and mailboxes."""
    total = 0
    for integ in db.scalars(select(PosIntegration).where(PosIntegration.kind.in_(("folder", "email")),
                                                         PosIntegration.enabled.is_(True))).all():
        try:
            total += scan_folder(db, integ) if integ.kind == "folder" else scan_mailbox(db, integ)
        except Exception:  # noqa: BLE001
            log.exception("%s scan failed for integration %s", integ.kind, integ.id)
            db.rollback()
    return total


def pull_sync(db: Session, integ: PosIntegration, *, user_id: int | None = None) -> PosImportJob:
    """Incremental pull for REST / database integrations, recorded as an import job."""
    job = PosImportJob(organisation_id=integ.organisation_id, integration_id=integ.id, status="running",
                       source_name=f"{integ.kind} sync", started_at=utcnow(), attempts=1, created_by=user_id)
    db.add(job)
    db.commit()
    try:
        rows = list(adapter_for(integ).incremental_sync())
        res = import_rows(db, integ, rows, job=job)
        job.rows_total, job.rows_inserted, job.rows_duplicate = res.rows_total, res.rows_inserted, res.rows_duplicate
        job.rows_failed, job.errors, job.warnings = res.rows_failed, res.errors, res.warnings
        job.events_created = res.ingest.events_created if res.ingest else 0
        job.exceptions_created = res.exceptions_created
        job.status = "completed_with_errors" if res.rows_failed else "completed"
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        job = db.get(PosImportJob, job.id)
        job.status, job.errors = "failed", [{"line": None, "error": f"{type(exc).__name__}: {str(exc)[:300]}"}]
    job.finished_at = utcnow()
    db.commit()
    return job
