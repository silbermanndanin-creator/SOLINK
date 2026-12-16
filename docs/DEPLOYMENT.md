# Deployment

> Before connecting StoreVision to a real POS or cameras, read [COMPLIANCE.md](COMPLIANCE.md) and get authorisation from the
> business owner. StoreVision only *reads* from POS and cameras; never change live POS or NVR configuration for it.

## Requirements

| | POS only (1–3 stores) | With recording (6 cameras × 30 days) |
|---|---|---|
| CPU | 2 vCPU | 4+ cores (no transcoding if cameras emit H.264) |
| RAM | 4 GB | 8 GB |
| Disk | 20 GB SSD | ~1.5–3 TB for 6 × 1080p H.264 at 2–4 Mbit/s for 30 days, plus 20 GB SSD for the DB |
| OS | Linux with Docker Engine 24+ and Compose v2 | same, on the store LAN |

Video analytics (optional, per camera) runs on the CPU in the worker. In development, one `yolox_tiny` inference took
about 21 ms on one core; at 2 frames/s with motion gating, a camera needs a fraction of a core plus FFmpeg decoding.
This has **not** been load-tested: as a starting estimate, budget one extra core per 3 analysed 1080p cameras and watch
the *recordings waiting* count on the Cameras & zones tab. `SV_ANALYTICS_DETECTOR=yolox_nano` is lighter. The models (~40 MB) are downloaded and hash-checked at image
build (`FETCH_MODELS=true` build arg); for an offline build, set it to `false` and copy the files into `SV_MODELS_DIR`
from a machine that ran `scripts/fetch-models.sh`. Without models, analytics cannot be enabled; everything else works.

## Docker Compose (production)

```bash
git clone <your fork> storevision && cd storevision
cp .env.example .env
./scripts/generate-secrets.sh
```

Paste the generated values into `.env`, keep `SV_ENVIRONMENT=production` and `SV_COOKIE_SECURE=true`. Then:

```bash
docker compose up -d --build
```

The stack includes the `mediamtx` video relay (image `bluenviron/mediamtx:1.22.1-ffmpeg`, not published on any port)
and a `recordings` volume shared with `api` and `worker`. Size that volume's disk for your retention period (see the
table above). The relay pulls cameras over RTSP/TCP, so the Docker host must be able to reach the camera VLAN.
This Compose stack was built and run on Linux (Docker 29, Compose v5) against a simulated RTSP camera with a password;
it has not yet run on Docker Desktop for Windows or against real store cameras. For a Windows store PC, follow
[WINDOWS_STORE_PC.md](WINDOWS_STORE_PC.md). `scripts/make-env.py` creates `.env` with fresh secrets (also usable on Windows
through Docker, no Python needed).

```bash
docker compose ps
```

```bash
docker compose exec -it api python -m app.cli create-org --name "Acme Chicken" --slug acme \
  --email owner@example.com --admin-name "Owner Name" --location-code PAR --location-name "Parramatta"
```

The API refuses to start in production with placeholder secrets, a non-Fernet encryption key, the default DB password or
insecure cookies. Migrations run automatically when the `api` container starts.

### TLS and remote access

`web` binds to `127.0.0.1:3000` by default. Expose it through one of:
- a reverse proxy on the host with a real certificate (example Caddyfile below),
- a VPN (WireGuard/Tailscale) to the host,
- an outbound tunnel (e.g. Cloudflare Tunnel) with access policies.

```
storevision.example.com {
    reverse_proxy 127.0.0.1:3000 {
        header_up X-Forwarded-For {remote_host}
    }
}
```

The proxy must overwrite `X-Forwarded-For` as above (the API uses it for per-IP rate limiting). Never expose `api`, `db`, `redis`, cameras or the NVR to the internet.

### Evidence share links

Share links (`/share/evidence/<token>`) are served by the web app like every other page. External recipients (police,
insurers) can only use them if they can reach that address. Options, from most to least restrictive:
- download the package yourself and hand it over on removable media or a secure file transfer;
- expose only `/share/evidence/*` and `/api/share/evidence/*` through the reverse proxy or tunnel, with everything else
  kept behind the VPN;
- expose the whole UI (it still needs a login).

Making any of it reachable from the internet is a decision for the business owner. Set `SV_PUBLIC_BASE_URL` to the public
origin so the copied link is complete.

### POS file drops

Mount the folder your back-office software exports to by setting `SV_IMPORT_FOLDER` in `.env` (mounted read-only at
`/pos-drop`), then create a **Folder** integration with `folder_path=/pos-drop`. The worker scans it every 5 minutes;
files already imported are skipped by content hash.

### Demo mode

Set `SV_DEMO_MODE=true`, restart, then load the demonstration data:

```bash
docker compose exec api python -m app.cli seed-demo
```

Demo data is clearly labelled in the UI and can be reset from Settings. Disable demo mode for real deployments.

## Local development

Prerequisites: PostgreSQL 16, Redis/Valkey (optional), Python 3.12+, Node 22.

```bash
./scripts/dev-setup.sh
```

Create the `storevision` role and the `storevision` and `storevision_test` databases as printed, then:

```bash
./scripts/dev-run.sh
```

This applies migrations, seeds demo data if absent, and starts the API on :8000 and Next.js dev on :3000 with Celery tasks
run in-process (`SV_TASKS_EAGER=true`).

## Backups

```bash
./scripts/backup.sh /var/backups/storevision
```

Writes a `pg_dump` custom-format file and a tarball of the `/data` volume, each with a `.sha256`. Set `BACKUP_GPG_RECIPIENT`
to encrypt them. Run nightly from cron and copy off-site. **Back up `SV_CREDENTIAL_ENCRYPTION_KEY` separately** — without it,
stored camera/POS credentials cannot be decrypted (re-enter them if lost); everything else is unaffected.

Restore (destructive — asks for confirmation):

```bash
./scripts/restore.sh /var/backups/storevision/storevision-db-<stamp>.dump /var/backups/storevision/storevision-data-<stamp>.tar.gz
```

Test a restore at least quarterly on a separate host.

## Upgrades

```bash
./scripts/backup.sh && git pull && docker compose up -d --build
```

Migrations are forward-only in production; take a backup first. Check `docs/PROGRESS.md` for breaking changes.

## Troubleshooting

| Symptom | Check / fix |
|---|---|
| `api` exits with `insecure production configuration` | Regenerate secrets with `scripts/generate-secrets.sh`; ensure `SV_COOKIE_SECURE=true` |
| `api` exits with `unable to decrypt stored credential` | `SV_CREDENTIAL_ENCRYPTION_KEY` changed. Restore the original key, or re-enter the camera/POS credentials |
| Login loops back to the login page | Over plain HTTP with `SV_COOKIE_SECURE=true` the browser drops the cookie. Use HTTPS, or set false only for local testing |
| `403 CSRF token missing` from scripts | Use a bearer token (`POST /api/auth/login` with `issue_bearer: true`) instead of cookies |
| `429 rate limit exceeded` | Too many requests from one IP; check the proxy sets `X-Forwarded-For` so users aren't sharing one IP |
| Account locked | Wait 15 minutes, or a user with *users.manage* can use Settings → Users → **Reset password**, which also clears the lockout and signs the user out everywhere |
| Import `completed_with_errors` | Open the job: each failed row lists the line number and reason (e.g. unparseable time, non-existent DST time, unknown event value). Fix the mapping and retry; already-imported rows are skipped |
| Imported times are off by 1 h | Check the integration timezone and whether the export already includes an offset; check DST rows flagged ambiguous |
| Exception rules show "unavailable" | The integration doesn't declare the capability (e.g. `deletion_events`). Only declare capabilities your export really has |
| Evidence panel says "No camera linked" | Locations → register → Link camera |
| Evidence panel says "No recorded footage" | Check the camera's status on Live Cameras / Locations, that recording is on, and the video retention period. The newest minute may not be indexed yet (indexed every 60 s) |
| Camera stays *Offline* | `docker compose logs mediamtx`: wrong RTSP path or credentials, camera unreachable from the host, or TCP RTSP not supported. Test with `ffprobe -rtsp_transport tcp 'rtsp://…'` from the host |
| Camera *Degraded* | Stream is up but no recording is being written: check disk space and permissions on the `recordings` volume (`recordings-init` must have run) |
| Live tile says unavailable | The relay starts HLS on demand; the tile retries every 8 s. Check `GET /api/media/status` and the camera status |
| Video health shows *Unknown* | The API cannot reach the relay: `docker compose ps mediamtx`, check `SV_MEDIA_RELAY_PASSWORD` matches |
| Sync confidence low | Calibrate the register (CAMERA_SETUP.md §4) |
| No emails | Set `SV_SMTP_*`; check `docker compose logs worker` for `email not sent` |
| Folder imports not running | `docker compose logs beat worker`; check `SV_IMPORT_FOLDER` path and file permissions |
| Check health | `curl -s localhost:3000/api/health` → `{"status":"ok","database":true,...}` |

Logs: `docker compose logs -f api worker`. Logs are redacted for credentials and card-like numbers.
