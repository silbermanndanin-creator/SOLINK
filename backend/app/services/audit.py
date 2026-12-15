from sqlalchemy.orm import Session

from app.core.logging import redact
from app.models import AuditLog


def _clean(value):
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {k: ("***" if any(s in k.lower() for s in ("password", "secret", "token")) else _clean(v))
                for k, v in value.items()}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    return value


def audit(db: Session, *, action: str, org_id: int | None, user_id: int | None = None, entity_type: str | None = None,
          entity_id: object = None, ip: str | None = None, details: dict | None = None) -> AuditLog:
    entry = AuditLog(organisation_id=org_id, user_id=user_id, action=action, entity_type=entity_type,
                     entity_id=None if entity_id is None else str(entity_id), ip=ip, details=_clean(details or {}))
    db.add(entry)
    return entry
