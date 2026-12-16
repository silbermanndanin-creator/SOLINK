# Camera setup and transaction-video sync

> **Phase status.** Phase 2 adds the video relay: live view, continuous recording, recorded playback, the evidence player,
> MP4 clip export with a SHA-256 manifest, and active camera health monitoring. Browsers cannot play RTSP, and StoreVision
> never hands an RTSP URL to a browser. Video reaches the browser only through the API, as HLS (live) or fMP4/MP4
> (recorded), and every request needs a short-lived token scoped to one camera.

## 0. How video flows

```
camera (RTSP, LAN) ──pull──▶ MediaMTX relay ──fMP4 segments──▶ recordings volume ──index──▶ video_segments (DB)
                               │  HLS :8888 / playback :9996 / control API :9997 (internal network only)
browser ◀── /api/media/live|playback (JWT per camera, audited) ◀── API proxy
```

- The API configures one relay path per camera (`cam-<id>`) through MediaMTX's Control API. Camera credentials are
  decrypted only to build that path. They are never sent to the browser, logged or returned.
- **Audio is not relayed or recorded by default.** For audio-disabled cameras, an FFmpeg process inside the relay
  container copies only the first video track (`-map 0:v:0 -c copy`, no re-encode) and republishes it locally. So audio
  never reaches the recording or the viewer.
- Recording uses fMP4 segments: 5 minutes each by default (`SV_RECORD_SEGMENT_SECONDS`), with file names in UTC. The
  worker's `media-maintenance` job runs every 60 s. It reconciles relay paths (and restores them after a relay restart),
  indexes new segments with ffprobe durations, and updates camera health.
- **Simulated cameras** (demo data, or `source_type: simulated`) are real synthetic streams: an FFmpeg test pattern runs
  inside the relay. They exercise the same pipeline as real cameras. They do not contain store footage.

## 1. Inventory (needed from the store)

For each camera: location in the store, make/model, NVR or direct, RTSP main and sub-stream URLs, resolution/fps/codec
(H.264 strongly preferred for browser compatibility; H.265 needs transcoding), whether it covers a register or cash area,
and whether it records audio (**audio must stay disabled** unless legal advice says otherwise).

Camera/NVR models at the pilot site are **not yet known**. ONVIF discovery is not implemented: enter per-channel RTSP URLs
from the NVR's documentation. H.264 is played natively by every browser. H.265 is recorded as received, but many browsers
cannot play it, so configure an H.264 stream on the camera or NVR where possible.

## 2. Add a camera

Locations → Register camera. Enter the RTSP URL and, separately, the username/password. StoreVision:
- strips any `user:pass@` from the URL, encrypts the URL and credentials with `SV_CREDENTIAL_ENCRYPTION_KEY` (Fernet),
- never returns them in API responses (only `has_credentials: true` and the host),
- redacts credentials from logs.

Use a dedicated **read-only / viewer** account on each camera or NVR. Do not change live camera or NVR settings from StoreVision.

To fix a camera's address or login later, use **Edit** in the camera table. Leave username or password empty to keep
the saved one. Saving reconnects the camera straight away.

To get rid of a camera registered by mistake (for example the wrong channel), use **Remove**. Only cameras with no
recordings, saved clips or video events can be removed; a camera with footage can only be disabled, and its footage is
deleted by the retention policy.

**"Invalid data found when processing input"** from a Hikvision NVR can mean a wrong password, a locked-out computer
or a channel with no camera on it. Check the address and password in a player first, and which channel numbers have
cameras in the NVR's live view (channel N is `N01` main / `N02` sub).

**Retries and lockouts.** NVRs such as Hikvision lock out the whole client computer after a few failed logins, usually
for about 30 minutes, including from the NVR's own web page and other viewers on that computer. Some Hikvision NVRs
report a wrong password as "Invalid data found when processing input" rather than "401 Unauthorized", so the relay
treats **any** connection that fails to start as a possible failed login. It pulls each camera through
`deploy/mediamtx/sv-pull.sh` (mounted at `/sv-pull.sh`; `SV_MEDIA_PULL_SCRIPT` if elsewhere):
- only one camera at a time logs in to an NVR; the others wait until it is streaming or has failed;
- failures are counted per NVR and login (username + password), shared by all cameras using that login; the next attempt
  waits 30 s, then 5 min, then 1 hour (a `401`/`403` waits 1 hour straight away);
- "404 Not Found" (no such channel; the login was accepted) backs off that camera only;
- when the NVR can't be reached at all (connection refused, timed out, no route) no login happened, so the camera
  retries after 5 s → 30 s → 1 min → 5 min and recording resumes soon after a power cut or NVR reboot;
- a changed login (password fixed with **Edit**) is tried straight away; a stream that ran for 12 s clears that
  login's failures, and a dropped stream reconnects after 5 s → 30 s → 1 min → 5 min;
- camera passwords are replaced with `***` in the relay's log.

Check a new password in the NVR's own app (or a player such as mpv) before saving it. If the NVR has locked the computer
out, run `docker compose stop mediamtx`, wait about 30 minutes without trying to log in, fix the camera with **Edit**,
then `docker compose start mediamtx`.

## 3. Map registers to cameras

Locations → a register → Link camera. Each link has:
- **primary** flag (shown first),
- **camera offset** (seconds, for cameras whose own clock differs from the NVR's),
- **pre / post seconds** (default 30 s before and 60 s after the POS event).

A register with no linked camera shows "No camera linked to this register" on every transaction — never a guess.

## 4. Calibrate the clocks

POS and NVR clocks drift. To calibrate a register:
1. Find a transaction you can see on video (e.g. the drawer opening, or a receipt printing).
2. Locations → register → **Calibrate**: enter the POS event time and the time shown on the footage when it happened.
3. StoreVision stores the sample and sets the register offset to the **median of the last 10 samples**.

Offsets apply at view time, so a new calibration corrects all historical evidence windows without altering stored events.
Recalibrate monthly and after DST changes, NVR replacement or POS updates.

**Sync confidence** shown on every evidence panel:

| Level | Meaning |
|---|---|
| High | Calibrated, samples agree within 5 s, last calibration < 30 days, footage covers the window |
| Medium | Samples disagree by > 5 s, calibration older than 30 days, or footage partially missing |
| Low | Never calibrated, or the event fell in the repeated DST hour |

## 5. Network guidance

- Keep cameras on a separate VLAN with no internet access; allow only the StoreVision host to reach RTSP (554) / ONVIF (80/443).
- Do not port-forward cameras or NVRs. Remote access is through the StoreVision web UI only.
- Use sub-streams for live grids and analytics; main streams for recording/evidence.

## 6. Live view, playback and export

- **Live Cameras**: grid of 1, 4 or 9 cameras, video only. Each tile opens a live session, which is audited as
  `video.live_viewed`. The HLS playlist and segments are proxied through the API with a token valid for
  `SV_MEDIA_TOKEN_TTL_SECONDS` (default 300 s), and the player refreshes it before it expires.
- **Video Playback**: pick a camera, date and time. The 24-hour timeline shows recorded spans, grey gaps and exception
  ticks. The relay serves one contiguous recording at a time, so the player plays the spans in order and **shows every
  skipped gap**. A playback token covers only the requested window (at most 6 hours).
- **Evidence panel** (transactions and exceptions): plays the linked camera at the calibrated seek time. *Save clip*
  needs `video.export`. *Event happens here* needs `cameras.manage` and records a calibration sample from the player.
- **Clip export** (`POST /api/media/clips`, at most `SV_MAX_CLIP_SECONDS`, 900 s by default):
  - The MP4 is a stream copy; nothing is re-encoded.
  - If the window contains gaps, the recorded parts are joined, and the manifest's `clip_layout.parts` gives the
    wall-clock time of each part. Gaps are never padded or invented.
  - The JSON manifest records:
    - the clip's SHA-256, size, duration and streams;
    - the camera, location and audio state;
    - the requested window in UTC and Australia/Sydney time;
    - coverage, gaps and source segment files;
    - the POS context (events with raw and normalised times, clock offset);
    - the linked exception;
    - a notice that the clip is not a finding of wrongdoing.
  - A window with no footage is refused (409) and logged as `missing_source`.
  - Downloads are audited and return `X-Content-SHA256`.

## 6a. Recording schedule and storage limits

- **Which stream is recorded:** the *main stream* field. To save space, enter the camera's sub stream there (Hikvision:
  `…/Streaming/Channels/102`). That typically uses 4–8 times less disk, at lower resolution.
- **Record: Always / Trading hours only.** This is set per camera, in the Register camera form or the camera table. *Trading
  hours only* records from `SV_RECORD_TRADING_MARGIN_MINUTES` (default 30) before opening until the same time after
  closing, using the location's trading hours. Spans past midnight are supported. Outside those hours the camera stays
  connected, so live view works, but nothing is written, and its health shows *Online (recording paused outside
  trading hours)*. If the location has no trading hours, the camera records always.
- **Storage guard.** Every maintenance run (about once a minute) the oldest recordings are deleted first in two cases:
  when footage exceeds `SV_RECORDING_MAX_GB`, or when the recordings disk has less than `SV_RECORDING_MIN_FREE_GB`
  (default 10) free. This can happen before the video retention period ends. The guard never deletes footage on a
  retention hold (linked to a case) or a segment still being written. Each pruning run is audit-logged
  (`recordings.pruned_for_space`) and sends at most one notification per location per day. If only held footage is
  left, a *Recording storage full* alert is sent. *Settings → Recording storage* shows usage, free space, the last 24
  hours' volume and roughly how many days fit.
- **On Docker Desktop (Windows/macOS), always set `SV_RECORDING_MAX_GB`.** There, the free-space check sees Docker's
  virtual disk, not the real drive.
- Rough sizes: about 4 Mbit/s for a 1080p H.264 main stream is ≈ 43 GB per camera per day; a 0.5–1 Mbit/s sub stream is
  ≈ 5–11 GB. Set the video retention period (*Settings → Data retention*) so the footage normally fits under the cap.

## 7. Health monitoring

Every maintenance run classifies each enabled camera from the relay's view:

| Status | Meaning |
|---|---|
| Online | Stream is up and recordings are being written, or recording is paused by the camera's trading-hours schedule |
| Degraded | Stream is up but no recording was written within `SV_CAMERA_OFFLINE_AFTER_SECONDS` (default 90 s) |
| Offline | Relay has no ready stream for the camera (unreachable, wrong URL/credentials, camera down) |
| Unknown | The relay itself is unreachable (health is not guessed) |

Each status change adds a camera health event and sends an in-app notification, by email where configured. Notifications
go to users with `cameras.view` at that location and are de-duplicated per 30 minutes. Disabling a camera removes its
relay path.

## 8. Audio

Audio is off for every camera by default. Turning it on (Locations → camera → *Audio on…* or `PATCH /api/cameras/{id}`)
requires `audio_legal_acknowledgement: true`. Recording private conversations can be an offence, for example under the
NSW *Surveillance Devices Act 2007*. Get legal advice, put up signage, and never record audio in private areas. See
COMPLIANCE.md.

## 9. Video analytics (optional, per camera)

Analytics is **off** for every camera until someone with `analytics.manage` enables it on *Video Analytics → Cameras &
zones* and confirms the privacy conditions (signage and staff notices cover automated counting, no private areas, counts
only, not used to judge individual staff). Their name and the time are recorded; only footage recorded after that time is
analysed.

1. Install the models once: `scripts/fetch-models.sh` (Docker images do this at build time).
2. Enable the camera and choose what to count (people, vehicles) and whether to raise after-hours alerts.
3. Draw zones on the latest recorded frame:
   - **Queue area**: people standing in it give queue length; with registers mapped to the camera (section 3), the
     overview shows an estimated wait from completed transactions per minute.
   - **Occupancy area**: people standing in it.
   - **After-hours area**: only people in it raise after-hours alerts (otherwise the whole picture is used).
   - **Counting line**: two points; the arrow shows the "in" side. Crossings towards it are entries.
   People are placed by the bottom of their box (their feet), so draw areas on the floor.
4. Results appear a few minutes after recording (analysis follows recording segments). *Motion search* finds periods
   with movement in an area of the picture you drag, for example a till drawer or a back door.

Counts are estimates from an automatic detector: occlusion, crowds, poor light, fisheye lenses and very high or low
mounting reduce accuracy. After-hours alerts depend on the location's trading hours; a location without trading hours
never raises them. Check footage before acting on any detection.
