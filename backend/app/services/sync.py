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


def _import_file(db: Session, integ: PosIntegration, name: str, content: bytes, sha: str) -> None:
    """Store a copy of a dropped/emailed CSV (without customer names for Lightspeed) and import it as a job."""
    dest = Path(get_settings().data_dir) / "imports" / str(integ.organisation_id) / f"{uuid.uuid4().hex}.csv"
    dest.parent.mkdir(parents=True, exist_ok=True)
    if (integ.config or {}).get("preset") == lightspeed.PRESET:
        dest.write_bytes(lightspeed.minimise_csv_bytes(content))
    else:
        dest.write_bytes(content)  # a copy: the source is never modified
    job = PosImportJob(organisation_id=integ.organisation_id, integration_id=integ.id, status="pending",
                       source_name=name[:255], source_path=str(dest), file_sha256=sha)
    db.add(job)
    db.commit()
    run_import_job(db, job.id)


def _seen(db: Session, integ: PosIntegration) -> set:
    return set(db.scalars(select(PosImportJob.file_sha256).where(PosImportJob.integration_id == integ.id)).all())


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
