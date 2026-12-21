# Database

PostgreSQL 16, managed with Alembic (`backend/alembic/versions`). 41 tables. All timestamps are `timestamptz` stored in UTC.
All money is `BIGINT` cents. Every tenant table has `organisation_id`; most also have `location_id`.

## Migrations

| Revision | Purpose |
|---|---|
| 0001_initial_schema | All tables |
| 0002_append_only_guards | `sv_append_only_guard()` trigger on `transaction_events`, `exception_reviews`, `audit_logs` |
| 0003_widen_job_status | `pos_import_jobs.status` → `varchar(30)` |
| 0004_video_relay_and_clips | Relay paths, segment index, clip manifests |
| 0005_investigations_and_evidence_sharing | Cases, evidence links, notes trigger, exports, share links |
| 0006_video_analytics | Camera analytics opt-in columns, zone `enabled`, segment analysis state, `motion_index`, `analytics_samples`, detection review columns |
| 0007_record_schedule | `cameras.record_schedule` (`always` \| `trading_hours`) |

```bash
cd backend && .venv/bin/alembic upgrade head
```

## Append-only guarantee

The trigger rejects `UPDATE` and `DELETE` on the guarded tables unless the transaction has run
`SET LOCAL storevision.allow_purge = 'on'`. Only demo reset (which deletes whole demonstration organisations) and the raw-POS
retention purge set it. Retention policies never purge transaction events, exception reviews or audit logs. Video segments
flagged `retention_hold` and saved clips without an expiry are kept. Clips and segments linked to an open, in-review or resolved
investigation are held automatically (`saved_clips.retention_hold`, `video_segments.retention_hold`); holds are recomputed
when evidence or case status changes and released when the case is closed. `investigation_notes` is also append-only.
Corrections are recorded as new rows.

## Tables by area

**Tenancy & access** — `organisations`, `locations` (IANA timezone, trading hours JSON, `is_demo`), `permissions`, `roles`,
`role_permissions`, `users` (Argon2 hash, TOTP secret encrypted, lockout counters), `user_location_access`, `user_sessions`
(SHA-256 of the token only).

**POS** — `pos_integrations` (type, mapping config, declared capabilities, `export_mode` final_only|event_stream, encrypted
secrets), `pos_import_jobs`, `raw_pos_records` (unmodified source row + hash, kept separately from normalised data),
`transactions` (projected state), `transaction_items`, `transaction_events` (append-only, `dedupe_key` unique, four time
fields, `derived` flag, `raw_record_ids`), `payments`, `refunds`, `discounts`, `cash_drawer_events`,
`reconciliation_records`, `registers` (`clock_offset_seconds`).

**Video** — `cameras`, `camera_streams` (RTSP URL Fernet-encrypted, credentials stored separately, never returned),
`camera_health_events`, `camera_zones`, `register_camera_mappings` (`camera_offset_seconds`, `pre_seconds`, `post_seconds`,
`is_primary`), `clock_calibrations`, `video_segments` (`retention_hold`), `video_events`, `saved_clips`.

**Analytics** — `cameras` gains `analytics_enabled` (default false), `analytics_config` (JSON settings),
`analytics_ack_by`/`analytics_ack_at` (who acknowledged the privacy conditions, when). `camera_zones` (type occupancy |
queue | after_hours | counting_line | cash_drawer, normalised polygon or 2-point line, `config.in_side`; cash_drawer zones keep
`config.register_ids` (the tills the drawer serves), `config.reference` (server path of the shut crop, never returned by the API) and `config.reference_at`,
`config.timing` = `{offsets: {till id: gap s | null}, matched, openings, at, ready}` measured automatically, `enabled`).
`video_events.event_type` `drawer_open` (details: `still_open`, `max_changed`, `experimental`, `method` model | shut_picture, `pos_check` sale | not_cash | flagged once judged by rule R). `video_segments`
gains `analysed_at`, `analysis_version` (-1 = claimed) and `analysis_error`. `motion_index` (one per segment: sample
offsets, grid size, bit-packed cells, active fraction). `analytics_samples` (camera × zone × minute bucket; unique
`(camera_id, zone_key, bucket_start)`, zone_key 0 = whole picture; counts only). `video_events` (presence episodes:
type, zone, max count, confidence, thumbnail path) gains `segment_id`, `reviewed_by`, `reviewed_at`, `created_at`.
Retention types `analytics` (400 days) and `analytics_events` (90 days, thumbnails deleted with them).

**Exceptions** — `exception_rules` (JSON definition, version), `exception_events` (public id `EXC-XXXXXXXX`, score,
`score_breakdown`, `data_completeness`, `dedupe_key`, status), `exception_reviews` (append-only status history with notes,
reviewer, substantiated loss in cents).

**Cases** — `investigations` (reference `INV-YYYY-NNNNN`, status, priority, assignee, finding, substantiated loss in
cents, resolver), `investigation_evidence` (transaction, exception or clip; soft removal with reason),
`investigation_notes` (append-only), `evidence_exports` (zip path, SHA-256, manifest and its hash, options, whether it
contains redacted footage), `evidence_share_links` (token hash, recipient, purpose, expiry, download limit and count,
passcode hash, failed attempts, revocation). `saved_clips` gains `derivation` (redaction details) and `retention_hold`.

**Operations** — `notifications`, `report_schedules`, `audit_logs` (append-only, scrubbed details, IP, user agent),
`retention_policies`, `saved_searches`.

## Conventions

- Primary keys `BIGINT` identity. Public identifiers (e.g. `EXC-…`) are random and non-sequential.
- Money: `*_cents BIGINT`. Parsing rejects floats and sub-cent values (`app/core/money.py`).
- Card data: only last-4 / masked values if a POS supplies them; strings of 13–19 digits are redacted from logs.
- Index strategy: `(organisation_id, location_id, <time>)` on high-volume tables; unique `(integration_id, row_hash)` on raw
  records and unique `dedupe_key` on events and exceptions.

Approximate volume per store: ~600 transactions/day → ~3,500 events/day → ~1.3M events/year. PostgreSQL handles this
comfortably on modest hardware; see DEPLOYMENT.md for sizing.
