"""Create .env from .env.example with fresh random secrets. Refuses to overwrite an existing .env.

Linux/macOS:  python3 scripts/make-env.py
Windows (no Python needed, uses Docker Desktop), from the StoreVision folder in PowerShell:
    docker run --rm -v "${PWD}:/w" -w /w python:3.12-slim python scripts/make-env.py
"""
import base64
import re
import secrets
import sys
from pathlib import Path

root = Path(__file__).resolve().parent.parent
target, example = root / ".env", root / ".env.example"
if target.exists():
    sys.exit(".env already exists; not overwriting it (delete it first only if you really mean to: the "
             "encryption key in it is needed to read stored camera/POS credentials)")
values = {
    "POSTGRES_PASSWORD": secrets.token_urlsafe(24),
    "SV_SECRET_KEY": secrets.token_urlsafe(48),
    "SV_CREDENTIAL_ENCRYPTION_KEY": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
    "SV_MEDIA_RELAY_PASSWORD": secrets.token_urlsafe(24),
}
text = example.read_text()
for key, value in values.items():
    text, n = re.subn(rf"^{key}=.*$", f"{key}={value}", text, flags=re.M)
    if n != 1:
        sys.exit(f"{key} not found in .env.example")
target.write_text(text, newline="\n")
print("wrote .env with new secrets. Back it up somewhere safe (not in git): losing "
      "SV_CREDENTIAL_ENCRYPTION_KEY makes stored camera/POS passwords unreadable.")
