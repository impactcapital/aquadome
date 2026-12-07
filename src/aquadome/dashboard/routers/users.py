"""User administration (admin only). Users are disabled, never deleted, to keep audit integrity."""

from __future__ import annotations

import secrets
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import func, or_, select

from ..core.audit import audit
from ..core.guards import validate_tenant_slug
from ..core.orm import User
from ..core.security import (
    ROLE_LABELS,
    DbSession,
    Perm,
    Role,
    hash_password,
    require,
    validate_password_policy,
)
from ..schemas import UserCreate, UserUpdate
from ..serializers import user_dict
from ..settings import get_settings

router = APIRouter(prefix="/users", tags=["users"])
AdminOnly = Depends(require(Perm.USERS))


def _temp_password() -> str:
    # >= policy length, easy to read aloud: three groups of letters/digits
    alphabet = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKMNPQRSTUVWXYZ23456789"
    n = max(get_settings().min_password_length, 14)
    return "".join(secrets.choice(alphabet) for _ in range(n))


@router.get("")
def list_users(
    db: DbSession,
    admin: User = AdminOnly,
    q: str | None = None,
    role: str | None = None,
    status: str | None = Query(default=None),
    limit: int = Query(default=50, le=200),
    offset: int = 0,
) -> dict[str, Any]:
    stmt = select(User)
    if q:
        like = f"%{q.lower()}%"
        stmt = stmt.where(
            or_(
                func.lower(User.username).like(like),
                func.lower(User.display_name).like(like),
                func.lower(func.coalesce(User.email, "")).like(like),
            )
        )
    if role:
        stmt = stmt.where(User.role == role)
    if status in ("active", "disabled"):
        stmt = stmt.where(User.is_active.is_(status == "active"))
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(stmt.order_by(User.created_at).limit(limit).offset(offset)).all()
    allu = db.scalars(select(User)).all()
    return {
        "items": [user_dict(u) for u in rows],
        "total": total,
        "counts": {
            "users": len(allu),
            "active": sum(u.is_active for u in allu),
            "disabled": sum(not u.is_active for u in allu),
        },
        "roles": [{"value": r.value, "label": ROLE_LABELS[r]} for r in Role],
    }


@router.post("", status_code=201)
def create_user(
    body: UserCreate, request: Request, db: DbSession, admin: User = AdminOnly
) -> dict[str, Any]:
    if db.scalar(select(User).where(User.username == body.username)):
        raise HTTPException(409, "Username already exists")
    tenant = validate_tenant_slug(body.tenant_id)
    if body.role in ("client", "partner") and tenant == "aquadome":
        raise HTTPException(
            422, "Clients and partners need their own tenant_id (e.g. 'miami-marine-patrol')"
        )
    generated = body.password is None
    password = body.password or _temp_password()
    validate_password_policy(password, body.username)
    user = User(
        username=body.username,
        display_name=body.display_name or body.username,
        email=body.email,
        organization=body.organization,
        role=body.role,
        tenant_id=tenant,
        password_hash=hash_password(password),
        must_change_password=True,
    )
    db.add(user)
    audit(
        db,
        admin,
        "user.created",
        "user",
        body.username,
        {"role": body.role, "tenant": tenant},
        request,
    )
    db.commit()
    out: dict[str, Any] = {"user": user_dict(user)}
    if generated:
        out["temporary_password"] = password  # shown once; user must change it at first login
    return out


@router.patch("/{user_id}")
def update_user(
    user_id: str, body: UserUpdate, request: Request, db: DbSession, admin: User = AdminOnly
) -> dict[str, Any]:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(404, "User not found")
    changes: dict[str, Any] = {}
    if body.role is not None and body.role != user.role:
        if user.id == admin.id:
            raise HTTPException(422, "You cannot change your own role")
        changes["role"] = [user.role, body.role]
        user.role = body.role
        user.token_version += 1
    if body.is_active is not None and body.is_active != user.is_active:
        if user.id == admin.id and not body.is_active:
            raise HTTPException(422, "You cannot disable your own account")
        user.is_active = body.is_active
        user.token_version += 1
        changes["is_active"] = body.is_active
    if body.tenant_id is not None:
        tenant = validate_tenant_slug(body.tenant_id)
        if tenant != user.tenant_id:
            changes["tenant_id"] = [user.tenant_id, tenant]
            user.tenant_id = tenant
            user.token_version += 1
    for f in ("display_name", "email", "organization"):
        v = getattr(body, f)
        if v is not None:
            setattr(user, f, v.strip() or (None if f == "email" else ""))
    _ensure_admin_remains(db)
    audit(db, admin, "user.updated", "user", user.username, changes, request)
    db.commit()
    return {"user": user_dict(user)}


def _ensure_admin_remains(db) -> None:  # type: ignore[no-untyped-def]
    db.flush()
    n = db.scalar(
        select(func.count()).select_from(User).where(User.role == "admin", User.is_active.is_(True))
    )
    if not n:
        db.rollback()
        raise HTTPException(422, "At least one active administrator is required")


@router.post("/{user_id}/reset-password")
def reset_password(
    user_id: str, request: Request, db: DbSession, admin: User = AdminOnly
) -> dict[str, Any]:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(404, "User not found")
    password = _temp_password()
    user.password_hash = hash_password(password)
    user.must_change_password = True
    user.token_version += 1
    audit(db, admin, "user.password_reset", "user", user.username, {}, request)
    db.commit()
    return {"temporary_password": password}
