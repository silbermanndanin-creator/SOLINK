# Research

## Method and limits

Research was done on 2026-12-15 from the development container. Its network policy blocked several hosts (DNS `ENOTFOUND`),
so **the reference product's public pages could not be read**. Everything said below about that product is an
**unverified assumption** from general industry knowledge and must be checked against its public website before being relied on.
No proprietary code, private APIs, documentation behind logins, screenshots, branding or assets were used.

| URL | Result |
|---|---|
| https://solink.com/ | Failed (DNS blocked) |
| https://solink.com/ai-cloud-vms/ | Failed (DNS blocked) |
| https://solink.com/data/ | Failed (DNS blocked) |
| https://solink.com/solutions/loss-prevention/ | Failed (DNS blocked) |
| https://solink.com/solutions/restaurants/ | Failed (DNS blocked) |
| https://solink.com/solutions/quick-service-restaurants/ | Failed (DNS blocked) |
| https://solink.com/vision-intelligence-platform/ | Failed (DNS blocked) |
| https://solink.com/video-alarms/ | Failed (DNS blocked) |
| https://www.onvif.org/profiles/ | Failed (DNS blocked) |
| https://onnxruntime.ai/ | Failed (DNS blocked) |
| https://github.com/bluenviron/mediamtx | **Read** |
| https://github.com/blakeblackshear/frigate | **Read** |

To complete this document, allow those hosts in the environment's network settings and re-run the research step.

## Functional categories (unverified assumptions)

The brief describes the reference product as combining video and POS data for multi-location operators. Products in this
category (POS-exception reporting + cloud/hybrid VMS) commonly offer:

| # | Category | Assumed capability | StoreVision equivalent | Phase |
|---|---|---|---|---|
| 1 | POS + video | Search transactions and jump to the matching footage | Transaction explorer with evidence windows, register↔camera mapping, clock calibration | 1 (video playback in 2) |
| 2 | Exception reporting | Rules for voids, refunds, discounts, no-sales, deleted orders | Rules A–O, rule builder, dry-run, scoring, review workflow | 1 |
| 3 | Multi-location dashboards | KPIs across stores, comparisons | Overview, normalised rates per 100 tx, location filter | 1 |
| 4 | Cloud/hybrid VMS | Live view and recorded playback in the browser | MediaMTX relay, WebRTC/HLS, recording, timeline | 2 |
| 5 | Clips & sharing | Save and share clips/evidence | Saved clips, investigations, evidence packages with SHA-256 manifest | 2–3 |
| 6 | Alerts / alarms | Notifications for events, possibly monitored alarms | In-app/email alerts with cooldowns; no third-party monitoring service | 1 (camera alerts 2) |
| 7 | Video analytics | People/vehicle detection, occupancy, queues | Optional on-prem detection on sub-streams, anonymous counts only | 4 |
| 8 | Camera health | Offline/recording-gap alerts | Health events now; active probing in Phase 2 | 1–2 |
| 9 | Reports | Scheduled emails | Daily exception reports, scheduled email | 1 |

Explicitly **not** replicated: facial recognition, biometric identification, emotion recognition, cross-camera identity tracking,
"risk scores" for employees, or any automated disciplinary output.

## Open-source building blocks (verified)

### MediaMTX — https://github.com/bluenviron/mediamtx (MIT)
- Zero-dependency media server/proxy, single binary (Linux/Windows/macOS).
- Publish/read via RTSP, WebRTC, HLS, RTMP, SRT, MPEG-TS, RTP and Media-over-QUIC, with automatic protocol conversion.
- Records to disk (fMP4 or MPEG-TS) and plays recordings back.
- Authentication via internal users, HTTP callback or **JWT**; hooks on connect/read/publish; Control API; Prometheus metrics;
  hot reload; always-available streams.
- **Decision:** use MediaMTX in Phase 2 for RTSP ingest → WebRTC/HLS, recording and playback, with StoreVision issuing short-lived
  JWTs (already implemented in `core/security.py`). Playback API details must be confirmed from its docs (not in the README).

### Frigate — https://github.com/blakeblackshear/frigate (MIT; name/logo are trademarks, not licensed)
- Local NVR with real-time object detection (OpenCV + TensorFlow), motion-gated so detection runs only where motion occurs;
  GPU/accelerator recommended (Coral supported).
- 24/7 and object-based retention recording; RTSP re-streaming; WebRTC/MSE live view; MQTT; Home Assistant integration.
- **Decision:** optional Phase 4 integration (consume its MQTT/HTTP events) for sites that already run it; StoreVision's own
  analytics will follow the same motion-gated, sub-stream, on-premises approach. Do not reuse Frigate branding.

### ONVIF (unverified — site blocked)
Assumed from general knowledge: Profile S (streaming, PTZ, video configuration), Profile T (advanced streaming incl. H.265,
event handling), Profile G (edge recording and playback). Used only for optional discovery and stream URI lookup in Phase 2.

### ONNX Runtime (unverified — site blocked)
Assumed: MIT-licensed cross-platform inference engine with CPU, CUDA, OpenVINO, TensorRT execution providers. Candidate for
Phase 4. **Model weights need separate licence review** (several popular detectors are AGPL-3.0).

## Domain assumptions for the pilot site (to confirm with the owner)

- ~500–600 transactions/day/store, peaks at lunch and dinner, catering orders, cash and card (EFTPOS) tenders.
- Multiple registers plus ticket/order numbers; POS brand **unknown**; existing NVR/camera brand **unknown**.
- Prices GST-inclusive; cash rounded to 5 cents (1c/2c coins withdrawn); NSW (Australia/Sydney, AEST/AEDT).
- Many fresh-food items are GST-free, so `gross / 11` is not reliable GST — use POS-reported GST where available.
- Whether the POS exports deleted/abandoned orders is the single most important unknown for detection quality.
