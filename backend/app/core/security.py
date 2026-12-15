"""Security primitives: password hashing, session tokens, credential encryption, MFA,
short-lived media tokens and webhook signatures."""
import base64
import hashlib
import hmac
import secrets
import time
from datetime import datetime, timedelta

import jwt
import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.fernet import Fernet, InvalidToken

from app.core.config import get_settings
from app.core.timeutil import UTC

_ph = PasswordHasher()  # Argon2id with library defaults (memory-hard)
MIN_PASSWORD_LENGTH = 12


def hash_password(password: str) -> str:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
    return _ph.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _ph.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


# ---- opaque session tokens (only a SHA-256 hash is stored server-side) ----
def new_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# ---- encryption at rest for camera / integration credentials ----
def _fernet() -> Fernet:
    s = get_settings()
    key = s.credential_encryption_key
    if not key:
        if s.environment == "production":
            raise RuntimeError("SV_CREDENTIAL_ENCRYPTION_KEY must be set in production")
        # Development fallback: derive from secret_key so dev data stays readable across restarts.
        key = base64.urlsafe_b64encode(hashlib.sha256(("cred:" + s.secret_key).encode()).digest()).decode()
    return Fernet(key.encode() if isinstance(key, str) else key)


def encrypt_secret(plain: str | None) -> str | None:
    if plain is None or plain == "":
        return None
    return _fernet().encrypt(plain.encode()).decode()


def decrypt_secret(token: str | None) -> str | None:
    if not token:
        return None
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken as exc:
        raise RuntimeError("unable to decrypt stored credential (wrong encryption key?)") from exc


# ---- MFA (RFC 6238 TOTP) ----
def new_totp_secret() -> str:
    return pyotp.random_base32()


def totp_uri(secret: str, email: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name="StoreVision")


def verify_totp(secret: str, code: str) -> bool:
    return bool(code) and pyotp.TOTP(secret).verify(code.strip(), valid_window=1)


# ---- short-lived signed tokens for media access ----
def issue_media_token(*, org_id: int, user_id: int, camera_id: int, start: datetime, end: datetime,
                      ttl_seconds: int | None = None, kind: str = "playback") -> str:
    s = get_settings()
    ttl = ttl_seconds or s.media_token_ttl_seconds
    now = datetime.now(UTC)
    payload = {"sub": str(user_id), "org": org_id, "cam": camera_id, "s": int(start.timestamp()),
               "e": int(end.timestamp()), "iat": int(now.timestamp()),
               "exp": int((now + timedelta(seconds=ttl)).timestamp()), "typ": "media", "k": kind}
    return jwt.encode(payload, s.secret_key, algorithm="HS256")


def verify_media_token(token: str) -> dict:
    payload = jwt.decode(token, get_settings().secret_key, algorithms=["HS256"])
    if payload.get("typ") != "media":
        raise jwt.InvalidTokenError("wrong token type")
    return payload


# ---- webhook signatures: header "t=<unix>,v1=<hex hmac_sha256(secret, f'{t}.{body}')>" ----
def sign_webhook(secret: str, body: bytes, ts: int | None = None) -> str:
    ts = ts or int(time.time())
    mac = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={ts},v1={mac}"


def verify_webhook(secret: str, body: bytes, header: str | None, tolerance: int = 300) -> bool:
    if not header:
        return False
    try:
        parts = dict(p.split("=", 1) for p in header.split(","))
        ts = int(parts["t"])
        sig = parts["v1"]
    except (ValueError, KeyError):
        return False
    if abs(time.time() - ts) > tolerance:
        return False
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig)
