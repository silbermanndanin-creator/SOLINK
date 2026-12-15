# Testing

## Running

```bash
./scripts/test.sh
```

Runs the backend suite (pytest) and the frontend type-check. Backend tests need PostgreSQL with a `storevision_test`
database owned by `storevision`; the test session **drops and recreates its `public` schema** and runs all Alembic migrations,
so tests also verify the migrations. Override with `SV_TEST_DATABASE_URL`. Redis is optional (the rate limiter falls back to memory).

End-to-end smoke test (needs a running stack with demo data, `playwright` and Chromium):

```bash
cd frontend && SV_BASE_URL=http://localhost:3000 node e2e/smoke.js /tmp/sv-shots
```

It logs in as the demo owner, opens all 13 pages, opens a transaction with the keyboard and an exception, and fails on any
browser console error or API response ≥ 400.

## Latest results (2026-12-15)

- Backend: **45 passed** (pytest 8.3.4, PostgreSQL 16)
- Frontend: `tsc --noEmit` clean; `next build` succeeds (15 routes)
- E2E smoke: passed, no console or API errors
- Demo seed: 67,958 source rows → 18,855 transactions → 1,027 exceptions across 2 stores / 30 days in ~73 s

## Suites

| File | Covers |
|---|---|
| `test_money_time.py` | Cent parsing (floats and sub-cent rejected), GST half-up, AUD formatting, Sydney DST start gap (rejected) and end overlap (flagged), AU date formats, 23/25-hour local days |
| `test_pos_import.py` | Import, idempotent re-import, deletion event preserved, append-only trigger, deleted cash order → exception, separate time fields, bad rows reported (never fabricated), final-only warning + rule gating, DST ambiguity flag, CSV preview mapping |
| `test_rules_and_review.py` | Exception dedupe on re-evaluation, aggregate rules fire once per window, trading hours, custom rule creation + strict validation (422), review workflow permissions and notes, normalised rates |
| `test_video_sync.py` | Exception links to the register's cameras, seek uses register + camera offsets and calibration, missing/partial footage reported with gaps, unmapped register |
| `test_security.py` | Location permissions, cross-tenant 404s, CSRF, lockout + audit, camera credentials never returned, log redaction (incl. format args and access logs), audit scrubbing, webhook signatures/replay/dedupe, TOTP MFA, production secret guard |
| `test_reports_retention.py` | Daily exception report totals match the database; retention purges only expired, unheld data |

## Acceptance tests (brief §17)

| # | Test | Status | Where |
|---|---|---|---|
| 1 | Import a POS CSV file and persist transactions | ✅ Pass | `test_import_persists_transactions` |
| 2 | Import the same file twice without duplicates | ✅ Pass | `test_reimport_is_idempotent` |
| 3 | Preserve a transaction's subsequent deletion event | ✅ Pass | `test_deletion_event_preserved`, `test_event_log_is_append_only` |
| 4 | Trigger an exception from a deleted cash order | ✅ Pass | `test_deleted_cash_order_raises_exception` |
| 5 | Link the exception to the correct register camera | ✅ Pass | `test_exception_links_register_cameras` |
| 6 | Seek playback to the calibrated event timestamp | ✅ Pass (seek computation; actual video playback is Phase 2) | `test_seek_uses_calibrated_offsets` |
| 7 | Detect and clearly report missing footage | ✅ Pass | `test_missing_and_partial_footage_reported` + UI state |
| 8 | Create an investigation and attach evidence | ⏳ Phase 3 (tables exist; API/UI not built) | — |
| 9 | Export a valid MP4 clip and evidence manifest | ⏳ Phase 2/3 | — |
| 10 | Enforce location-based permissions | ✅ Pass | `test_location_permissions` |
| 11 | Prevent cross-tenant data access | ✅ Pass | `test_cross_tenant_isolation` |
| 12 | Handle Sydney DST transitions | ✅ Pass | `test_dst_*`, `test_local_day_lengths_across_dst`, `test_ambiguous_dst_time_flagged` |
| 13 | Accurate daily exception report | ✅ Pass | `test_daily_exception_report_accuracy` |
| 14 | Detect a disconnected camera | ⏳ Phase 2 (health events stored/displayed; no active probe yet) | — |
| 15 | Recover after service restart | ⚠️ Partial: state is fully in PostgreSQL and imports are idempotent/retryable; no automated restart test yet. Media relay recovery is Phase 2 | — |
| 16 | Enforce configured retention rules | ✅ Pass | `test_retention_enforced` |
| 17 | Prevent secrets from appearing in logs | ✅ Pass | `test_secrets_redacted_from_logs`, `test_audit_details_are_scrubbed` |

Also required by the brief: timezone handling ✅, currency calculations ✅, exception deduplication ✅.

## Not yet automated

- Frontend unit/component tests (only type-check + E2E smoke)
- Docker Compose build/run (Docker is unavailable in the development container — see PROGRESS.md)
- Celery worker/beat in non-eager mode
- Load testing beyond the 30-day demo dataset
