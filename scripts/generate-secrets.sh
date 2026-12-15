#!/usr/bin/env bash
# Prints fresh secrets for .env. Does not write any file.
set -euo pipefail
python3 - <<'PY'
import base64, secrets
print(f"POSTGRES_PASSWORD={secrets.token_urlsafe(24)}")
print(f"SV_SECRET_KEY={secrets.token_urlsafe(48)}")
print(f"SV_CREDENTIAL_ENCRYPTION_KEY={base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()}")
print(f"SV_MEDIA_RELAY_PASSWORD={secrets.token_urlsafe(24)}")
PY
