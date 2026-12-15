"""Request dependencies: authentication, CSRF, permissions and tenant/location scoping."""
from dataclasses import dataclass, field
from datetime import datetime

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import ColumnElement, false, select, true
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.security import token_hash
from app.core.timeutil import utcnow
from app.models import Location, User, UserLocationAccess, UserSession

SESSION_COOKIE = "sv_session"
CSRF_COOKIE = "sv_csrf"
CSRF_HEADER = "x-csrf-token"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


@dataclass
class Scope:
    user: User
    session: UserSession
    org_id: int
    permissions: set[str]
    location_ids: set[int] | None  # None => all locations in the organisation
    ip: str | None = None
    extra: dict = field(default_factory=dict)

    def can(self, perm: str) -> bool:
        return perm in self.permissions

    def require(self, perm: str) -> None:
        if perm not in self.permissions:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"missing permission: {perm}")

    def loc_filter(self, column) -> ColumnElement[bool]:
        if self.location_ids is None:
            return true()
        if not self.location_ids:
            return false()
        return column.in_(self.location_ids)

    def can_access_location(self, location_id: int | None) -> bool:
        return location_id is not None and (self.location_ids is None or location_id in self.location_ids)

    def check_object(self, obj, *, location_attr: str = "location_id") -> None:
        """404 (not 403) for objects outside the tenant or the user's locations: do not leak existence."""
        if obj is None or getattr(obj, "organisation_id", self.org_id) != self.org_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
        loc = getattr(obj, location_attr, None) if location_attr else None
        if location_attr and loc is not None and not self.can_access_location(loc):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _load_session(db: Session, token: str) -> UserSession | None:
    sess = db.scalar(select(UserSession).where(UserSession.token_hash == token_hash(token)))
    if sess is None or sess.revoked_at is not None or sess.expires_at <= utcnow():
        return None
    return sess


def get_scope(request: Request, db: Session = Depends(get_db)) -> Scope:
    token = None
    via_cookie = False
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        token = auth[7:].strip()
    elif SESSION_COOKIE in request.cookies:
        token = request.cookies[SESSION_COOKIE]
        via_cookie = True
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "authentication required")
    sess = _load_session(db, token)
    if sess is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "session expired or invalid")
    user = db.get(User, sess.user_id)
    if user is None or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "account disabled")
    if user.mfa_enabled and not sess.mfa_verified:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "MFA verification required")
    if via_cookie and request.method not in SAFE_METHODS:
        sent = request.headers.get(CSRF_HEADER)
        if not sent or sent != sess.csrf_token:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "CSRF token missing or invalid")
    if user.all_locations:
        locs: set[int] | None = None
    else:
        locs = set(db.scalars(
            select(UserLocationAccess.location_id).join(Location, Location.id == UserLocationAccess.location_id)
            .where(UserLocationAccess.user_id == user.id, Location.organisation_id == user.organisation_id)).all())
    return Scope(user=user, session=sess, org_id=user.organisation_id, permissions=user.permission_codes,
                 location_ids=locs, ip=client_ip(request))


def require(perm: str):
    def dep(scope: Scope = Depends(get_scope)) -> Scope:
        scope.require(perm)
        return scope
    return dep


def resolve_location_ids(scope: Scope, db: Session, location_id: int | None) -> list[int]:
    """Locations a query should cover: the requested one (if permitted) or all permitted ones."""
    if location_id is not None:
        loc = db.get(Location, location_id)
        scope.check_object(loc, location_attr="id")
        return [location_id]
    q = select(Location.id).where(Location.organisation_id == scope.org_id, scope.loc_filter(Location.id))
    return list(db.scalars(q).all())


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(422, f"invalid datetime: {value}") from exc
