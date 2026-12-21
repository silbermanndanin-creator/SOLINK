# Progress

_Last updated: 2026-12-21 — automatic drawer timing (per-till gap between camera and POS)._

## Current state

**Phases 1–4 are complete and validated.** All roadmap phases are done; what remains is real-world integration (see
*Pending real-world information*) and the deferred items in ROADMAP.md. Branch: `claude/happy-cannon-5psyxz`. Phases 1–3
merged in PRs #1–#3.

### Cash drawer check on the POS camera (experimental) — implemented and tested
- Owner's direction (17 Dec 2026): analyse only the POS camera, compare it with transactions (cash drawer openings)
  and flag anything suspicious for review; nothing in the dining room. The dirty-table and bin checks (PRs #19, #20)
  were removed from the code; queue, counting, occupancy and after-hours zone types remain but are unused at the store.
- New zone type **cash_drawer** (with an optional register): outline the drawer on the POS camera and press
  **Mark shut**. Analysis compares the drawer (plus a 30% margin of counter, used to cancel lighting changes) with
  the shut picture; 2+ samples (≈1 s) mostly changed is a `drawer_open` VideoEvent, shut again for 2 s ends it.
  Needs no person detector.
- Built-in rule **R_DRAWER_OPEN_NO_SALE**: an opening with no sale, refund or no-sale on that register within 2 minutes
  (register clock calibration and camera offset applied) becomes an exception for review and a notification. Openings
  are only judged once the POS has reported a sale later than the window (hourly reports), so late reports never
  cause flags; each opening is judged once (`details.pos_check` = sale | flagged). Runs after each analysis pass and
  after each POS import. The exception's footage opens at the drawer opening.
- `python -m app.cli analytics-keep-only --camera POS` turns analytics off on every other camera and deletes their
  zones, detections, counts and motion index (and non-drawer zones on the kept camera). Recordings are untouched.
- Limits: hands or objects over the drawer can look like an opening (the rule then still needs no sale nearby to
  flag). Card sales don't open the drawer but Lightspeed's reports don't say cash vs card, so any sale counts as an
  explanation. A drawer opened for change or a cash-up after the last sale is flagged once the next day's sales
  arrive. Not yet tried on the store's real footage.
- Tests: `test_drawer.py` (4); full suite below.

### Drawer check aligned with the owner's handover (17 Dec 2026) — implemented and tested
- The owner had already worked the drawer check by hand with a separate script (`drawer_scan.py` + trained
  `modelA.pkl`, outside this repo) and wrote a handover. Lessons applied:
  - each drawer serves its own tills (far drawer = POS 1 and POS 2, near drawer = POS 3) and is matched only against
    them: zones now hold `config.register_ids`. Matching against any till had hidden two real no-sale openings;
  - a real sale lands 0–5 s from the opening: rule R's window is now **20 s** (was 120 s);
  - cash matters: a sale whose payment method is known and not cash leaves the opening flagged as `not_cash`
    ("sale recorded but not cash"). Lightspeed's usual reports have no payment method, so any sale clears an opening
    there (stated in the exception's data limitations). The Lightspeed parser now reads a `PaymentMethod` /
    `Payment Method` / `Payment Type` column when a report has one (CASH → cash, TYRO/card words → card, App/Uber →
    other, several → mixed);
  - the trained model can be used: copy it to `/data/models/drawer_model.pkl` (persistent volume) and it replaces the
    shut-picture comparison (score ≥ 0.5 for 2+ samples at 2 fps). Loaded with an unpickler that only builds numpy
    arrays, shapes checked. Features are a verbatim copy of the script's `feats` (checked identical). The model was
    trained on crops of the main stream scaled to 1920x1080; StoreVision analyses the recorded sub stream, so a
    lower-resolution crop is upscaled: **not yet validated on the store's footage**;
  - `python -m app.cli drawer-zone --camera POS --name "Far drawer" --box 162,402,288,256 --registers "POS 1,POS 2"`
    places zones exactly on the handover's crops (near: `326,620,288,256`, `POS 3`);
  - footage times: StoreVision timestamps each recording segment itself and a gap starts a new segment, so the
    "calculated time drifts across recording holes" problem in the handover does not apply; still check the on-screen
    clock when reviewing.
- Not done (from the handover): working backwards from cash sales with no opening; order-number gaps; card-terminal
  reports. Routine cash counts (about 09:10 and after closing) will be flagged; mark them legitimate.
- Tests: `test_drawer.py` now 8 (own tills only, card sale → not_cash, 40 s later → flagged, numpy-only model loading
  refuses other objects, model drives openings, `drawer-zone`); `test_lightspeed.py` +1 (payment column).

### Drawer timing measured automatically — implemented and tested
- After the first day on the real store (20 Dec 2026: 67 flags, most of them legitimate sales), the owner asked
  StoreVision to work out the timing itself. The likely cause: the recorder's clock and the tills' clocks differ by
  more than the 20 s window, so real sales fell outside it.
- Each drawer zone now measures, per till, the gap between camera openings and that till's completed sales over the
  last 7 days (`engine.estimate_drawer_offset`: the gap within ±10 min at which the most openings have a sale within
  5 s; at least 8 openings and 25% of them must line up, and clearly more than chance). Stored in
  `camera_zones.config.timing`, refreshed every 3 hours. A till with too few sales borrows the drawer's other till's gap.
- Openings are judged at opening + gap, ± 20 s, and only once the drawer's timing is known (or 40+ openings showed no
  clear gap: then no correction). New explanations state the correction used.
- When a gap is first measured or moves by 3 s or more, the last 7 days' openings whose flag nobody has reviewed are
  judged again. A flag that now lines up with a cash/unknown sale is closed as *legitimate* with an automatic review note
  ("Closed automatically: after correcting the drawer's timing, POS 2 recorded … at …"). Reviewed flags are left alone.
- Overview → *Cash drawer openings* shows each till's measured gap ("measuring timing…" until known).
- Tests: `test_drawer.py` now 10 (offset estimation incl. chance-only and too-few cases; the readiness gate; wrong
  flags closed with a note, a reviewed flag kept, only true no-sale openings left; the summary shows the gap).
  Full suite 118 passed; `tsc` and `next build` pass.


### Overview: cash, card and discounts
- Lightspeed's Sales Feed and Deleted Orders reports have no payment method or discount columns, so those cards showed
  $0.00. The overview now returns `pos_data` and the cards say "Not in your POS reports" when no imported sale has a
  payment method (or discount). A Lightspeed report with payment types would be needed to fill them.

### Live at the store (16 Dec 2026)
- All 8 cameras online and recording during trading hours (cap 200 GB); NVR password changed after it appeared in a log.
- Sales Feed (Today Hourly) and List of all deleted orders scheduled in Lightspeed Insights and emailed as CSV to a
  dedicated Gmail mailbox; the email source imports them automatically (first hourly file imported successfully).
- Registers POS 1–3 each linked to the POS camera (primary) and COUNTER (second angle), and calibrated.
- Still to confirm: the first scheduled deleted-orders email imports, and a refund row in the hourly look.

### Lightspeed Insights "Sales Feed - Today Hourly" — implemented and tested
- The business set up a scheduled Insights report, "Sales Feed - Today Hourly". Its columns differ from the Back Office
  Sales Feed (no SaleID; `Sale Number`, `Sale Closed Time`, `Closed Register Name`, `Total Inc Tax`, customer in `Name`,
  channel in `Addon Name`), so the Lightspeed preset now detects it as a third report (`sales_insights`). Each hourly file
  repeats the day so far; rows already imported are skipped. Folder patterns now ignore letter case.
- Checked against the real file (327 sales, no failures, no customer names kept; the file was not committed). Tested in
  `test_lightspeed.py::test_insights_hourly_sales_feed`. Refund rows in this look have not been seen yet (assumed
  negative totals on the same Sale Number).
- Use either this report or the Back Office Sales Feed for a store, not both (different transaction ids).
- Delivered by email to a Gmail mailbox (app password works). The first emailed file failed at the store because the
  PC was not yet updated. Fixes from that: a failed folder/email file is tried again on the next check (on the same job,
  so a file that keeps failing leaves one row), its old copy is replaced by one without customer names, a file the
  Lightspeed preset can't recognise is never stored, and the import history shows why an import failed. Tested in
  `test_lightspeed.py::test_failed_file_is_retried_and_unrecognised_files_are_not_kept`.

### Lightspeed one-click import from the Downloads folder — implemented and tested
- At the store, the Back Office **Sales Feed** page only downloads (no schedule or email option). Folder sources now take
  comma-separated file name patterns, so the PC's Downloads folder can be watched (`SV_IMPORT_FOLDER`, read-only) for
  just `sales_feed*.csv, list_of_all_deleted_orders*.csv` (the UI's default with the Lightspeed preset); other files are
  never read or copied. Files over 50 MB are skipped; patterns with folders are refused. Tested in
  `test_lightspeed.py::test_watched_downloads_folder_imports_only_lightspeed_files`.
- Still to check at the store: whether the deleted orders report (Insights naming) can be scheduled by email (then the
  email source covers it).

### Lightspeed reports by email (automatic import) — implemented and tested
- New POS source type **email**: StoreVision checks a dedicated mailbox over IMAP (TLS, certificates verified) every
  5 minutes and imports CSV attachments (also inside `.zip`) through the same pipeline as folder drops. Read-only
  (`EXAMINE`/`BODY.PEEK`), sender filter, 3-day lookback, 200 messages per check, each attachment imported once,
  Lightspeed customer names removed before storage, password encrypted via the secret endpoint, mailbox failures
  recorded once as a failed *mailbox check*. UI: email fields in *Add POS source*, *Set mailbox password* (tests at
  once), *Test connection*, *Check now*.
- Why email: Lightspeed Insights schedules offer email, webhook, S3, SFTP and Google Sheets; email is the only one that
  needs nothing on the store network reachable from the internet. Not verified yet: that the business's Lightspeed plan
  can schedule the Sales Feed and Deleted Orders reports by email as CSV (Lightspeed's help site is not reachable from
  the development environment).
- Tests: `test_email_import.py` (4, real pymap IMAP server over STARTTLS with a verified self-signed certificate),
  `e2e/email.js` passed; full backend suite passed.

### NVR-safe camera pull (second lockout fix) — implemented and tested
- `deploy/mediamtx/sv-pull.sh` now treats any connection that fails to start as a possible failed login:
  - one camera at a time logs in to an NVR host (lock file in the relay's /tmp);
  - failures are counted per NVR host and login (checksum of username:password), shared by the cameras using it; the
    next attempt waits 30 s, 5 min, then 1 h (401/403: 1 h at once; `SV_PULL_FAIL_DELAYS` overrides);
  - "404 Not Found" (no such channel; login accepted) backs off that camera only, so it can't hold up a working
    camera with the same login;
  - an unreachable NVR (refused, timed out, no route: no login happened) retries 5 s → 30 s → 1 min → 5 min, so
    recording resumes soon after a power cut; found when the relay test's camera outage took over a minute to recover;
  - a changed login is tried at once; 12 s of streaming (`SV_PULL_OK_SECONDS`, above ffmpeg's 10 s open timeout) clears that login's failures; dropped
    streams reconnect 5 s → 30 s → 1 min → 5 min;
  - ffmpeg's output is piped through a redaction filter, so camera passwords no longer reach the relay log (ffmpeg 8.1
    prints the input URL with credentials);
  - stopping the script stops ffmpeg and reaps every child (no defunct processes).
- Tested in the real relay image (ffmpeg 8.1.4) against a digest-auth simulated NVR: two cameras with a wrong password
  made 1–2 login attempts in 42–53 s; a camera on a missing channel
  backed off alone; a correct login connected at once while those were backing off (640×360 H.264
  relayed); refused connections escalated 6 → 12 → 20 s with test delays; TERM while streaming or napping left no
  processes. A `%21`-encoded `!` in the password logs in correctly.

### Camera login lockout fix and camera editing — implemented and tested
- Found at the store: a wrong camera password was retried every 5 s, so the Hikvision NVR locked the store PC out,
  including from its own web page. Cameras are now pulled by `deploy/mediamtx/sv-pull.sh`:
  - after a rejected login (401/403) it waits 1 hour;
  - other failures back off 5 s → 30 s → 1 min → 5 min → 15 min;
  - a connection lasting over 2 minutes resets the backoff;
  - changing the camera restarts the script immediately.
  Real-relay check against a password-protected simulated NVR: a wrong password made 1 attempt in 45 s (previously
  about 9); fixing it connected at once; repeated changes left exactly one pull running; disabling left none.
- **Edit** dialog for cameras: name, stream URLs, and a new username and/or password (empty = keep). In PATCH, username
  and password now update independently.
- Store finding: the store NVR reports a **wrong password** as "Invalid data found when processing input", not 401, so
  the first backoff (1 h only after 401/403) kept retrying and locked the store PC out of the NVR twice. The first
  camera had been saved with the password in the wrong letter case. mpv on the store PC plays channel 2 (`202`, 640×360
  H.264 20 fps, TCP) with the right password. `sv-pull.sh` was rewritten (see below).
- **Remove** camera (`DELETE /api/cameras/{id}`, `cameras.manage`, audited `camera.deleted`): only for cameras with no
  recordings, saved clips or video events (409 otherwise, so evidence-bearing cameras can only be disabled). The relay
  path is removed by the reconcile. Tested in `test_recording_storage.py`.

### Recording schedule and storage guard — implemented and tested
- Per-camera **Record: always / trading hours only** (`cameras.record_schedule`, migration 0007): uses the location's
  trading hours ± `SV_RECORD_TRADING_MARGIN_MINUTES` (30). Live view stays on and health reports *paused*, not
  *degraded*. A location without trading hours records always.
- **Storage guard** in media maintenance (`enforce_storage`): oldest unheld, complete segments are deleted when footage
  exceeds `SV_RECORDING_MAX_GB` or free space drops below `SV_RECORDING_MIN_FREE_GB`. Each run is audit-logged and sends
  daily-deduplicated notifications, plus a *storage full* alert when only held footage is left.
  `GET /api/media/storage` feeds the *Settings → Recording storage* card.
- Business context: the store PC has about 315 GB free. The guide recommends `SV_RECORDING_MAX_GB=200`, sub streams,
  trading-hours recording and 7-day video retention.
- Trading-hours input is now strict (`HH:MM` 00:00–23:59 or `24:00`) in the API and `create-org --hours`.

### Store PC deployment and Hikvision link (after Lightspeed) — live at the store
- The Compose stack was run for the first time (Linux, Docker 29). Bugs fixed: the worker crashed because an unpinned
  kombu 5.7 needs redis-py ≥ 6.1 (`kombu==5.4.2` now pinned); worker/beat inherited the API's HTTP health check (worker
  now uses `celery inspect ping`, beat has none); form labels were not linked to their inputs (`Field` sets `htmlFor`/`id`).
- With a simulated Hikvision NVR (`rtsp://nvr:554/Streaming/Channels/101`, user `coogee` plus a password), a camera was
  registered through the web page, came online, played live in Chromium on `http://localhost:3000` with production
  settings (secure cookies), and recorded segments were indexed. The password appeared in none of 25 API responses and
  none of the container logs.
- New: `docs/WINDOWS_STORE_PC.md` (Docker Desktop install, NVR at 192.168.1.6, existing `coogee` user, DHCP
  reservation, VLC pre-check, H.265 caveat, disk sizing); `scripts/make-env.py` (writes `.env` with fresh secrets and
  never overwrites one); `create-org --hours 08:30-22:00`; `.gitattributes` (LF line endings on Windows checkouts).
- **Done at the store (16 Dec 2026):** StoreVision runs on the Windows store PC (Docker Desktop, 200 GB recording cap,
  owner login created) and all 8 cameras of the Hikvision NVR "CHAR COOGEE" (192.168.1.6, user `coogee`, H.264) are
  online and recording during trading hours from their sub streams (`N02`, 640×360 20 fps). Channels:
  1 FRONT ENTRY, 2 COUNTER, 3 DINING, 4 POS, 5 REAR ENTRY, 6 Counter 1, 7 Rear Kitchen, 8 Fryer. Getting there found
  the two NVR-lockout bugs fixed in PRs #10 and #12. The business ran every step on the PC; this cloud session cannot
  use Windows computers.
- Still to do at the store: video retention 7 days; first real Lightspeed import, then link POS (primary) and COUNTER
  to the register and calibrate its clock offset; change the NVR password (it appeared in a support chat).

### Lightspeed O-Series import (after Phase 4) — implemented and tested
- POS preset for the business's Lightspeed Restaurant O-Series **report exports** (no API): Sales Feed (sales and linked
  refunds) and Deleted Orders (opened + deleted), recognised by columns, via upload or watched folder. See POS_INTEGRATION.md.
- Customer names and notes are removed before storage (raw rows, stored file copies, previews); delivery platforms kept.
- New built-in rule **P_DELETED_ORDER** (deleted order ≥ $10, no payment method). `init-reference` now adds new built-in
  rules and retention types to existing organisations (they were previously only added when an organisation was created).
- Tests: `test_lightspeed.py` (7, synthetic rows), `e2e/lightspeed.js`. The real exports for one day (449 sales,
  5 deleted orders) imported with 0 failures in a throwaway test organisation; they are not stored in the repository.
- Built-in rule **Q_REPEATED_DELETIONS_REGISTER** (3 deletions/voids on one register within 60 minutes): the exports
  always show `* STAFF *` (confirmed by the business), so bursts are grouped by register instead of staff.
- Coogee trading hours (confirmed by the business): 08:30–22:00 every day. Enter them on the location as
  `{"mon": [["08:30", "22:00"]], …, "sun": [["08:30", "22:00"]]}` (Locations page or `PUT /api/locations/{id}`). With
  these hours the real day's exports raise no rule K exceptions (previously 2 against a placeholder 10:00 opening).
- Open question for the business: whether the scheduled Insights emails attach CSVs (to automate the folder drop).

### Phase 4 — implemented and tested
- **Opt-in per camera** (`/api/analytics`, Video Analytics page): off by default; enabling needs `analytics.manage` and an
  acknowledgement of the privacy conditions, recorded with name and time. Only segments that start after it are analysed.
  New permissions `analytics.view` (owner, LP manager, store manager) and `analytics.manage` (owner, LP manager).
- **Engine** (`services/vision.py`): recorded segments → FFmpeg frames at 2 fps → motion grid (16×9) → YOLOX tiny via ONNX
  Runtime on CPU (motion-gated) → people and vehicles (car, motorcycle, bus, truck) → zones by foot point, counting lines
  with a 3-second in-memory tracker → per-minute `analytics_samples` and presence `video_events`. Claims use
  `SKIP LOCKED`; failures are recorded per segment. Runs in Celery beat every 60 s (`analytics_run`), or
  `python -m app.cli analytics-run --loop 30` (dev-run starts it with the relay).
- **Models**: `scripts/fetch-models.sh` / `app.cli fetch-models` download YOLOX (Apache-2.0) and YuNet (MIT) from GitHub
  and check pinned SHA-256s; the Docker image fetches them at build (`FETCH_MODELS`). Licences in THIRD_PARTY_LICENSES.md.
- **Zones**: occupancy, queue, after-hours area, counting line (with an "in" side); drawn on the latest recorded frame.
- **Overview**: people average/peak per camera and zone, queue length with an estimated wait (Little's law with completed
  transactions per minute at mapped registers, else the location), line entries/exits, after-hours count.
- **Motion search**: drag an area, choose a time window; results come from the stored motion bitmaps and link to playback.
- **Detections**: list with filters, review (unreviewed / confirmed / false positive, audited), face-blurred snapshots for
  after-hours detections, Footage links that open Playback at the moment (`/playback?camera=&t=`); Playback shows blue
  detection ticks on the timeline.
- **After-hours alerts**: a person outside trading hours (handles spans past midnight; no hours → no alerts) creates an
  `after_hours_person` event with a thumbnail (faces via YuNet and the top of each person box blurred) and a notification
  to `analytics.view` users at the location, at most one per camera per 15 minutes.
- **Automatic face blurring** in redaction (checkbox in the Redact dialog, `auto_faces`): YuNet on every frame, boxes held
  8 frames, pixelate + blur; the derivation and manifest record the model and hash and warn that faces can be missed.
- **Retention**: `analytics` (samples, 400 days), `analytics_events` (detections and thumbnails, 90 days).
- Migration `0006`. Version 0.4.0.

### Phase 4 test results
- `pytest` with relay and models: **78 passed**; without a relay, 67 passed and 11 skipped. 8 new tests in `test_analytics.py`.
- `tsc --noEmit` clean; `next build` OK (16 routes).
- `e2e/analytics.js` passed (enable with acknowledgement, zones drawn in the browser, 3 synthetic recordings analysed,
  3 line entries counted, detections reviewed list, playback deep link, motion search). `e2e/investigations.js` passed with
  automatic face blurring ticked. `e2e/smoke.js` passed.

### Phase 4 bugs found and fixed
- FFmpeg `drawbox` does not evaluate `t` in x/y, so the motion test video was static; it now uses `overlay`.
- The analytics tab bar was not exposed as tabs to assistive technology; it now has `tablist`/`tab` roles.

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
- Rules: 15 built-ins (A–O; P added later for Lightspeed deleted orders), strict JSON rule schema, builder UI, dry-run, scoring with breakdown, data completeness,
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
- Manual redaction rectangles apply to the whole clip (no time ranges or tracking). Automatic face blurring can miss small,
  turned or covered faces; check before sharing. Redacted copies are re-encoded, so they are not bit-identical to the source.
- Analytics runs on recorded main-stream segments, so results lag recording by about one segment (minutes); there is no
  live analysis, no sub-stream decoding and no GPU support. CPU capacity per camera has not been load-tested.
- Counts are estimates. Accuracy was only checked on a synthetic scene (one photo moving across a frame), not on real
  store footage; fisheye or top-down cameras may need a different model. No dwell time per person.
- Frigate integration was not built (optional in the brief; deferred).
- Detections are listed once for the whole picture and again for each zone the person was in.
- No PDF reports or case summaries; packages are zip + JSON/CSV. Evidence is stored on local disk, not object storage
  with object lock.
- Share links only work for recipients who can reach the web app (see DEPLOYMENT.md); nothing is exposed by default.
- No per-user notification preferences or webhook notification channel.
- No CSP header yet; no SSO; no frontend unit tests.
- Date inputs use the browser's locale format (e.g. mm/dd/yyyy in an en-US browser); displayed dates are always en-AU.
- Exceptions table becomes cramped when the review pane is open on narrow screens.
- RESEARCH.md could not read the reference product's site, ONVIF or ONNX Runtime (network policy). Those sections are assumptions.

## Pending real-world information
- POS: Lightspeed Restaurant O-Series (report exports, done; staff are never named). Scheduled Insights emails with CSV
  attachments confirmed (Sales Feed - Today Hourly)
- Cameras: Hikvision NVR at 192.168.1.6, 8 channels, H.264, sub streams `N02` (confirmed and live); camera models unknown
- Host hardware; remote-access method (VPN/tunnel); SMTP relay
- Legal review per COMPLIANCE.md before any real deployment
- Explicit authorisation before connecting to production POS/cameras or importing real employee data

## Next steps
1. Real-world validation (needs the details above and explicit authorisation): run Compose on a Docker host, connect
   real cameras/NVR and the POS export, measure analytics accuracy and CPU load on real footage.
2. Deferred items (ROADMAP.md): Frigate integration, live/sub-stream analysis, GPU providers, WebRTC, ONVIF, PDF case
   summaries, APP 12/13 request workflow, surveillance-notice tracking, object-lock evidence storage, SSO, CSP.
3. Hard exclusions remain: no facial recognition, biometrics, emotion recognition, cross-camera identity or person scores.
