# CLAUDE.md — working notes for AI assistants on this repo

StoreVision: self-hosted POS-exception + CCTV loss-prevention app. Clean-room; never copy proprietary code/branding/APIs.
Current state and next steps live in **docs/PROGRESS.md** — read it first and keep it updated at the end of every work session.

## Layout
- `backend/` FastAPI + SQLAlchemy 2 + Alembic + Celery. Entry `app/main.py`. CLI `python -m app.cli`.
  - `app/pos/` canonical events, CSV mapping (`mapping.py`), ingestion/projection (`ingest.py`), adapters, importer;
    `lightspeed.py` preset for the business's POS (Lightspeed O-Series Sales Feed + Deleted Orders CSV reports, no API)
    received by upload, a watched folder, or a mailbox (`EmailInboxAdapter`: IMAP, read-only, scheduled report emails)
  - `app/rules/` rule schema (strict pydantic), built-in rules A–O, evaluation engine
  - `app/services/` playback sync, media relay (`media.py`: MediaMTX paths, segment index, health), analytics, notifications, reports, retention, audit
  - `app/seed/` demo simulator (`simulator.py`) and demo org (`demo.py`)
  - `app/api/media.py` video sessions/tokens, HLS + playback proxy, clip export + manifest
  - `app/api/investigations.py` + `services/investigations.py` cases, evidence links, findings, retention holds (`refresh_holds`)
  - `app/api/evidence.py` + `services/evidence.py` evidence zip packages, share links (public `/api/share/evidence/{token}`);
    `services/redaction.py` FFmpeg blur/box derivatives, optional automatic face blur (originals never modified)
  - `app/api/analytics.py` + `services/vision.py` opt-in on-premises analytics: models (pinned SHA-256, `fetch-models`),
    motion index, YOLOX detector (ONNX Runtime), zones, per-minute samples, presence events, after-hours alerts, `run_analysis`
  - `tests/` pytest against real PostgreSQL (`storevision_test`, schema recreated per run); `test_media.py` needs a real
    `mediamtx` (set `SV_TEST_MEDIAMTX_BIN`) + ffmpeg, else skips; `test_email_import.py` needs `pymap`
    (`SV_TEST_PYMAP_BIN`) + openssl, else skips
- `frontend/` Next.js 15 app router, Tailwind, hand-written shadcn-style UI in `components/ui`. `/api/*` is proxied to the backend.
- `deploy/mediamtx/mediamtx.yml` relay config (paths are added at runtime by the API, `paths: {}`).
- `docs/` all project documentation. `scripts/` setup, run, test, backup/restore.

## Commands
- Tests: `cd backend && .venv/bin/pytest -q` (needs PostgreSQL + `storevision_test` DB); frontend `cd frontend && npx tsc --noEmit && npm run build`
- Migrations: `cd backend && .venv/bin/alembic revision --autogenerate -m "..."` then review; `alembic upgrade head`
- Demo data: `python -m app.cli seed-demo` (purges and recreates only demo organisations)

## Non-negotiable rules (from the product brief)
- Money: integer cents only (`core/money.py`). Never floats.
- Time: store UTC; keep source raw time, source time, ingestion time and normalised time separately. Display Australia/Sydney.
- `transaction_events`, `audit_logs`, `exception_reviews`, `investigation_notes` are append-only (DB trigger). Purges need `SET LOCAL storevision.allow_purge='on'`.
- Never fabricate POS events. Derived events must come from fields of a real record and set `derived=True`.
- Exceptions are prompts for review, never findings. Never call flagged value "loss". No employee guilt scores. Adverse status requires `exceptions.finalize` permission + notes.
- No facial recognition, biometrics, emotion recognition, cross-camera identity, or default audio.
- Never return or log camera/POS credentials; RTSP URLs are stored encrypted and stripped of userinfo.
- Every query must be scoped by `Scope` (org + location ids); out-of-scope objects return 404.
- Don't mark a feature complete until it is implemented and tested. Update docs/PROGRESS.md.
- Ask the user before connecting to production systems, importing real employee data, incurring costs or exposing services.

## Gotchas
- Sessions use `autoflush=False`: flush before queries that must see pending changes (e.g. `refresh_holds`).
- Evidence manifests are hashed once written; add fields before writing, never after.
- MediaMTX: `/get` on the playback server stops at the first recording gap, so play/export span by span (`relay_spans`).
  Its API echoes durations in Go format (`60s` → `1m0s`, `0s` → `""`); `_norm` compares them, otherwise every reconcile
  replaces (restarts) camera paths. Pass span starts with microseconds; rounding down to ms lands before the recording (404).
- Release downloads from GitHub may be blocked in the dev container; MediaMTX was built from source (tag v1.22.1, Go).
- Logging redaction (`core/logging.py`) collapses args except for `uvicorn.access` (its formatter unpacks args).
- `next start` warns under `output: standalone`; use `node .next/standalone/server.js` after copying `.next/static`.
- Analytics models live in `backend/data/models` (gitignored); `scripts/fetch-models.sh yolox_tiny yunet test_image`
  before running `test_analytics.py` or `e2e/analytics.js`. `test_image` is test-only (OpenCV sample), never ship it.
  Only segments starting after `cameras.analytics_ack_at` are analysed. Never add recognition/embeddings.
- FFmpeg `drawbox` ignores `t` in x/y; animate test videos with `overlay=x='…t…'` instead.
- New built-in rules/retention types reach existing orgs only through `ensure_reference_data` (`init-reference`).
- Lightspeed exports contain customer names: `lightspeed.minimise` must run before anything is stored. Never commit the
  business's real exports; tests use synthetic rows in the same layout.
- MediaMTX substitutes `$VARS` inside `runOnInit` strings (unknown ones become empty), so shell logic lives in
  `deploy/mediamtx/sv-pull.sh` (camera pull with login-lockout-safe backoff), not inline. Tests set `SV_MEDIA_PULL_SCRIPT`.
- Docker: start `dockerd` in the dev container if needed. Its proxy blocks deb.debian.org, so `apt-get` in image builds
  fails there (not on real hosts); test images must work around that in a scratch copy, never in the committed Dockerfiles.
  Tests run Celery eagerly, so worker/broker problems (e.g. the kombu/redis-py pin) only show when the stack runs.
