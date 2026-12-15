# CLAUDE.md — working notes for AI assistants on this repo

StoreVision: self-hosted POS-exception + CCTV loss-prevention app. Clean-room; never copy proprietary code/branding/APIs.
Current state and next steps live in **docs/PROGRESS.md** — read it first and keep it updated at the end of every work session.

## Layout
- `backend/` FastAPI + SQLAlchemy 2 + Alembic + Celery. Entry `app/main.py`. CLI `python -m app.cli`.
  - `app/pos/` canonical events, CSV mapping (`mapping.py`), ingestion/projection (`ingest.py`), adapters, importer
  - `app/rules/` rule schema (strict pydantic), built-in rules A–O, evaluation engine
  - `app/services/` playback sync, analytics, notifications, reports, retention, audit
  - `app/seed/` demo simulator (`simulator.py`) and demo org (`demo.py`)
  - `tests/` pytest against real PostgreSQL (`storevision_test`, schema recreated per run)
- `frontend/` Next.js 15 app router, Tailwind, hand-written shadcn-style UI in `components/ui`. `/api/*` is proxied to the backend.
- `docs/` all project documentation. `scripts/` setup, run, test, backup/restore.

## Commands
- Tests: `cd backend && .venv/bin/pytest -q` (needs PostgreSQL + `storevision_test` DB); frontend `cd frontend && npx tsc --noEmit && npm run build`
- Migrations: `cd backend && .venv/bin/alembic revision --autogenerate -m "..."` then review; `alembic upgrade head`
- Demo data: `python -m app.cli seed-demo` (purges and recreates only demo organisations)

## Non-negotiable rules (from the product brief)
- Money: integer cents only (`core/money.py`). Never floats.
- Time: store UTC; keep source raw time, source time, ingestion time and normalised time separately. Display Australia/Sydney.
- `transaction_events`, `audit_logs`, `exception_reviews` are append-only (DB trigger). Purges need `SET LOCAL storevision.allow_purge='on'`.
- Never fabricate POS events. Derived events must come from fields of a real record and set `derived=True`.
- Exceptions are prompts for review, never findings. Never call flagged value "loss". No employee guilt scores. Adverse status requires `exceptions.finalize` permission + notes.
- No facial recognition, biometrics, emotion recognition, cross-camera identity, or default audio.
- Never return or log camera/POS credentials; RTSP URLs are stored encrypted and stripped of userinfo.
- Every query must be scoped by `Scope` (org + location ids); out-of-scope objects return 404.
- Don't mark a feature complete until it is implemented and tested. Update docs/PROGRESS.md.
- Ask the user before connecting to production systems, importing real employee data, incurring costs or exposing services.

## Gotchas
- Logging redaction (`core/logging.py`) collapses args except for `uvicorn.access` (its formatter unpacks args).
- `next start` warns under `output: standalone`; use `node .next/standalone/server.js` after copying `.next/static`.
- Docker is not available in the original dev container, so docker-compose was written but not executed there.
