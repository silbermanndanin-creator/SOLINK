from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import Scope, get_scope, require
from app.api.serializers import iso
from app.core.config import get_settings
from app.core.db import get_db
from app.core.security import hash_password
from app.core.timeutil import utcnow
from app.models import AuditLog, Location, Notification, RetentionPolicy, Role, User, UserLocationAccess, UserSession
from app.services.audit import audit

router = APIRouter(prefix="/api", tags=["admin"])


def user_out(db, u: User) -> dict:
    locs = list(db.scalars(select(UserLocationAccess.location_id).where(UserLocationAccess.user_id == u.id)))
    return {"id": u.id, "email": u.email, "full_name": u.full_name, "role": u.role.name, "is_active": u.is_active,
            "all_locations": u.all_locations, "location_ids": locs, "mfa_enabled": u.mfa_enabled,
            "last_login_at": iso(u.last_login_at), "created_at": iso(u.created_at)}


@router.get("/users")
def list_users(scope: Scope = Depends(require("users.manage")), db: Session = Depends(get_db)):
    return [user_out(db, u) for u in db.scalars(select(User).where(User.organisation_id == scope.org_id).order_by(User.email))]


@router.get("/roles")
def list_roles(scope: Scope = Depends(require("users.manage")), db: Session = Depends(get_db)):
    return [{"id": r.id, "name": r.name, "description": r.description, "permissions": sorted(p.code for p in r.permissions)}
            for r in db.scalars(select(Role).order_by(Role.name))]


class UserIn(BaseModel):
    email: EmailStr
    full_name: str = Field(min_length=2, max_length=200)
    role: str
    password: str = Field(min_length=12, max_length=256)
    all_locations: bool = False
    location_ids: list[int] = Field(default_factory=list)


def _set_locations(db, scope, user: User, ids: list[int]):
    for lid in ids:
        scope.check_object(db.get(Location, lid), location_attr="id")
    for a in db.scalars(select(UserLocationAccess).where(UserLocationAccess.user_id == user.id)):
        db.delete(a)
    db.flush()
    for lid in set(ids):
        db.add(UserLocationAccess(user_id=user.id, location_id=lid))


@router.post("/users", status_code=201)
def create_user(body: UserIn, scope: Scope = Depends(require("users.manage")), db: Session = Depends(get_db)):
    role = db.scalar(select(Role).where(Role.name == body.role))
    if role is None:
        raise HTTPException(422, "unknown role")
    if db.scalar(select(User.id).where(User.email == body.email.lower())):
        raise HTTPException(409, "email already registered")
    u = User(organisation_id=scope.org_id, email=body.email.lower(), full_name=body.full_name, role_id=role.id,
             password_hash=hash_password(body.password), all_locations=body.all_locations)
    db.add(u)
    db.flush()
    _set_locations(db, scope, u, body.location_ids)
    audit(db, action="user.created", org_id=scope.org_id, user_id=scope.user.id, entity_type="user", entity_id=u.id,
          ip=scope.ip, details={"email": u.email, "role": role.name})
    db.commit()
    return user_out(db, u)


class UserPatch(BaseModel):
    role: str | None = None
    is_active: bool | None = None
    all_locations: bool | None = None
    location_ids: list[int] | None = None
    new_password: str | None = Field(default=None, min_length=12, max_length=256)
    unlock: bool | None = None


@router.patch("/users/{uid}")
def patch_user(uid: int, body: UserPatch, scope: Scope = Depends(require("users.manage")), db: Session = Depends(get_db)):
    u = db.get(User, uid)
    scope.check_object(u, location_attr="")
    if uid == scope.user.id and body.is_active is False:
        raise HTTPException(422, "you cannot deactivate yourself")
    if body.role:
        role = db.scalar(select(Role).where(Role.name == body.role))
        if role is None:
            raise HTTPException(422, "unknown role")
        u.role_id = role.id
    if body.is_active is not None:
        u.is_active = body.is_active
    if body.all_locations is not None:
        u.all_locations = body.all_locations
    if body.location_ids is not None:
        _set_locations(db, scope, u, body.location_ids)
    if body.unlock or body.new_password:
        u.failed_logins, u.locked_until = 0, None
    if body.new_password:
        if uid == scope.user.id:
            raise HTTPException(422, "use Change password for your own account")
        u.password_hash = hash_password(body.new_password)
        now = utcnow()
        for sess in db.scalars(select(UserSession).where(UserSession.user_id == uid, UserSession.revoked_at.is_(None))):
            sess.revoked_at = now  # force re-login everywhere
    details = body.model_dump(exclude_none=True, exclude={"new_password"})
    if body.new_password:
        details["login_reset"] = True
    audit(db, action="user.updated", org_id=scope.org_id, user_id=scope.user.id, entity_type="user", entity_id=uid,
          ip=scope.ip, details=details)
    db.commit()
    db.refresh(u)
    return user_out(db, u)


@router.get("/audit-logs")
def audit_logs(action: str | None = None, page: int = Query(1, ge=1), page_size: int = Query(100, le=500),
               scope: Scope = Depends(require("audit.view")), db: Session = Depends(get_db)):
    q = select(AuditLog).where(AuditLog.organisation_id == scope.org_id)
    if action:
        q = q.where(AuditLog.action.ilike(f"{action}%"))
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    users = {u.id: u.email for u in db.scalars(select(User).where(User.organisation_id == scope.org_id))}
    rows = db.scalars(q.order_by(AuditLog.id.desc()).offset((page - 1) * page_size).limit(page_size))
    return {"total": total, "items": [{"id": a.id, "action": a.action, "user": users.get(a.user_id), "entity_type": a.entity_type,
                                       "entity_id": a.entity_id, "ip": a.ip, "details": a.details,
                                       "created_at": iso(a.created_at)} for a in rows]}


@router.get("/notifications")
def notifications(unread_only: bool = False, scope: Scope = Depends(get_scope), db: Session = Depends(get_db)):
    q = select(Notification).where(Notification.user_id == scope.user.id)
    if unread_only:
        q = q.where(Notification.read_at.is_(None))
    unread = db.scalar(select(func.count(Notification.id)).where(Notification.user_id == scope.user.id,
                                                                 Notification.read_at.is_(None)))
    return {"unread": unread, "items": [{"id": n.id, "kind": n.kind, "severity": n.severity, "title": n.title,
                                         "body": n.body, "link": n.link, "escalation_level": n.escalation_level,
                                         "read_at": iso(n.read_at), "acknowledged_at": iso(n.acknowledged_at),
                                         "created_at": iso(n.created_at)}
                                        for n in db.scalars(q.order_by(Notification.id.desc()).limit(100))]}


@router.post("/notifications/{nid}/{action}")
def notification_action(nid: int, action: str, scope: Scope = Depends(get_scope), db: Session = Depends(get_db)):
    n = db.get(Notification, nid)
    if n is None or n.user_id != scope.user.id:
        raise HTTPException(404, "not found")
    if action == "read":
        n.read_at = n.read_at or utcnow()
    elif action == "acknowledge":
        n.read_at = n.read_at or utcnow()
        n.acknowledged_at = utcnow()
    else:
        raise HTTPException(404, "unknown action")
    db.commit()
    return {"ok": True}


@router.post("/notifications/read-all")
def read_all(scope: Scope = Depends(get_scope), db: Session = Depends(get_db)):
    for n in db.scalars(select(Notification).where(Notification.user_id == scope.user.id, Notification.read_at.is_(None))):
        n.read_at = utcnow()
    db.commit()
    return {"ok": True}


@router.get("/retention-policies")
def retention(scope: Scope = Depends(require("settings.manage")), db: Session = Depends(get_db)):
    return [{"id": p.id, "location_id": p.location_id, "data_type": p.data_type, "retain_days": p.retain_days,
             "enabled": p.enabled, "last_run_at": iso(p.last_run_at)}
            for p in db.scalars(select(RetentionPolicy).where(RetentionPolicy.organisation_id == scope.org_id))]


class RetentionIn(BaseModel):
    retain_days: int = Field(ge=1, le=3650)
    enabled: bool = True


@router.put("/retention-policies/{pid}")
def set_retention(pid: int, body: RetentionIn, scope: Scope = Depends(require("settings.manage")), db: Session = Depends(get_db)):
    p = db.get(RetentionPolicy, pid)
    scope.check_object(p)
    old = p.retain_days
    p.retain_days, p.enabled = body.retain_days, body.enabled
    audit(db, action="retention.updated", org_id=scope.org_id, user_id=scope.user.id, entity_type="retention_policy",
          entity_id=pid, ip=scope.ip, details={"data_type": p.data_type, "from": old, "to": body.retain_days})
    db.commit()
    return {"ok": True}


@router.post("/retention-policies/enforce")
def enforce_now(scope: Scope = Depends(require("settings.manage")), db: Session = Depends(get_db)):
    from app.services.retention import enforce_org
    return enforce_org(db, scope.org_id)


@router.post("/demo/reset")
def demo_reset(scope: Scope = Depends(require("demo.manage")), db: Session = Depends(get_db)):
    if not get_settings().demo_mode:
        raise HTTPException(403, "demonstration mode is disabled (SV_DEMO_MODE=false)")
    from app.models import Organisation
    org = db.get(Organisation, scope.org_id)
    if not org.is_demo:
        raise HTTPException(403, "only a demonstration organisation can be reset")
    from app.seed.demo import reset_demo
    actor = scope.user.email
    db.close()
    result = reset_demo()
    # The old demo organisation (and its audit log) is purged, so record the reset in the new one.
    from app.core.db import SessionLocal
    with SessionLocal() as s2:
        audit(s2, action="demo.reset", org_id=result["organisation_id"],
              details={"requested_by": actor, "purged_organisations": result.get("purged_organisations")})
        s2.commit()
    return result
