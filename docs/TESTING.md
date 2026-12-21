# Testing

## Running

```bash
./scripts/test.sh
```

Runs the backend suite (pytest) and the frontend type-check. Backend tests need PostgreSQL with a `storevision_test`
database owned by `storevision`; the test session **drops and recreates its `public` schema** and runs all Alembic migrations,
so tests also verify the migrations. Override with `SV_TEST_DATABASE_URL`. Redis is optional (the rate limiter falls back to memory).

**Video tests** run against a real MediaMTX relay and FFmpeg when both are available. Put `mediamtx` on `PATH`, or set
`SV_TEST_MEDIAMTX_BIN=/path/to/mediamtx`; `ffmpeg`/`ffprobe` must be on `PATH`. The tests pick free ports, record into a
temporary directory with 4-second segments, and stop the relay afterwards. Without a relay they are skipped, and the
reason is shown.

```bash
SV_TEST_MEDIAMTX_BIN=/opt/mediamtx/mediamtx backend/.venv/bin/pytest -q backend/tests/test_media.py
```

Media end-to-end check: needs a running stack with the relay configured and demo data. It covers live tiles playing,
recorded playback and clip export.

```bash
cd frontend && SV_BASE_URL=http://localhost:3000 node e2e/media.js /tmp/sv-shots
```

End-to-end smoke test (needs a running stack with demo data, `playwright` and Chromium):

```bash
cd frontend && SV_BASE_URL=http://localhost:3000 node e2e/smoke.js /tmp/sv-shots
```

Investigations end-to-end check (no relay needed). Give it an exception whose location has a ready saved clip; the
clip can be made with FFmpeg as in `tests/test_investigations.py::_make_clip`. It covers starting a case from the
exception, adding a note and a clip, drawing a redaction region, exporting a package, creating a passcode share link,
downloading it anonymously (a wrong passcode first), resolving with a finding, and the Reports comparison. It also checks
the package contents.

```bash
cd frontend && SV_BASE_URL=http://localhost:3000 SV_E2E_EXCEPTION_ID=<id> node e2e/investigations.js /tmp/sv-shots
```

Analytics end-to-end check (needs the models: `scripts/fetch-models.sh yolox_tiny yunet test_image`). It uses
`e2e/analytics_fixture.py` to add synthetic recordings (a photo of a person sliding across a grey frame) to the first demo
camera. It enables analytics through the acknowledgement dialog, draws a queue area and a counting line, analyses the
recordings, then checks the overview (line entries ≥ 1), detections, the playback deep link and motion search. The deep
link needs the relay configured; the rest does not.

```bash
cd frontend && SV_BASE_URL=http://localhost:3000 node e2e/analytics.js /tmp/sv-shots
```

**Cash drawer tests** in `test_drawer.py` (FFmpeg only, no models): the opening state machine (blips ignored, short dips
don't split, carry-over), lighting changes ignored, and a synthetic POS-camera video with two openings: nothing is
judged until the POS reports past them, then the one with a sale is matched and the other flagged once (register clock
offset applied; the exception's footage seeks to the opening). Matching uses only the drawer's own tills and only
cash (or unknown-payment) sales within 20 s; the trained-model loader refuses anything but numpy arrays. Also
`analytics-keep-only` and `drawer-zone`. Drawer timing: the gap estimator (finds +35 s, refuses chance-only data
and too few openings); openings wait until the timing is known; flags raised at the wrong timing are closed with an
automatic review note when the gap is measured, a reviewed flag is kept, and only true no-sale openings stay flagged.

**Analytics tests** in `test_analytics.py`: the opt-in, scope, motion and failure tests need only FFmpeg; the counting,
after-hours and face-blur tests skip unless the models and the test image are in `backend/data/models` (or
`SV_MODELS_DIR`).

The smoke test logs in as the demo owner, opens all 13 pages, opens a transaction with the keyboard and an exception, and fails on any
browser console error or API response ≥ 400.

## Recording schedule and storage guard (2026-12-16)

- `tests/test_recording_storage.py` (7 tests) covers:
  - trading-hour windows with margin, overnight spans, `24:00`, the daylight-saving start date, and no hours set;
  - the schedule's effect on the relay `record` flag and on health (paused is not degraded);
  - the storage cap deleting the oldest footage but never held footage;
  - the low-free-space path, and the nothing-deletable shortfall;
  - the API fields and permissions.
- Full backend suite with a real MediaMTX: **94 passed**.
- Real-relay check (script, not committed): a trading-hours camera had `record=false` and wrote no files while closed.
  After the hours were changed it was replaced with `record=true` and wrote segments; a second reconcile was a no-op.

## Email report import (2026-12-16)

`test_email_import.py` runs against a real IMAP server: [pymap](https://github.com/icgood/pymap) (MIT, test-only, not
shipped) with a self-signed certificate that the client verifies. Put `pymap` on `PATH` or set `SV_TEST_PYMAP_BIN`
(`python -m venv /tmp/pymap && /tmp/pymap/bin/pip install pymap`); `openssl` is also needed. Skipped otherwise.

- `test_email_import.py`: **4 passed** (attachments and zipped CSVs imported once, sender filter, mailbox untouched,
  wrong password and untrusted certificate refused with a plain reason, a failing mailbox recorded once, validation).
- `e2e/email.js` passed: create the email source, wrong then right mailbox password, **Check now** imports both reports.

```bash
# test mailbox on :11432 with the fixture emails; the API must trust its certificate (SSL_CERT_FILE)
pymap --host 127.0.0.1 --port 11432 --cert c.pem --key k.pem dict --demo-user reports@demo.test --demo-password app-pass-0123 &
python3 frontend/e2e/email_fixture.py localhost 11432 reports@demo.test app-pass-0123 c.pem
cd frontend && SV_BASE_URL=http://localhost:3000 SV_E2E_IMAP_PORT=11432 node e2e/email.js /tmp/sv-shots
```

## Lightspeed O-Series import (2026-12-16)

- Backend without a relay: **75 passed**, 11 skipped (with rule Q). `e2e/lightspeed.js` and `e2e/smoke.js` passed.
- One real trading day of the business's exports imported in a throwaway test organisation: 449 + 5 rows, 0 failures.

```bash
cd frontend && SV_BASE_URL=http://localhost:3000 node e2e/lightspeed.js /tmp/sv-shots
```

## Phase 4 results (2026-12-16)

- Backend: **78 passed** with MediaMTX v1.22.1, FFmpeg and the models; without a relay, 67 passed and 11 skipped
- Frontend: `tsc --noEmit` clean; `next build` succeeds (16 routes)
- E2E: `e2e/analytics.js` passed (3 synthetic recordings analysed, 3 line entries, person detections at 86%, deep link
  selects the camera, motion search finds the periods). `e2e/investigations.js` passed with automatic face blurring
  ticked. `e2e/smoke.js` passed.

## Phase 3 results (2026-12-15)

- Backend: **70 passed** with MediaMTX v1.22.1 and FFmpeg; without a relay, 59 passed and 11 skipped
- Frontend: `tsc --noEmit` clean; `next build` succeeds (16 routes, including the public share page)
- E2E smoke: passed. Investigations E2E (`e2e/investigations.js`): passed. The shared and the directly downloaded
  package were byte-identical, and all 10 files matched their manifest SHA-256.

## Phase 2 results (2026-12-15)

- Backend: **60 passed** with MediaMTX v1.22.1 and FFmpeg; without a relay, 49 passed and 11 skipped (pytest 8.3.4, PostgreSQL 16)
- Frontend: `tsc --noEmit` clean; `next build` succeeds (15 routes)
- E2E smoke: passed, no console or API errors
- Media E2E (`e2e/media.js`) against a local relay with the 6 demo cameras:
  - 4 live HLS tiles play;
  - recorded playback crosses a recording gap, which the player shows;
  - clip export joins the parts and states the gap;
  - the transaction evidence player seeks and saves a clip;
  - no API errors.
- Demo seed: 67,958 source rows → 18,855 transactions → 1,027 exceptions across 2 stores / 30 days in ~73 s

## Suites

| File | Covers |
|---|---|
| `test_money_time.py` | Cent parsing (floats and sub-cent rejected), GST half-up, AUD formatting, Sydney DST start gap (rejected) and end overlap (flagged), AU date formats, 23/25-hour local days |
| `test_lightspeed.py` | Lightspeed O-Series preset: claimed capabilities, Sales Feed sales and linked refunds (cents, UTC, terminal of the refund, tip in total), idempotent re-import, Deleted Orders → created + deleted with rule P (≥ $10), customer names never stored (raw rows, stored copies, preview), wrong file rejected, bad rows reported, folder import, built-in rules added to existing organisations on upgrade, repeated deletions grouped by register (rule Q), Insights "Today Hourly" look (new rows only on each hourly file, case-insensitive folder patterns) |
| `test_pos_import.py` | Import, idempotent re-import, deletion event preserved, append-only trigger, deleted cash order → exception, separate time fields, bad rows reported (never fabricated), final-only warning + rule gating, DST ambiguity flag, CSV preview mapping |
| `test_rules_and_review.py` | Exception dedupe on re-evaluation, aggregate rules fire once per window, trading hours, custom rule creation + strict validation (422), review workflow permissions and notes, normalised rates |
| `test_investigations.py` | AT8 (case with a transaction, exception and clip; exception moves to under investigation; assignee notified), evidence must match the case's location and the user's scope, notes append-only (DB trigger), findings need authority + summary and reopening needs a reason, retention holds follow open cases and are released on close, package contents and per-file SHA-256 (tampered clip → 409), share links (passcode, failures auto-revoke, download limit, expiry, revoke, token redacted from logs, unredacted acknowledgement), redacted derivative (audio removed, original unchanged, redacted-only package), demo cases visible, comparison report scoped with case losses separate |
| `test_video_sync.py` | Exception links to the register's cameras, seek uses register + camera offsets and calibration, missing/partial footage reported with gaps, unmapped register |
| `test_security.py` | Location permissions, cross-tenant 404s, CSRF, lockout + audit, camera credentials never returned, log redaction (incl. format args and access logs), audit scrubbing, webhook signatures/replay/dedupe, TOTP MFA, production secret guard |
| `test_media.py` (real relay) | Recording indexed (UTC segments, ffprobe durations) and audio stripped, camera password never in relay-facing responses/logs, health online, live HLS proxy requires a token for that camera and rewrites playlists, playback window enforced + coverage, MP4 export + manifest (AT9), audio needs legal acknowledgement, disconnected camera → offline + notification (AT14), export across a recording gap, relay restart → paths restored and recording resumes, idempotent reconcile (AT15), retention deletes expired segment files but keeps held ones |
| `test_media_units.py` | Segment file-name parsing, playlist token rewriting, RTSP credential encoding and URL rejection, relay config diffing |
| `test_analytics.py` | Geometry and the line counter (entry and exit, expired tracks), trading hours incl. midnight spans, opt-in needs the acknowledgement, scope (404) and permissions, motion search only in the chosen region, a missing file is recorded and not retried, people counted with queue length and wait estimate and line entries, after-hours alert with a face-blurred thumbnail plus notification and retention, automatic face blurring in redaction (faces changed, rest unchanged, no audio) |
| `test_reports_retention.py` | Daily exception report totals match the database; retention purges only expired, unheld data |

## Acceptance tests (brief §17)

| # | Test | Status | Where |
|---|---|---|---|
| 1 | Import a POS CSV file and persist transactions | ✅ Pass | `test_import_persists_transactions` |
| 2 | Import the same file twice without duplicates | ✅ Pass | `test_reimport_is_idempotent` |
| 3 | Preserve a transaction's subsequent deletion event | ✅ Pass | `test_deletion_event_preserved`, `test_event_log_is_append_only` |
| 4 | Trigger an exception from a deleted cash order | ✅ Pass | `test_deleted_cash_order_raises_exception` |
| 5 | Link the exception to the correct register camera | ✅ Pass | `test_exception_links_register_cameras` |
| 6 | Seek playback to the calibrated event timestamp | ✅ Pass (seek computation; evidence player seeks real footage, checked in media E2E) | `test_seek_uses_calibrated_offsets`, `e2e/media.js` |
| 7 | Detect and clearly report missing footage | ✅ Pass | `test_missing_and_partial_footage_reported` + UI state |
| 8 | Create an investigation and attach evidence | ✅ Pass | `test_create_investigation_and_attach_evidence`, `e2e/investigations.js` |
| 9 | Export a valid MP4 clip and evidence manifest | ✅ Pass (clip + manifest; evidence packages with per-file SHA-256 in Phase 3) | `test_clip_export_and_manifest`, `test_clip_across_recording_gap` |
| 10 | Enforce location-based permissions | ✅ Pass | `test_location_permissions` |
| 11 | Prevent cross-tenant data access | ✅ Pass | `test_cross_tenant_isolation` |
| 12 | Handle Sydney DST transitions | ✅ Pass | `test_dst_*`, `test_local_day_lengths_across_dst`, `test_ambiguous_dst_time_flagged` |
| 13 | Accurate daily exception report | ✅ Pass | `test_daily_exception_report_accuracy` |
| 14 | Detect a disconnected camera | ✅ Pass | `test_disconnected_camera_detected` |
| 15 | Recover after service restart | ✅ Pass for the media relay (paths restored, recording resumes, no duplicate segments); API/worker hold no state outside PostgreSQL/Valkey and imports are idempotent | `test_recovers_after_relay_restart` |
| 16 | Enforce configured retention rules | ✅ Pass | `test_retention_enforced` |
| 17 | Prevent secrets from appearing in logs | ✅ Pass | `test_secrets_redacted_from_logs`, `test_audit_details_are_scrubbed` |

Also required by the brief: timezone handling ✅, currency calculations ✅, exception deduplication ✅.

## Not yet automated

- Frontend unit/component tests (only type-check + E2E smoke)
- Docker Compose build/run, including the `bluenviron/mediamtx:1.22.1-ffmpeg` image (Docker is unavailable in the development container, see PROGRESS.md)
- Analytics accuracy on real store footage (tests use a synthetic scene built from one photo)
- Real IP cameras/NVRs (tests use FFmpeg publishers with H.264 + AAC as stand-ins)
- Browsers other than Chromium; Safari's native-HLS path
- Celery worker/beat in non-eager mode
- Load testing beyond the 30-day demo dataset
