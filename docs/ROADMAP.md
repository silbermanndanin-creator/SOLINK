# Roadmap

Each phase is completed and validated (tests + acceptance criteria) before the next starts. POS exception detection and
transaction-linked video take priority over AI features.

## Phase 1 — Core platform ✅ (complete, see PROGRESS.md)
Architecture, authentication (MFA, RBAC, location scoping), database + migrations, POS ingestion (CSV wizard, folder, webhook,
REST, read-only SQL), transaction explorer, rule engine A–O + rule builder, exception review, dashboard, alerts, reports,
retention, audit, transaction↔camera mapping and calibration (metadata), demonstration environment.

## Phase 2 — Video ✅ (complete, see PROGRESS.md)
MediaMTX relay in Compose; camera onboarding pushes relay paths through its Control API (credentials server-side only);
audio stripped by default; live HLS grid through the API with per-camera short-lived tokens; continuous fMP4 recording
indexed into `video_segments` with retention on real files; playback timeline with gaps and exception markers; evidence
player with calibrate-from-player; MP4 clip export (stream copy) with SHA-256 manifest; camera health monitor with offline
alerts (AT14); relay restart recovery (AT15).

Deferred from Phase 2:
- WebRTC low-latency live view (HLS only today, ~2–6 s latency)
- ONVIF discovery / stream URI lookup
- Main/sub-stream selection per view (the relay records and serves the camera's `main` stream)
- H.265 → H.264 transcoding for browsers without HEVC support

## Phase 3 — Investigations & evidence ✅ (complete, see PROGRESS.md)
Cases (`INV-YYYY-NNNNN`) linking transactions, exceptions and clips; append-only notes; assignment with notifications;
status workflow and findings (adverse findings need `exceptions.finalize`); automatic retention holds while a case is
active; evidence packages (zip with POS records, event timestamps, exceptions and reviews, cameras, clips, notes, chain of
custody, SHA-256 manifest); expiring, passcode-protected, download-limited share links; manual redaction producing
labelled derivatives; location comparison report; investigation summary in reports (AT8).

Deferred from Phase 3:
- ~~Automatic face blurring~~ (done in Phase 4)
- Time-ranged or tracked redaction regions
- PDF reports and case summaries; per-user notification preferences; webhook notification channel
- Access/correction request workflow (APP 12/13); surveillance-notice tracking per location
- Evidence storage on object storage (S3-compatible) with object lock

## Phase 4 — Computer vision (on-premises, opt-in) ✅ (complete, see PROGRESS.md)
Per-camera opt-in with a recorded privacy acknowledgement; analysis of recorded footage on the server (ONNX Runtime CPU,
YOLOX Apache-2.0, pinned SHA-256); motion index and motion search by area of the picture; anonymous person and vehicle
counts per minute, zones (occupancy, queue, after-hours area, counting line); queue wait estimate from POS transactions;
after-hours presence alerts with face-blurred snapshots; detections with review and playback deep links; automatic face
blurring in redactions (YuNet detection, MIT). Hard exclusions kept: no facial recognition, biometrics, emotion
recognition, cross-camera identity tracking or employee scoring.

Deferred from Phase 4:
- Frigate integration (optional; would import Frigate events as detections)
- Live (real-time) analysis and sub-stream decoding; today analysis follows recording segments (minutes of delay)
- GPU execution providers (CUDA/OpenVINO); dwell time per person (needs longer-lived anonymous tracks)
- Face blurring in live view; time-ranged or tracked manual redaction regions

## Real-world integration blockers
- POS vendor, version and export/API capabilities (especially deleted-order and line-void events)
- Camera/NVR make, model, RTSP paths and codecs
- Host hardware for the edge stack (CPU/GPU, disk for 30 days of recording)
- Legal review (COMPLIANCE.md)
