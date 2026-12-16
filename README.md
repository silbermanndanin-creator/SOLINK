# StoreVision

Self-hosted loss-prevention platform for restaurants and retail. StoreVision links **POS transactions** to **CCTV footage** and raises
**explainable exceptions** (deleted cash orders, voids, refunds, discounts, no-sale drawer openings, and more) for **human review**.

> StoreVision is an independent, clean-room implementation built from publicly documented *categories* of functionality.
> It contains no third-party proprietary code, branding, assets or private APIs. See [docs/RESEARCH.md](docs/RESEARCH.md).

**Status: Phase 4 complete (POS exceptions, live/recorded/transaction-linked video, investigations and evidence packages, opt-in on-premises video analytics).**
See [docs/PROGRESS.md](docs/PROGRESS.md) for exactly what is and is not implemented.

## What it does today (Phases 1–4)

| Area | Implemented |
|---|---|
| POS ingestion | Vendor-neutral canonical event model; Lightspeed Restaurant O-Series report exports (Sales Feed, Deleted Orders) without column mapping; CSV upload with a 4-step mapping wizard; watched-folder imports; signed webhooks; generic REST pull; read-only SQL pull; append-only event log; dedupe; retry-safe jobs; final-only export warning |
| Exceptions | 17 built-in rules (A–Q), JSON rule builder with dry-run, explainable 0–100 review-priority score, data-completeness indicator, capability gating, dedupe and cooldowns |
| Review | Six review statuses, mandatory notes, adverse findings restricted to authorised reviewers, append-only review history |
| Video | MediaMTX relay (internal only): RTSP cameras, audio stripped by default, continuous fMP4 recording, live HLS grid, playback timeline with gaps and exception markers, MP4 clip export (stream copy) with a SHA-256 evidence manifest, camera health monitoring with offline alerts. Browsers get video only through the API with short-lived per-camera tokens; viewing and exports are audited |
| Investigations | Cases linking transactions, exceptions and clips; append-only notes; assignment; findings (adverse ones restricted to authorised reviewers); automatic retention holds; chain of custody |
| Evidence | Zip packages with POS records, event timestamps, camera details, clips, notes, chain of custody and a SHA-256 manifest; expiring, download-limited, passcode-protected share links for external recipients; manual redaction and optional automatic face blurring producing labelled copies (originals untouched) |
| Video analytics | Off by default; per-camera opt-in with a recorded privacy acknowledgement. On-premises (ONNX Runtime, Apache-2.0 YOLOX) analysis of recordings: motion search by area of the picture, anonymous people/vehicle counts, queue length with an estimated wait from POS transactions, counting lines, after-hours presence alerts with face-blurred snapshots, reviewable detections linked to playback. No face recognition, identification or cross-camera tracking |
| Transaction ↔ video | Register↔camera mapping, per-register and per-camera clock offsets, calibration history (including from the player), sync confidence, evidence player at the calibrated moment, explicit "no footage" and gap reporting |
| Transaction explorer | 17 filters, sort, pagination, totals, saved searches, CSV export (audited), receipt view, keyboard shortcuts |
| Dashboard & reports | KPIs, hourly sales, normalised weekly exception rates, camera health, alerts, daily and weekly reports (suspicious activity kept separate from verified losses), location comparison (CSV), scheduled report emails |
| Security | Argon2 passwords, TOTP MFA, lockout, RBAC with location scoping, tenant isolation, CSRF, rate limits, encrypted credentials, log redaction, audit log, retention policies |
| Demo mode | Clearly labelled synthetic chicken-shop dataset: 2 stores, 5 registers, 6 cameras, 30 days, ~560 tx/day/store, resettable. With the relay running, demo cameras stream and record a synthetic test pattern (no historical footage) |

## Quick start (Docker)

```bash
cp .env.example .env
./scripts/generate-secrets.sh   # paste the output into .env
docker compose up -d --build
```

Then load the demonstration data (optional; set `SV_DEMO_MODE=true` in `.env` first):

```bash
docker compose exec api python -m app.cli seed-demo
```

Open http://localhost:3000. Demo users (password `StoreVision-Demo-2026!`): `demo.owner@`, `demo.lp@`, `demo.manager@` (one store), `demo.viewer@` (one store) — all `@storevision.local`.

To create a real organisation instead (you are prompted for the owner password, so it never appears in shell history):

```bash
docker compose exec -it api python -m app.cli create-org --name "My Restaurants" --slug my-restaurants \
  --email you@example.com --admin-name "Your Name" --location-code STORE1 --location-name "Main Street"
```

## Local development (no Docker)

See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md#local-development). Short version:

```bash
./scripts/dev-setup.sh
```

```bash
./scripts/fetch-models.sh   # optional: video analytics models (YOLOX tiny, YuNet), SHA-256 checked
```

```bash
./scripts/dev-run.sh
```

```bash
./scripts/test.sh
```

## Documentation

| Doc | Contents |
|---|---|
| [ARCHITECTURE](docs/ARCHITECTURE.md) | Components, data flow, time model, design decisions |
| [DATABASE](docs/DATABASE.md) | Schema, append-only guarantees, money and time conventions |
| [POS_INTEGRATION](docs/POS_INTEGRATION.md) | Canonical format, CSV mapping, webhooks, adapters, capabilities |
| [CAMERA_SETUP](docs/CAMERA_SETUP.md) | Video relay, cameras, live/playback/export, health, register mapping, clock calibration, audio |
| [SECURITY](docs/SECURITY.md) | Threat model and controls |
| [COMPLIANCE](docs/COMPLIANCE.md) | Australian surveillance, privacy and workplace obligations (not legal advice) |
| [DEPLOYMENT](docs/DEPLOYMENT.md) | Docker, TLS, backups, upgrades, troubleshooting |
| [WINDOWS_STORE_PC](docs/WINDOWS_STORE_PC.md) | Installing on the store's Windows PC and linking the Hikvision NVR |
| [TESTING](docs/TESTING.md) | Test suites and acceptance-test status |
| [ROADMAP](docs/ROADMAP.md) / [PROGRESS](docs/PROGRESS.md) | Phases and current state |
| [RESEARCH](docs/RESEARCH.md) | Functional research, sources and unverified assumptions |
| [THIRD_PARTY_LICENSES](docs/THIRD_PARTY_LICENSES.md) | Dependencies and licences |

Interactive API docs are served at `/api/docs` (OpenAPI JSON at `/api/openapi.json`) when `SV_ENVIRONMENT` is not `production`; they load Swagger UI from a public CDN, so they are disabled in production. A static export is kept in `docs/openapi.json`.

## Important limitations

- **An exception is not a finding of wrongdoing.** Flagged values are never presented as losses. Only reviewer-recorded, substantiated amounts appear as losses.
- Detection quality depends on what your POS exports. A POS that only exports completed sales **cannot** reveal deleted orders; StoreVision tells you which rules are unavailable rather than guessing.
- Live view is HLS (a few seconds of latency); WebRTC and ONVIF discovery are not implemented. H.265 cameras record but may not play in every browser.
- The Docker Compose stack was run on Linux against a simulated password-protected RTSP camera (Hikvision path layout), not yet on Windows/Docker Desktop or real store cameras. Store PC guide: [docs/WINDOWS_STORE_PC.md](docs/WINDOWS_STORE_PC.md).
- Technical controls do not by themselves make a deployment lawful. Read [docs/COMPLIANCE.md](docs/COMPLIANCE.md) and get advice.
