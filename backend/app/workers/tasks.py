import logging

from app.core.db import SessionLocal
from app.workers.celery_app import celery

log = logging.getLogger(__name__)


@celery.task(bind=True, autoretry_for=(ConnectionError,), retry_backoff=True, max_retries=5)
def run_import(self, job_id: int) -> str:
    from app.pos.importer import run_import_job
    with SessionLocal() as db:
        return run_import_job(db, job_id).status


@celery.task
def scan_folders() -> int:
    from app.services.sync import scan_all_folders
    with SessionLocal() as db:
        return scan_all_folders(db)


@celery.task
def escalate() -> int:
    from app.services.notifications import escalate_unacknowledged
    with SessionLocal() as db:
        n = escalate_unacknowledged(db)
        db.commit()
        return n


@celery.task
def enforce_retention() -> dict:
    from app.services.retention import enforce_all
    with SessionLocal() as db:
        return enforce_all(db)


@celery.task
def run_report_schedules() -> int:
    from app.services.reports import run_due_schedules
    with SessionLocal() as db:
        return run_due_schedules(db)


def dispatch_import(job_id: int) -> None:
    from app.core.config import get_settings
    if get_settings().tasks_eager:
        run_import.apply(args=[job_id])
    else:
        run_import.delay(job_id)


@celery.task(soft_time_limit=50, time_limit=55)
def media_maintenance() -> dict:
    """Reconcile camera paths on the video relay, index new recordings and update camera health."""
    from app.services.media import run_maintenance
    with SessionLocal() as db:
        return run_maintenance(db)


@celery.task(soft_time_limit=280, time_limit=300)
def analytics_run() -> dict:
    """Analyse new recordings of cameras with on-premises analytics enabled."""
    from app.services.vision import run_analysis
    with SessionLocal() as db:
        return run_analysis(db)
