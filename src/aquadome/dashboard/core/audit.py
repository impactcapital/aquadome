"""Append-only audit trail for security-relevant actions."""

from __future__ import annotations

from typing import Any

from fastapi import Request
from sqlalchemy.orm import Session

from .orm import AuditEvent, User
from .security import client_ip


def audit(
    db: Session,
    actor: User | None,
    action: str,
    target_type: str = "",
    target_id: str = "",
    detail: dict[str, Any] | None = None,
    request: Request | None = None,
) -> AuditEvent:
    """Stage an audit event on ``db``. The caller commits together with the action itself."""
    event = AuditEvent(
        actor_id=actor.id if actor else None,
        actor_name=actor.username if actor else "system",
        action=action,
        target_type=target_type,
        target_id=target_id,
        detail=detail or {},
        ip=client_ip(request) if request else None,
    )
    db.add(event)
    return event
