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

## Media (Phase 2 design)

Browsers will receive only short-lived (5 min), single-camera, signed tokens for the MediaMTX relay; RTSP URLs and camera
credentials never leave the server. Token issuance/verification exists in `core/security.py` and is unit-tested.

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
