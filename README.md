# StoreVision

Self-hosted loss-prevention platform for restaurants and retail. StoreVision links **POS transactions** to **CCTV footage** and raises
**explainable exceptions** (deleted cash orders, voids, refunds, discounts, no-sale drawer openings, and more) for **human review**.

> StoreVision is an independent, clean-room implementation built from publicly documented *categories* of functionality.
> It contains no third-party proprietary code, branding, assets or private APIs. See [docs/RESEARCH.md](docs/RESEARCH.md).

**Status: Phase 1 complete (POS exceptions + transaction-linked video metadata).** Live video, recording and clip export are Phase 2.
See [docs/PROGRESS.md](docs/PROGRESS.md) for exactly what is and is not implemented.

## What it does today (Phase 1)

| Area | Implemented |
|---|---|
| POS ingestion | Vendor-neutral canonical event model; CSV upload with a 4-step mapping wizard; watched-folder imports; signed webhooks; generic REST pull; read-only SQL pull; append-only event log; dedupe; retry-safe jobs; final-only export warning |
| Exceptions | 15 built-in rules (A–O), JSON rule builder with dry-run, explainable 0–100 review-priority score, data-completeness indicator, capability gating, dedupe and cooldowns |
| Review | Six review statuses, mandatory notes, adverse findings restricted to authorised reviewers, append-only review history |
| Transaction ↔ video | Register↔camera mapping, per-register and per-camera clock offsets, calibration history, sync confidence, explicit "no footage" and gap reporting |
| Transaction explorer | 17 filters, sort, pagination, totals, saved searches, CSV export (audited), receipt view, keyboard shortcuts |
| Dashboard | KPIs, hourly sales, normalised weekly exception rates, camera health, alerts, reports, scheduled report emails |
| Security | Argon2 passwords, TOTP MFA, lockout, RBAC with location scoping, tenant isolation, CSRF, rate limits, encrypted credentials, log redaction, audit log, retention policies |
| Demo mode | Clearly labelled synthetic chicken-shop dataset: 2 stores, 5 registers, 6 cameras, 30 days, ~560 tx/day/store, resettable |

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
| [CAMERA_SETUP](docs/CAMERA_SETUP.md) | Cameras, register mapping, clock calibration |
| [SECURITY](docs/SECURITY.md) | Threat model and controls |
| [COMPLIANCE](docs/COMPLIANCE.md) | Australian surveillance, privacy and workplace obligations (not legal advice) |
| [DEPLOYMENT](docs/DEPLOYMENT.md) | Docker, TLS, backups, upgrades, troubleshooting |
| [TESTING](docs/TESTING.md) | Test suites and acceptance-test status |
| [ROADMAP](docs/ROADMAP.md) / [PROGRESS](docs/PROGRESS.md) | Phases and current state |
| [RESEARCH](docs/RESEARCH.md) | Functional research, sources and unverified assumptions |
| [THIRD_PARTY_LICENSES](docs/THIRD_PARTY_LICENSES.md) | Dependencies and licences |

Interactive API docs are served at `/api/docs` (OpenAPI JSON at `/api/openapi.json`) when `SV_ENVIRONMENT` is not `production`; they load Swagger UI from a public CDN, so they are disabled in production. A static export is kept in `docs/openapi.json`.

## Important limitations

- **An exception is not a finding of wrongdoing.** Flagged values are never presented as losses. Only reviewer-recorded, substantiated amounts appear as losses.
- Detection quality depends on what your POS exports. A POS that only exports completed sales **cannot** reveal deleted orders; StoreVision tells you which rules are unavailable rather than guessing.
- No live video, recording or MP4 export yet (Phase 2). Playback panels show the computed evidence window and state clearly when footage is missing.
- Technical controls do not by themselves make a deployment lawful. Read [docs/COMPLIANCE.md](docs/COMPLIANCE.md) and get advice.
