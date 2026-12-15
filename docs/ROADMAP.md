# Roadmap

Each phase is completed and validated (tests + acceptance criteria) before the next starts. POS exception detection and
transaction-linked video take priority over AI features.

## Phase 1 — Core platform ✅ (complete, see PROGRESS.md)
Architecture, authentication (MFA, RBAC, location scoping), database + migrations, POS ingestion (CSV wizard, folder, webhook,
REST, read-only SQL), transaction explorer, rule engine A–O + rule builder, exception review, dashboard, alerts, reports,
retention, audit, transaction↔camera mapping and calibration (metadata), demonstration environment.

## Phase 2 — Video
- MediaMTX service in Compose; camera onboarding pushes paths to MediaMTX via its Control API (credentials server-side only)
- Live view (WebRTC, HLS fallback) with short-lived JWTs per camera
- Continuous recording (fMP4 segments) indexed into `video_segments`; storage-aware retention
- Playback timeline with gaps, transaction and exception markers; the existing evidence panel plays real footage
- MP4 clip export (FFmpeg remux, no re-encode) with SHA-256
- Camera health monitor: RTSP probe, frame freshness, recording-gap detection, offline alerts (AT14)
- Restart recovery test for api/worker/relay (AT15)
- Optional ONVIF discovery and stream URI lookup
- Calibration UI from the video player ("this is the moment")

## Phase 3 — Investigations & evidence
- Investigations API/UI: link transactions, exceptions and clips; notes; assignment; status; outcome (AT8)
- Evidence package: clips + receipt + event log + review history + manifest with SHA-256 per file and chain-of-custody log (AT9)
- Automatic retention holds for evidence
- Notification channels (email, webhook), per-user preferences, escalation
- Report builder, scheduled PDFs; multi-location comparisons
- Access/correction request workflow (APP 12/13); surveillance-notice tracking per location

## Phase 4 — Computer vision (on-premises, opt-in)
- Motion search on recordings; anonymous person/vehicle detection on sub-streams (ONNX Runtime, licence-reviewed models)
- Anonymous people counting, queue length/wait time, after-hours presence alerts
- Optional Frigate integration
- Hard exclusions: facial recognition, biometrics, emotion recognition, cross-camera identity tracking, employee scoring

## Real-world integration blockers
- POS vendor, version and export/API capabilities (especially deleted-order and line-void events)
- Camera/NVR make, model, RTSP paths and codecs
- Host hardware for the edge stack (CPU/GPU, disk for 30 days of recording)
- Legal review (COMPLIANCE.md)
