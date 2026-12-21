# Architecture

## Deployment model

StoreVision runs as an **edge stack** per site or per group of sites (one Docker Compose deployment). Cameras, NVRs and POS
data sources stay on the store LAN; only the web UI is published, and only behind TLS / VPN / an outbound tunnel.

```
 Store LAN                                    StoreVision host (Docker Compose)
 ┌──────────────┐  CSV drop / webhook /     ┌───────────────────────────────────────────────────────┐
 │ POS / back   │  REST pull / RO SQL ─────▶│ api (FastAPI)  ─┬─ PostgreSQL 16 (all state, UTC)       │
 │ office       │                           │   │  ▲          ├─ Redis (rate limits, Celery broker)   │
 └──────────────┘                           │   ▼  │          └─ /data (imports, clips), /recordings   │
 ┌──────────────┐  RTSP (pulled by the      │ worker / beat (Celery): imports, rule evaluation,      │
 │ IP cameras / │  MediaMTX relay) ────────▶│   notifications, scheduled reports, retention          │
 │ NVR          │                           │ mediamtx (RTSP pull, audio strip, fMP4 rec, HLS)       │
 └──────────────┘                           │ web (Next.js) ◀── browser over HTTPS (reverse proxy)   │
                                            └───────────────────────────────────────────────────────┘
```

## Components

| Component | Tech | Responsibility |
|---|---|---|
| `web` | Next.js 15, React 19, Tailwind, Recharts | UI. Server proxies `/api/*` to `api`, so the browser only ever talks to one origin (cookies are `SameSite=Lax`, `HttpOnly`). |
| `api` | FastAPI, SQLAlchemy 2, pydantic 2 | Auth, RBAC, all business logic, import pipeline, rule engine, playback resolution, reports. |
| `worker` | Celery 5 | Long imports, scheduled folder/REST sync, rule evaluation, notification delivery, report emails, retention. In dev/tests tasks run eagerly in-process. |
| `beat` | Celery beat | Schedules (folder scan, evaluation sweep, reports, retention). |
| `db` | PostgreSQL 16 | System of record. Append-only triggers on event, review and audit tables. |
| `redis` | Valkey 8 (Redis protocol) | Broker, rate-limit counters. Optional in dev (in-memory fallback). |
| analytics | ONNX Runtime (CPU) + OpenCV + FFmpeg, in the `worker` (`analytics_run` every 60 s) | Opt-in, on-premises analysis of recorded segments: motion index, anonymous person/vehicle counts, zones, after-hours alerts. Models fetched at build time with pinned SHA-256. |
| `mediamtx` | MediaMTX v1.22.1 (MIT) + FFmpeg | Pulls RTSP cameras (paths `cam-<id>` configured by the API through the Control API), strips audio by default, records fMP4 segments to the shared `recordings` volume, serves HLS and a playback API. **Internal network only**: browsers never reach it; the API proxies live HLS and recorded fMP4/MP4 after checking a short-lived per-camera JWT. |

## POS pipeline

```
source rows ──▶ RawPosRecord (sha256 row hash, dedupe per integration, kept separate & unmodified)
            ──▶ RowMapper (mapping config: columns, timezone, date format, amount unit, event value map)
            ──▶ CanonicalEvent[] (vendor neutral; derived events flagged, never invented)
            ──▶ TransactionEvent (append-only, dedupe_key unique)
            ──▶ project_transactions(): recompute Transaction state from all its events (order independent)
            ──▶ rules.evaluate_range(): ExceptionEvent (dedupe key, cooldown, score breakdown)
            ──▶ notifications (recent events only, deduplicated per rule+location+cooldown bucket)
```

Key properties:
- **Idempotent.** Re-importing the same file or replaying a webhook creates no new events (row hash + event dedupe key).
- **Order independent.** Events can arrive late or out of order; the transaction is recomputed from the full event set.
- **Honest about gaps.** Integrations declare capabilities (`deletion_events`, `void_events`, …). Rules that need missing
  capabilities are reported as *unavailable*, and a final-only export (completed sales only) produces an explicit warning.

## Time model

Every POS event carries four times:

| Field | Meaning |
|---|---|
| `source_event_time_raw` | The exact string from the source, for audit |
| `source_event_time` | Parsed and converted to UTC using the location's IANA timezone, **per the POS clock** |
| `ingested_at` | When StoreVision received it |
| `normalized_event_time` | `source_event_time + register clock offset` at ingestion (for analytics) |

Daylight saving: non-existent local times (spring forward) are rejected as row errors; ambiguous times (fall back) default to
the earlier instant and set `time_ambiguous`, which lowers sync confidence.

**Playback** does not trust `normalized_event_time`. It recomputes at view time:

```
seek = source_event_time + register.clock_offset_seconds (current, median of last 10 calibrations)
                         + register_camera_mapping.camera_offset_seconds
window = [seek − pre_seconds (default 30), seek + post_seconds (default 60)]
```

so a new calibration immediately corrects every historical event. Sync confidence is **high** (calibrated, consistent, recent),
**medium** (samples disagree by > 5 s, calibration > 30 days old, or footage gaps) or **low** (never calibrated or DST-ambiguous).
Coverage is computed from recorded `video_segments` (indexed every 60 s by the `media-maintenance` job); missing footage is reported explicitly with the gap ranges — it is never
papered over.

## Investigations and evidence

```
transaction / exception / clip ──▶ InvestigationEvidence (same org + location; soft removal with reason)
case status change / evidence change ──▶ refresh_holds(): clips, their originals, segments overlapping clips and
                                         segments in each linked transaction's evidence window get retention_hold
export ──▶ build_package(): verify clip SHA-256 ──▶ zip (case.json, pos/, exceptions.json, cameras.json, video/original|redacted,
           notes.json, chain_of_custody.json, manifest.json with per-file SHA-256, README.txt) ──▶ EvidenceExport
share ──▶ EvidenceShareLink (token hash, expiry, download limit, passcode) ──▶ public /share/evidence/<token>
redact ──▶ FFmpeg blur/box filter graph over chosen regions ──▶ new SavedClip (is_redacted, derived_from_clip_id, derivation)
```

Redaction can add automatic face blurring: frames are decoded through the manual-region filter graph, YuNet finds face
boxes on each frame (held for 8 frames to cover misses), the boxes are pixelated and blurred, and the result is encoded
with libx264 (no audio). The derivation records the model, its SHA-256 and frame counts.

Chain of custody is the audit log filtered to the case and its exports (created, evidence added/removed, notes, status
changes, exports, links created/revoked, downloads with IP and user agent). It is copied into each package.

## Rule engine

Rules are JSON (validated by strict pydantic models, unknown keys rejected):

- `source`: `events` (POS events), `reconciliation` (cash counts) or `exceptions` (patterns across prior exceptions)
- `event_types`, nested `and`/`or` `conditions` over whitelisted fields, optional `aggregate` (`group_by`, `window_minutes`, `min_count`)
- `scope` (locations, registers), `schedule` (days/hours), `requires` (POS capabilities)

Each hit stores a **score breakdown** (base severity + itemised adjustments, 0–100) and **data completeness**. The score ranks
events for review only; it is explicitly not an assessment of any person. A dry-run endpoint evaluates a draft rule over a date
range without saving anything.

## Security architecture

See [SECURITY.md](SECURITY.md). In short: Argon2id passwords, optional TOTP MFA, opaque session tokens (hashed in DB) in an
`HttpOnly` cookie with double-submit CSRF, bearer tokens for API clients, permission-based RBAC with per-location scoping,
organisation isolation at query level (out-of-scope → 404), Fernet-encrypted integration/camera credentials, log redaction,
append-only audit log.

## Key decisions

| Decision | Why |
|---|---|
| Integer cents everywhere | Required: no floating-point money. GST derived as `round_half_up(gross / 11)` only when the POS doesn't supply it, and labelled as derived. |
| Append-only events + projection | Evidence integrity: the raw history is never rewritten; corrections are new events. |
| Calibration applied at view time | Clock corrections fix history retroactively without mutating stored evidence. |
| Capability gating | Prevents silent false negatives when a POS export lacks the data a rule needs. |
| Single-origin proxy | No CORS, cookies never cross origins, camera hosts never exposed to the browser. |
| MediaMTX for video | MIT-licensed and maintained. It covers RTSP ingest, recording, HLS and playback, so no custom media server is needed. |
| Relay behind the API proxy | One origin; the API, not the relay, enforces RBAC, location scope, playback windows and audit. The relay has its own password and is never exposed. |
| Recording index from the filesystem | `video_segments` is rebuilt from what is actually on disk (idempotent scan, ffprobe durations), so coverage reflects real footage; the relay's live list is used for playback/export spans. |

## Video analytics (Phase 4)

```
camera opt-in (analytics.manage + privacy acknowledgement; ack time recorded)
complete VideoSegment with start_at >= ack time ──▶ _claim() (SELECT … FOR UPDATE SKIP LOCKED; stale claims retried after 30 min)
  ──▶ ffmpeg → raw frames at 2 fps, 640 px wide
  ──▶ motion: 160×90 grey diff → 16×9 cell bitmap per frame ──▶ MotionIndex (bit-packed per segment)
  ──▶ detector (YOLOX, ONNX Runtime CPU), only on motion, within 10 s of a person, or every 30 s
        person; car/motorcycle/bus/truck → vehicle; confidence threshold per camera; NMS
  ──▶ zones by foot point (occupancy, queue, after-hours area); counting lines with a 3 s in-memory tracker (never stored)
  ──▶ AnalyticsSample per camera × zone × minute (upsert: samples, people sum/max, vehicles max, entries, exits)
  ──▶ VideoEvent presence episodes (merged across segments within 10 s); outside trading hours → after_hours_person
        with a thumbnail (faces via YuNet and the top of each person box blurred) and a notification to analytics.view users
  ──▶ cash_drawer zones (experimental): the drawer crop (128 px wide, grey, plus a 30% margin whose median shift
        cancels lighting changes) is compared with a "shut" reference; ≥ 25% changed for 2+ samples → VideoEvent
        drawer_open (continues into the next segment if still open)
        or, when /data/models/drawer_model.pkl exists, the trained model's score on the zone box (144x128 RGB)
  ──▶ drawer timing: per zone and till, the gap between openings and completed sales (histogram peak over ±10 min,
        last 7 days, refreshed every 3 h) → config.timing; openings wait until it is known; a gap that moves re-judges
        unreviewed openings and closes flags that now line up with a sale (automatic review note)
  ──▶ rule R (source video_drawer): opening time − each till's camera offset + measured gap vs. POS events (completed, refunded,
        no_sale, drawer_open) on the zone's own tills ± 20 s, once the POS has reported past the window; a nearby
        sale known to be non-cash leaves it flagged (not_cash) → exception
```

- `/api/analytics/summary` turns samples into per-camera and per-zone series. The queue wait estimate uses Little's law:
  average queue length ÷ completed transactions per minute (registers mapped to the camera, else the whole location).
- `/api/analytics/motion-search` reads the bitmaps: it ANDs the chosen region's cells, merges hits within a gap, and
  returns periods with links to playback. It never decodes video.
- Analysis follows recording, so results lag by about one segment. Nothing leaves the server. Failures are recorded
  per segment (`analysis_error`) and not retried in a loop.
