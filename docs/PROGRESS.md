# Progress

_Last updated: 2026-12-15 — end of Phase 1._

## Current state

**Phase 1 is complete and validated.** Phase 2 (video) has not started. Branch: `claude/happy-cannon-5psyxz`.

### Implemented and tested
- Backend: FastAPI app (68 API operations on 59 paths), 41-table schema, 3 Alembic migrations, append-only triggers
- Auth: Argon2id, lockout, rate limits, TOTP MFA, cookie sessions + CSRF, bearer tokens, admin password reset/unlock
- RBAC: 22 permissions, 4 default roles, per-location access, tenant isolation (404 on out-of-scope)
- POS: canonical event model; adapters csv / folder / webhook (HMAC + replay window) / REST / read-only SQL / simulator;
  CSV wizard (preview, suggested mapping, value maps, validation, import, retry); raw records kept separately; dedupe;
  order-independent projection; DST handling; final-only warning and capability gating
- Rules: 15 built-ins (A–O), strict JSON rule schema, builder UI, dry-run, scoring with breakdown, data completeness,
  dedupe/cooldown, normalised rates per 100 transactions
- Review: 6 statuses, notes, adverse status restricted to `exceptions.finalize`, substantiated loss recorded separately
- Transaction↔video: register↔camera mappings with offsets and pre/post windows, calibration samples (median of last 10),
  sync confidence, coverage + gaps from `video_segments`, explicit missing states (no footage / no camera linked)
- UI: 12-section sidebar, light/dark, overview, transactions (17 filters, saved searches, CSV export, keyboard shortcuts),
  exceptions (queue, rates, review pane), rule builder, integrations + CSV wizard, locations/registers/cameras/calibration,
  reports, alerts, settings (MFA, password, users, retention, audit log, demo reset); planned modules shown as such
- Alerts and reports: in-app notifications with cooldowns, SMTP email, daily exception report (JSON/text), scheduled reports
- Retention: per-type policies, enforcement job, holds respected
- Audit log, log redaction, encrypted credentials, production configuration guard
- Demo: labelled synthetic org (2 stores, 5 registers, 6 cameras, 30 days, ~18.9k transactions, ~1k exceptions), resettable
- Deployment: Dockerfiles, Compose (db, valkey, api, worker, beat, web), `.env.example`, secret generator, backup/restore,
  dev setup/run/test scripts, OpenAPI export (`docs/openapi.json`)

### Test results
- `pytest`: **45 passed**
- `tsc --noEmit`: clean; `next build`: OK
- E2E smoke (`frontend/e2e/smoke.js`): passed, no console/API errors
- Acceptance tests: 1–7, 10–13, 16, 17 pass; 8, 9, 14 pending (Phases 2–3); 15 partial. Details in TESTING.md

### Not verified in this environment
- **Docker Compose was written but not run** (no Docker daemon in the development container). First real `docker compose up --build`
  must be watched; likely fixes are small (paths, permissions on `/data`).
- Celery worker/beat in non-eager mode with Valkey; SMTP delivery against a real server.
- REST and read-only SQL adapters against real systems (unit-level only).

## Known limitations / defects
- No live video, recording, playback or MP4 export (Phase 2). Evidence panels compute windows and state that footage is missing.
- Camera health is stored/displayed but not actively probed (Phase 2).
- Investigations: tables exist, no API/UI (Phase 3). Demo seed creates two sample investigations that are not yet visible.
- No CSP header yet; no SSO; no frontend unit tests; no automated restart-recovery test.
- Date inputs use the browser's locale format (e.g. mm/dd/yyyy in an en-US browser); displayed dates are always en-AU.
- Exceptions table becomes cramped when the review pane is open on narrow screens.
- RESEARCH.md could not read the reference product's site, ONVIF or ONNX Runtime (network policy). Those sections are assumptions.

## Pending real-world information
- POS vendor/version and its documented export or API; whether deleted orders and line voids are exported
- Camera/NVR make, model, RTSP paths, codecs; network layout
- Host hardware; remote-access method (VPN/tunnel); SMTP relay
- Legal review per COMPLIANCE.md before any real deployment
- Explicit authorisation before connecting to production POS/cameras or importing real employee data

## Next steps (Phase 2)
1. Add MediaMTX to Compose; camera onboarding → MediaMTX paths via Control API; JWT auth for viewers
2. Live view page (WebRTC with HLS fallback), camera grid
3. Recording to fMP4 + segment indexer → `video_segments`; storage/retention enforcement on real files
4. Player in the evidence panel seeking to the computed time; calibrate-from-player
5. MP4 clip export (FFmpeg remux) with SHA-256
6. Camera health probe + offline alerts (AT14); restart recovery test (AT15)
7. Run Compose end to end on a machine with Docker; fix anything found
