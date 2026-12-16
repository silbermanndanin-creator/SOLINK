"""Scheduled folder scans and pull-based (REST / database) synchronisation."""
import logging
import shutil
import uuid
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import PosImportJob, PosIntegration
from app.pos import lightspeed
from app.pos.adapters import FolderAdapter, adapter_for
from app.pos.importer import import_rows, run_import_job
from app.core.timeutil import utcnow

log = logging.getLogger(__name__)


def scan_folder(db: Session, integ: PosIntegration) -> int:
    ad = FolderAdapter(integ)
    seen = set(db.scalars(select(PosImportJob.file_sha256).where(PosImportJob.integration_id == integ.id)).all())
    n = 0
    for path, sha in ad.candidate_files():
        if sha in seen:
            continue
        dest = Path(get_settings().data_dir) / "imports" / str(integ.organisation_id) / f"{uuid.uuid4().hex}.csv"
        dest.parent.mkdir(parents=True, exist_ok=True)
        if (integ.config or {}).get("preset") == lightspeed.PRESET:  # stored copy without customer names
            dest.write_bytes(lightspeed.minimise_csv_bytes(path.read_bytes()))
        else:
            shutil.copyfile(path, dest)  # copy: the source folder is never modified
        job = PosImportJob(organisation_id=integ.organisation_id, integration_id=integ.id, status="pending",
                           source_name=path.name, source_path=str(dest), file_sha256=sha)
        db.add(job)
        db.commit()
        run_import_job(db, job.id)
        n += 1
    return n


def scan_all_folders(db: Session) -> int:
    total = 0
    for integ in db.scalars(select(PosIntegration).where(PosIntegration.kind == "folder", PosIntegration.enabled.is_(True))):
        try:
            total += scan_folder(db, integ)
        except Exception:  # noqa: BLE001
            log.exception("folder scan failed for integration %s", integ.id)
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
