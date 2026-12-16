"""Reference data (permissions, roles) and first-organisation bootstrap."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.permissions import DEFAULT_ROLES, PERMISSIONS
from app.core.security import hash_password
from app.models import Location, Organisation, Permission, Role, User
from app.rules.engine import ensure_builtin_rules
from app.services.retention import ensure_default_policies


def ensure_reference_data(db: Session) -> None:
    perms = {p.code: p for p in db.scalars(select(Permission))}
    for code, desc in PERMISSIONS.items():
        if code not in perms:
            perms[code] = Permission(code=code, description=desc)
            db.add(perms[code])
    db.flush()
    for name, (desc, codes) in DEFAULT_ROLES.items():
        role = db.scalar(select(Role).where(Role.name == name))
        if role is None:
            role = Role(name=name, description=desc)
            db.add(role)
        role.permissions = [perms[c] for c in sorted(codes)]
    db.flush()
    # Upgrades: organisations created by an earlier version get built-in rules and retention types added since.
    for org_id in db.scalars(select(Organisation.id)):
        ensure_builtin_rules(db, org_id)
        ensure_default_policies(db, org_id)
    db.flush()


def create_organisation(db: Session, *, name: str, slug: str, admin_email: str, admin_password: str, admin_name: str,
                        timezone: str = "Australia/Sydney", is_demo: bool = False) -> tuple[Organisation, User]:
    ensure_reference_data(db)
    org = Organisation(name=name, slug=slug, timezone=timezone, currency="AUD", is_demo=is_demo)
    db.add(org)
    db.flush()
    owner = db.scalar(select(Role).where(Role.name == "owner"))
    user = User(organisation_id=org.id, email=admin_email.lower(), full_name=admin_name, role_id=owner.id,
                password_hash=hash_password(admin_password), all_locations=True)
    db.add(user)
    ensure_builtin_rules(db, org.id)
    ensure_default_policies(db, org.id)
    db.flush()
    return org, user


def add_location(db: Session, org: Organisation, code: str, name: str, *, trading_hours: dict | None = None,
                 address: str | None = None, is_demo: bool = False) -> Location:
    loc = Location(organisation_id=org.id, code=code, name=name, address=address, timezone=org.timezone,
                   trading_hours=trading_hours or {}, is_demo=is_demo)
    db.add(loc)
    db.flush()
    return loc
