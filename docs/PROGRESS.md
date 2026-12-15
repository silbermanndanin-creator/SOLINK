# Progress

_Last updated: 2026-12-15 — end of Phase 3._

## Current state

**Phases 1, 2 and 3 are complete and validated.** Phase 4 (on-premises computer vision) has not started. Branch:
`claude/happy-cannon-5psyxz`. Phase 1 merged in PR #1, Phase 2 in PR #2.

### Phase 3 — implemented and tested
- **Cases** (`/api/investigations`, Investigations page): reference `INV-YYYY-NNNNN`; title, description, priority,
  location, assignee (only active users with `investigations.view` and access to the location; they are notified).
  - Evidence: transactions, exceptions and saved clips from the case's location, added from the case or with
    *Add to investigation* on the transaction and exception panes. Linking an unreviewed exception records a review
    moving it to *under investigation*. Removal keeps the link with who, when and a reason.
  - Notes are append-only (DB trigger).
  - Status: open ⇄ in review → resolved → closed, with reopening. Resolving needs a finding (legitimate, operational
    error, substantiated policy breach, insufficient evidence) and a summary; a breach finding needs
    `exceptions.finalize`; a substantiated loss can only be recorded with it. Reopening needs a reason.
  - History (chain of custody) from the audit log, shown in the case and copied into packages.
- **Retention holds**: clips, their originals, segments overlapping them and segments in linked transactions' evidence
  windows are held while a case is open, in review or resolved; released on close. Retention skips held clips.
- **Evidence packages**: zip with case.json, POS transactions and every event timestamp (raw, source, ingested,
  normalised; CSV too), exceptions with review history, camera details, original and/or redacted clips with their
  manifests, notes (optional), chain of custody, README and a manifest with SHA-256 for every file. Clip hashes are
  verified first (mismatch → 409, audited). Redacted-only packages are possible. The export purpose is recorded.
- **Share links**: expiring (≤ 168 h), download-limited (≤ 20), optional Argon2 passcode (5 failures revoke), revocable;
  the token is stored hashed and shown once; unredacted footage needs an acknowledgement; public page
  `/share/evidence/<token>` with per-IP rate limit; every download audited; token redacted from logs.
- **Redaction**: draw rectangles on a clip, blur or solid box, with a reason → new clip (H.264, audio removed) with a
  derivative manifest pointing at the original and its SHA-256. The original is never changed.
- **Reports**: investigation summary in daily and weekly reports (case losses separate from exception losses);
  location comparison across accessible locations (`/api/reports/comparison`, JSON or CSV, on the Reports page).
- Notifications, dedupe, cooldown, acknowledgement, escalation and scheduled daily and weekly reports existed from
  Phase 1; Phase 3 adds case-assignment notifications.
- Migration `0005` (new columns, `evidence_share_links`, notes trigger). Version 0.3.0.

### Phase 3 test results
- `pytest` with a real relay: **70 passed**; without: 59 passed, 11 skipped. 10 new tests in `test_investigations.py`.
- `tsc --noEmit` clean; `next build` OK (16 routes).
- `e2e/investigations.js` passed against the demo org (case from an exception, note, clip, redaction drawn in the
  browser, package, share link with wrong then right passcode, anonymous download, finding, reports). The shared zip was
  identical to the direct download and all 10 manifest hashes verified. `e2e/smoke.js` passed.
- **Acceptance test 8 now passes. All 17 acceptance tests pass.**

### Phase 3 bugs found and fixed
- Holds were not released on close (session autoflush is off). `refresh_holds` now flushes first.
- The export purpose was only in the audit log; it is now in the manifest too.

### Phase 2 — implemented and tested
- **Relay:** MediaMTX v1.22.1 (`deploy/mediamtx/mediamtx.yml`):
  - internal only, password-protected, publishing only from localhost;
  - the API owns the `cam-<id>` paths through the Control API, with idempotent reconcile and restore after a relay restart;
  - camera credentials are URL-encoded server-side and never leave the API/relay.
- **Audio:** stripped by default (an FFmpeg `-map 0:v:0 -c copy` republisher). Enabling it needs a legal acknowledgement.
- **Simulated cameras:** real synthetic streams (FFmpeg test pattern in the relay). Demo cameras use the same pipeline.
- **Recording:** continuous fMP4 segments (`SV_RECORD_SEGMENT_SECONDS`, default 300).
  - A filesystem scan indexes them into `video_segments`; the scan is idempotent, uses ffprobe durations, and stores the
    growing segment as incomplete, finalising it later.
  - Retention deletes expired files and respects holds.
- **Health:** `media-maintenance` (Celery beat every 60 s; `python -m app.cli media-maintenance --loop N` without Celery)
  sets online / degraded / offline / unknown, adds health events, and sends de-duplicated notifications.
- **Media API** (`/api/media/*`):
  - per-camera session tokens: live, or playback limited to one window of at most 6 hours;
  - HLS proxy with playlist token rewriting;
  - fMP4 playback proxy, with recorded spans taken live from the relay;
  - recordings timeline;
  - clip export: stream-copy MP4, spans joined across gaps, SHA-256, and a JSON manifest with POS context, clip layout,
    coverage and a "not a finding" notice; a window with no footage gives 409 `missing_source`;
  - clip list, download and manifest, all audited;
  - relay sync.
- `PATCH /api/cameras/{id}` (enable, recording, audio, credentials, streams); stream URLs are shown only to `cameras.manage`.
- **UI:**
  - Live Cameras grid (1/4/9, enlarge, token refresh, retry);
  - Video Playback (24 h timeline with gaps and exception ticks, span-by-span player that shows skipped gaps, export,
    saved clips);
  - evidence player in transactions and exceptions (seek, Save clip, *Event happens here* calibration);
  - camera controls on Locations.
- **Compose:** `mediamtx` service (`bluenviron/mediamtx:1.22.1-ffmpeg`, non-root uid 10001), a `recordings` volume shared
  with api/worker, and a `recordings-init` chown job. `SV_MEDIA_RELAY_PASSWORD` is in `.env.example` and the secret
  generator.

### Phase 2 test results
- `pytest` with a real relay (`SV_TEST_MEDIAMTX_BIN`): **60 passed**. Without a relay: 49 passed, 11 skipped (with reason).
- `tsc --noEmit` clean; `next build` OK.
- Media E2E (`frontend/e2e/media.js`) plus a manual Playwright pass against a local relay and the demo org:
  - live tiles play;
  - playback crosses a gap;
  - exports succeed;
  - the transaction evidence player plays at the seek time and saves a clip;
  - no API errors.
- Acceptance tests 9 (MP4 + manifest), 14 (disconnected camera) and 15 (relay restart recovery) now pass. All of 1–7 and
  9–17 pass; 8 is Phase 3.

### Bugs found and fixed during the Phase 2 E2E
- Reconcile treated `60s` and `1m0s` as different and restarted every camera path on each run, which caused recording
  gaps. Durations are now normalised, and there is a unit test.
- MediaMTX `/get` stops at the first gap, which truncated exports and playback. Export and playback now work span by span.
- The player rounded span starts to milliseconds, landing before the recording (404). Exact start strings are now used.
- Clip joining failed when `SV_DATA_DIR` was relative. Absolute paths are now used.

### Phase 1 (unchanged, see git history for detail)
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

### Phase 1 test results (at merge)
- `pytest`: **45 passed**
- `tsc --noEmit`: clean; `next build`: OK
- E2E smoke (`frontend/e2e/smoke.js`): passed, no console/API errors
- Acceptance tests: 1–7, 10–13, 16, 17 pass; 8, 9, 14 pending (Phases 2–3); 15 partial. Details in TESTING.md

### Not verified in this environment
- **Real IP cameras/NVRs.** Cameras were simulated by FFmpeg RTSP publishers (H.264 + AAC) and the relay's test pattern.
- **The `bluenviron/mediamtx:1.22.1-ffmpeg` image** (tag naming follows upstream's `-ffmpeg` variants but was not pulled
  here) and running it as uid 10001 with the chowned volume. Development used a binary built from source at v1.22.1.
- Safari's native HLS path and browsers other than Chromium.
- **Docker Compose was written but not run** (no Docker daemon in the development container). First real `docker compose up --build`
  must be watched; likely fixes are small (paths, permissions on `/data`).
- Celery worker/beat in non-eager mode with Valkey; SMTP delivery against a real server.
- REST and read-only SQL adapters against real systems (unit-level only).

## Known limitations / defects
- Live view is HLS (about 2–6 s latency); no WebRTC. No ONVIF discovery. Only each camera's `main` stream is relayed.
- H.265 is recorded as received; browsers without HEVC support cannot play it (no transcoding).
- The newest ~60 s of footage may not be in the DB index yet, so the evidence panel coverage lags slightly. Playback and
  export ask the relay directly and are not affected.
- Joined clips play back to back across gaps; the gaps are documented in the manifest (`clip_layout`) and not padded.
- The demo has no historical footage. Demo cameras record a test pattern from the moment the relay starts.
- Redaction is manual: rectangles apply to the whole clip (no time ranges or tracking) and there is **no automatic face
  blurring**, which needs a detector (Phase 4). Redacted copies are re-encoded, so they are not bit-identical to the source.
- No PDF reports or case summaries; packages are zip + JSON/CSV. Evidence is stored on local disk, not object storage
  with object lock.
- Share links only work for recipients who can reach the web app (see DEPLOYMENT.md); nothing is exposed by default.
- No per-user notification preferences or webhook notification channel.
- No CSP header yet; no SSO; no frontend unit tests.
- Date inputs use the browser's locale format (e.g. mm/dd/yyyy in an en-US browser); displayed dates are always en-AU.
- Exceptions table becomes cramped when the review pane is open on narrow screens.
- RESEARCH.md could not read the reference product's site, ONVIF or ONNX Runtime (network policy). Those sections are assumptions.

## Pending real-world information
- POS vendor/version and its documented export or API; whether deleted orders and line voids are exported
- Camera/NVR make, model, RTSP paths, codecs; network layout
- Host hardware; remote-access method (VPN/tunnel); SMTP relay
- Legal review per COMPLIANCE.md before any real deployment
- Explicit authorisation before connecting to production POS/cameras or importing real employee data

## Next steps (Phase 4 — on-premises computer vision, opt-in)
1. Licence review of the runtime (ONNX Runtime) and detection models before including them.
2. Motion search on recordings; anonymous person/vehicle detection on sub-streams; people counting, queue length,
   after-hours presence alerts. Optional automatic face blurring for redaction, built on the same detector.
3. Hard exclusions remain: no facial recognition, biometrics, emotion recognition, cross-camera identity or person scores.
4. Still outstanding: PDF case summaries, APP 12/13 request workflow, surveillance-notice tracking; run Compose on a
   Docker host; test with real cameras/NVR and POS once details are provided and use is authorised.
