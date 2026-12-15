from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import CSRF_COOKIE, SESSION_COOKIE, Scope, client_ip, get_scope
from app.core.config import get_settings
from app.core.db import get_db
from app.core.ratelimit import limiter
from app.core.security import (decrypt_secret, encrypt_secret, hash_password, new_token, new_totp_secret,
                               token_hash, totp_uri, verify_password, verify_totp)
from app.core.timeutil import utcnow
from app.models import Location, Organisation, User, UserSession
from app.services.audit import audit

router = APIRouter(prefix="/api/auth", tags=["auth"])
MAX_FAILED = 5
LOCK_MINUTES = 15
_DUMMY_HASH = None


class LoginIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=256)
    totp_code: str | None = Field(default=None, max_length=10)
    issue_bearer: bool = False


def _dummy_verify(password: str) -> None:
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = hash_password("timing-equaliser-password")
    verify_password(_DUMMY_HASH, password)


def user_payload(db: Session, user: User, scope_locs: set[int] | None) -> dict:
    org = db.get(Organisation, user.organisation_id)
    q = select(Location).where(Location.organisation_id == user.organisation_id).order_by(Location.name)
    locs = [l for l in db.scalars(q) if scope_locs is None or l.id in scope_locs]
    return {
        "id": user.id, "email": user.email, "full_name": user.full_name, "role": user.role.name,
        "permissions": sorted(user.permission_codes), "mfa_enabled": user.mfa_enabled,
        "organisation": {"id": org.id, "name": org.name, "timezone": org.timezone, "currency": org.currency,
                         "is_demo": org.is_demo},
        "locations": [{"id": l.id, "code": l.code, "name": l.name, "timezone": l.timezone, "is_demo": l.is_demo}
                      for l in locs],
        "all_locations": user.all_locations,
    }


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    s = get_settings()
    ip = client_ip(request) or "unknown"
    email = body.email.lower()
    if not limiter.hit(f"login:{ip}", s.login_rate_limit_per_minute) or \
            not limiter.hit(f"login-email:{email}", s.login_rate_limit_per_minute):
        raise HTTPException(429, "too many login attempts; try again shortly")
    user = db.scalar(select(User).where(User.email == email))
    now = utcnow()
    if user is None:
        _dummy_verify(body.password)
        audit(db, action="auth.login_failed", org_id=None, ip=ip, details={"email": email, "reason": "unknown_user"})
        db.commit()
        raise HTTPException(401, "invalid email or password")
    if user.locked_until and user.locked_until > now:
        raise HTTPException(423, "account temporarily locked after repeated failures")
    if not user.is_active or not verify_password(user.password_hash, body.password):
        user.failed_logins += 1
        if user.failed_logins >= MAX_FAILED:
            user.locked_until = now + timedelta(minutes=LOCK_MINUTES)
            user.failed_logins = 0
        audit(db, action="auth.login_failed", org_id=user.organisation_id, user_id=user.id, ip=ip)
        db.commit()
        raise HTTPException(401, "invalid email or password")
    if user.mfa_enabled:
        if not body.totp_code:
            raise HTTPException(401, "mfa_required")
        if not verify_totp(decrypt_secret(user.mfa_secret_enc) or "", body.totp_code):
            user.failed_logins += 1
            audit(db, action="auth.mfa_failed", org_id=user.organisation_id, user_id=user.id, ip=ip)
            db.commit()
            raise HTTPException(401, "invalid MFA code")
    user.failed_logins = 0
    user.last_login_at = now
    token, csrf = new_token(), new_token(24)
    sess = UserSession(user_id=user.id, token_hash=token_hash(token), csrf_token=csrf, mfa_verified=True,
                       expires_at=now + timedelta(hours=s.session_ttl_hours), ip=ip,
                       user_agent=(request.headers.get("user-agent") or "")[:300])
    db.add(sess)
    audit(db, action="auth.login", org_id=user.organisation_id, user_id=user.id, ip=ip)
    db.commit()
    max_age = s.session_ttl_hours * 3600
    response.set_cookie(SESSION_COOKIE, token, httponly=True, secure=s.cookie_secure, samesite="lax", max_age=max_age, path="/")
    response.set_cookie(CSRF_COOKIE, csrf, httponly=False, secure=s.cookie_secure, samesite="lax", max_age=max_age, path="/")
    out = {"user": user_payload(db, user, None if user.all_locations else _locs(db, user)), "csrf_token": csrf}
    if body.issue_bearer:
        out["token"] = token
    return out


def _locs(db: Session, user: User) -> set[int]:
    from app.models import UserLocationAccess
    return set(db.scalars(select(UserLocationAccess.location_id).where(UserLocationAccess.user_id == user.id)).all())


@router.post("/logout")
def logout(response: Response, scope: Scope = Depends(get_scope), db: Session = Depends(get_db)):
    sess = db.get(UserSession, scope.session.id)
    sess.revoked_at = utcnow()
    audit(db, action="auth.logout", org_id=scope.org_id, user_id=scope.user.id, ip=scope.ip)
    db.commit()
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
def me(scope: Scope = Depends(get_scope), db: Session = Depends(get_db)):
    return {"user": user_payload(db, scope.user, scope.location_ids), "csrf_token": scope.session.csrf_token}


@router.post("/mfa/setup")
def mfa_setup(scope: Scope = Depends(get_scope), db: Session = Depends(get_db)):
    user = db.get(User, scope.user.id)
    if user.mfa_enabled:
        raise HTTPException(409, "MFA already enabled")
    secret = new_totp_secret()
    user.mfa_secret_enc = encrypt_secret(secret)
    db.commit()
    return {"secret": secret, "otpauth_uri": totp_uri(secret, user.email)}


class CodeIn(BaseModel):
    code: str = Field(min_length=6, max_length=10)


@router.post("/mfa/enable")
def mfa_enable(body: CodeIn, scope: Scope = Depends(get_scope), db: Session = Depends(get_db)):
    user = db.get(User, scope.user.id)
    if not user.mfa_secret_enc or not verify_totp(decrypt_secret(user.mfa_secret_enc), body.code):
        raise HTTPException(400, "invalid code")
    user.mfa_enabled = True
    audit(db, action="auth.mfa_enabled", org_id=scope.org_id, user_id=user.id, ip=scope.ip)
    db.commit()
    return {"mfa_enabled": True}


class PasswordChangeIn(BaseModel):
    current_password: str
    new_password: str = Field(min_length=12, max_length=256)


@router.post("/change-password")
def change_password(body: PasswordChangeIn, scope: Scope = Depends(get_scope), db: Session = Depends(get_db)):
    user = db.get(User, scope.user.id)
    if not verify_password(user.password_hash, body.current_password):
        raise HTTPException(400, "current password incorrect")
    user.password_hash = hash_password(body.new_password)
    # revoke all other sessions
    for s in db.scalars(select(UserSession).where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None),
                                                  UserSession.id != scope.session.id)):
        s.revoked_at = utcnow()
    audit(db, action="auth.password_changed", org_id=scope.org_id, user_id=user.id, ip=scope.ip)
    db.commit()
    return {"ok": True}
