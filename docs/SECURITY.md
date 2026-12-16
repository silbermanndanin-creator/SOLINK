# Security

## Threat model (summary)

| Asset | Threats | Main controls |
|---|---|---|
| CCTV footage & POS data (personal information about staff and customers) | Unauthorised viewing, exfiltration, tampering | RBAC + location scoping, tenant isolation, audit log, append-only evidence tables, TLS, no public camera exposure |
| Camera / POS credentials | Leakage via API, logs, URLs, backups | Fernet encryption at rest, never returned, log redaction, key kept outside DB backups |
| User accounts | Credential stuffing, phishing, session theft | Argon2id, lockout, per-IP and per-email rate limits, TOTP MFA, HttpOnly SameSite cookies, CSRF tokens, session expiry |
| Review outcomes | Unfair or unauthorised adverse findings | `exceptions.finalize` permission, mandatory notes, append-only review history, audit |
| POS ingestion | Forged or replayed webhooks, SQL injection via read-only DB adapter | HMAC signatures with timestamps (300 s), dedupe, single-`SELECT` + `READ ONLY` transactions |

## Authentication

- Passwords: Argon2id (`argon2-cffi`), minimum 12 characters; constant-time dummy verification for unknown users.
- Lockout: 5 failed attempts → locked 15 minutes; failures audited.
- Rate limits: login 10/min per IP **and** per email; API 600/min per IP (Redis, in-memory fallback).
- MFA: TOTP (RFC 6238) via `pyotp`; secret encrypted; required at login once enabled. Owners and LP managers should enable it.
- Sessions: random 256-bit token; only its SHA-256 is stored; `HttpOnly`, `SameSite=Lax`, `Secure` in production; 12 h lifetime;
  logout revokes. API clients can request a bearer token (`issue_bearer`), which skips the CSRF check.
- CSRF: double-submit cookie (`sv_csrf`) + `X-CSRF-Token` header on every unsafe cookie-authenticated request.

## Authorisation

Permission-based RBAC (22 permissions) with default roles **owner**, **lp_manager**, **store_manager**, **viewer**.
Users can be limited to specific locations. Every query is filtered by organisation and permitted locations; objects outside
scope return **404** (not 403), so their existence isn't revealed. Covered by acceptance tests 10 and 11.

## Secrets

- `SV_SECRET_KEY`, `SV_CREDENTIAL_ENCRYPTION_KEY`, database password and SMTP password come from the environment only.
  `.env` is git-ignored. In production the app refuses to start with default or short secrets.
- Integration secrets (webhook signing secrets, REST tokens, DB URLs) and camera URLs/credentials are Fernet-encrypted.
  Webhook secrets are shown once at generation.
- Logs pass through a redaction filter (URL userinfo, `password=`/`token=`/`api_key=` values, bearer tokens, 13–19-digit
  numbers that could be card numbers). Covered by acceptance test 17.

## Media

- The MediaMTX relay is on the internal Compose network only and needs a password (`SV_MEDIA_RELAY_PASSWORD`, at least
  16 characters, enforced in production). Only local processes inside the relay container may publish, restricted by
  IP to 127.0.0.1.
- Browsers never see RTSP URLs, camera credentials or the relay. `POST /api/media/cameras/{id}/session` needs
  `video.view` and location scope. It returns a signed token for **one camera**:
  - it lasts `SV_MEDIA_TOKEN_TTL_SECONDS` (default 300 s);
  - it is of kind live or playback;
  - for playback, it covers **one time window** of at most 6 hours.
- The API proxies HLS and fMP4 only for that camera and window. It rewrites playlist URIs to carry the token. Requests
  with a path outside a strict allow-list pattern are rejected.
- Credentials are decrypted only to build the relay path's source URL. They are URL-encoded, and URLs containing `$` or
  whitespace are rejected, so the relay cannot expand or split them. Credentials are excluded from API responses, and
  stream URLs (without userinfo) are shown only to `cameras.manage`. Tests check that the camera password never
  appears in responses or logs.
- Audited:
  - live view (`video.live_viewed`) and playback (`video.playback_viewed`), with an optional purpose;
  - clip export (`video.exported`, with SHA-256) and download;
  - camera changes (`camera.updated`).
- Clips are stored under `/data/clips/<org>` with a SHA-256 for the MP4 and for its manifest. Retention follows the
  `clips` policy, and evidence holds are respected.

## Investigations and evidence sharing

- Cases, evidence links and exports use the same location scope as everything else (out of scope → 404). Linked items
  must belong to the case's location. Investigation notes are append-only (DB trigger). Removing evidence keeps the link
  with who, when and why.
- Evidence packages verify each clip's stored SHA-256 before packaging; a mismatch stops the export (409) and is audited.
  The manifest lists every file with its SHA-256; the package's own hash is stored and shown.
- **Share links** (`/share/evidence/<token>`): the token has 256 bits of randomness and only its SHA-256 is stored; the
  URL is shown once. Links expire (at most `SV_SHARE_LINK_MAX_HOURS`, default 168), allow at most 20 downloads, can be
  revoked, and can require a passcode (Argon2). Five wrong passcodes revoke the link. The public endpoints are rate-limited
  per IP (30/min), return the same 404 for unknown, expired, revoked and used-up links, and record every download with IP
  and user agent. Tokens are redacted from logs. Sharing a package that contains unredacted footage needs an explicit
  acknowledgement. Creating links needs `investigations.manage` and `video.export`.
- **Redaction** creates a new clip (re-encoded H.264, audio removed) with a derivative manifest naming the original and
  its SHA-256, the regions, method and reason. The original file is never modified. Optional automatic face blurring adds a
  face detector pass (YuNet, detection only); the manifest records the model, its SHA-256 and the warning that it can miss faces.

## Video analytics

- Runs on the server only, on recorded segments; nothing is sent to a third-party service. Models are downloaded once
  by `scripts/fetch-models.sh` and checked against pinned SHA-256 hashes before loading; a model with a wrong hash is
  treated as missing.
- `analytics.manage` (owner, LP manager) enables cameras, edits zones and reviews detections; `analytics.view` (also store
  managers) sees counts. Snapshots and thumbnails additionally need `video.view` and are served only from
  `data/analytics/` after a path check. All endpoints are scoped to the user's locations (404 outside).
- Enabling, zone changes, motion searches, snapshot views and reviews are audited.
- No face embeddings, biometric templates or cross-camera identifiers are computed or stored.

## Data protection

- No full card numbers or CVV are stored; POS card fields, if present, should be masked at source.
- Audit log (append-only) records logins, failures, exports, review decisions, rule changes, user and integration changes,
  calibrations, retention runs and demo resets, with IP and user agent. Audit details are scrubbed of secrets.
- Exports (CSV) are audited and capped at 100,000 rows.

## Deployment hardening checklist

- [ ] TLS reverse proxy (e.g. Caddy/nginx) in front of `web`; it must **overwrite** `X-Forwarded-For` (the API trusts it for per-IP rate limits)
- [ ] `SV_ENVIRONMENT=production`, `SV_COOKIE_SECURE=true`, strong generated secrets
- [ ] Only the reverse proxy is reachable from outside; `api`, `db`, `redis` stay on the internal Docker network
- [ ] Cameras/NVR on an isolated VLAN; no port forwarding
- [ ] MFA enabled for owners and LP managers
- [ ] Encrypted off-site backups; encryption key stored separately
- [ ] OS and container images patched; `docker compose pull && docker compose up -d --build` monthly
- [ ] Review the audit log and user list quarterly; remove leavers promptly

## Known gaps

- No SSO/OIDC yet. No per-user API keys (bearer tokens are session-scoped).
- Rate limiting is per process when Redis is unavailable.
- Content-Security-Policy is not yet set (Next.js inline scripts need a nonce setup); other security headers are.
- No automated dependency scanning in CI yet.

Report vulnerabilities privately to the repository owner.
