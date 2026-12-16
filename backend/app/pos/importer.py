"""Import pipeline: source rows -> raw records (dedupe) -> canonical events -> ingest -> rules."""
import logging
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timeutil import utcnow
from app.models import PosImportJob, PosIntegration, RawPosRecord
from app.pos import lightspeed
from app.pos.adapters import SourceRow
from app.pos.canonical import CanonicalEvent
from app.pos.ingest import Ingestor, IngestResult
from app.pos.mapping import MappingConfig, RowError, RowMapper, row_hash

log = logging.getLogger(__name__)
MAX_STORED_ERRORS = 200
FINAL_ONLY_WARNING = ("This source only provides final transaction records. Deleted orders, removed line items and "
                      "other historical changes made before completion may NOT be detectable. Exceptions that depend "
                      "on lifecycle events are disabled for this source.")


@dataclass
class RowImportResult:
    rows_total: int = 0
    rows_inserted: int = 0
    rows_duplicate: int = 0
    rows_failed: int = 0
    errors: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    ingest: IngestResult | None = None
    exceptions_created: int = 0


def import_rows(db: Session, integration: PosIntegration, rows: list[SourceRow], *, job: PosImportJob | None = None,
                run_rules: bool = True) -> RowImportResult:
    if (integration.config or {}).get("preset") == lightspeed.PRESET:
        return _import_lightspeed(db, integration, rows, job=job, run_rules=run_rules)
    cfg = MappingConfig.from_dict(integration.config.get("mapping") or {})
    errs = cfg.validate()
    if errs:
        raise ValueError("; ".join(errs))
    mapper = RowMapper(cfg)
    res = RowImportResult(rows_total=len(rows))
    if integration.export_mode == "final_only" or not cfg.has_lifecycle_columns:
        res.warnings.append(FINAL_ONLY_WARNING)

    new_raw = _store_raw(db, integration, rows, job, res)

    parsed = []
    for r, raw in new_raw:
        try:
            parsed.append(mapper.parse_row(r.data, r.line, raw.id))
        except RowError as exc:
            raw.status, raw.error = "failed", str(exc)
            res.rows_failed += 1
            if len(res.errors) < MAX_STORED_ERRORS:
                res.errors.append({"line": r.line, "error": str(exc)})
    if any(p.ambiguous for p in parsed):
        res.warnings.append("Some timestamps fell in the repeated hour at the end of daylight saving and were "
                            f"interpreted using the '{cfg.ambiguous}' offset. They are flagged on each event.")
    events = mapper.build_events(parsed)
    return _finish(db, integration, events, new_raw, res, run_rules)


def _store_raw(db: Session, integration: PosIntegration, rows: list[SourceRow], job: PosImportJob | None,
               res: RowImportResult) -> list[tuple[SourceRow, RawPosRecord]]:
    hashes = [row_hash(r.data) for r in rows]
    existing: set[str] = set()
    for i in range(0, len(hashes), 5000):
        existing |= set(db.scalars(select(RawPosRecord.record_hash).where(
            RawPosRecord.integration_id == integration.id, RawPosRecord.record_hash.in_(hashes[i:i + 5000]))).all())
    new_raw: list[tuple[SourceRow, RawPosRecord]] = []
    seen: set[str] = set()
    for r, h in zip(rows, hashes):
        if h in existing or h in seen:
            res.rows_duplicate += 1
            continue
        seen.add(h)
        raw = RawPosRecord(organisation_id=integration.organisation_id, integration_id=integration.id,
                           import_job_id=job.id if job else None, record_hash=h, source_line=r.line, payload=r.data)
        db.add(raw)
        new_raw.append((r, raw))
    db.flush()
    return new_raw


def _import_lightspeed(db: Session, integration: PosIntegration, rows: list[SourceRow], *, job: PosImportJob | None,
                       run_rules: bool) -> RowImportResult:
    res = RowImportResult(rows_total=len(rows), warnings=[lightspeed.WARNING])
    if not rows:
        return res
    kind = lightspeed.detect(list(rows[0].data))
    if kind is None:
        raise ValueError("not a Lightspeed O-Series Sales Feed or Deleted Orders export (columns not recognised)")
    rows = [SourceRow(r.line, lightspeed.minimise(r.data)) for r in rows]
    new_raw = _store_raw(db, integration, rows, job, res)
    parser = lightspeed.LightspeedParser(lightspeed.LightspeedConfig.from_integration(integration.config))
    events: list[CanonicalEvent] = []
    for r, raw in new_raw:
        try:
            events += parser.parse(kind, r.data, r.line, raw.id)
        except RowError as exc:
            raw.status, raw.error = "failed", str(exc)
            res.rows_failed += 1
            if len(res.errors) < MAX_STORED_ERRORS:
                res.errors.append({"line": r.line, "error": str(exc)})
    if parser.ambiguous_seen:
        res.warnings.append("Some timestamps fell in the repeated hour at the end of daylight saving and were "
                            "interpreted using the earlier offset. They are flagged on each event.")
    return _finish(db, integration, events, new_raw, res, run_rules)


def _finish(db: Session, integration: PosIntegration, events: list[CanonicalEvent], new_raw: list, res: RowImportResult,
            run_rules: bool) -> RowImportResult:
    ing = ingest_events(db, integration, events)
    res.ingest = ing
    for e in ing.errors:
        res.rows_failed += 1
        if len(res.errors) < MAX_STORED_ERRORS:
            res.errors.append(e)
    res.rows_inserted = len(new_raw) - res.rows_failed
    if run_rules and ing.new_event_ids:
        from app.rules.engine import evaluate_after_ingest
        res.exceptions_created = evaluate_after_ingest(db, integration.organisation_id, ing)
    return res


def ingest_events(db: Session, integration: PosIntegration, events: list[CanonicalEvent]) -> IngestResult:
    return Ingestor(db, integration).ingest(events)


def run_import_job(db: Session, job_id: int) -> PosImportJob:
    """Execute a stored import job. Safe to retry: raw-record and event dedupe make it idempotent."""
    from app.pos.adapters import read_csv_bytes
    from pathlib import Path
    job = db.get(PosImportJob, job_id)
    if job is None:
        raise ValueError("job not found")
    integration = db.get(PosIntegration, job.integration_id)
    job.status, job.started_at, job.attempts = "running", utcnow(), job.attempts + 1
    db.commit()
    try:
        _, rows = read_csv_bytes(Path(job.source_path).read_bytes())
        res = import_rows(db, integration, rows, job=job)
        job.rows_total, job.rows_inserted = res.rows_total, res.rows_inserted
        job.rows_duplicate, job.rows_failed = res.rows_duplicate, res.rows_failed
        job.events_created = res.ingest.events_created if res.ingest else 0
        job.exceptions_created = res.exceptions_created
        job.errors, job.warnings = res.errors, res.warnings
        job.status = "completed_with_errors" if res.rows_failed else "completed"
        job.finished_at = utcnow()
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        job = db.get(PosImportJob, job_id)
        job.status, job.finished_at = "failed", utcnow()
        job.errors = [{"line": None, "error": f"{type(exc).__name__}: {exc}"[:500]}]
        db.commit()
        log.exception("import job %s failed", job_id)
    return job
