"""Login, logout, session info, password change, own-profile update."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy import select

from ..core.audit import audit
from ..core.guards import assert_no_cji
from ..core.orm import User, utcnow
from ..core.security import (
    CSRF_COOKIE,
    ROLE_LABELS,
    ROLE_PERMISSIONS,
    SESSION_COOKIE,
    CurrentUserAllowReset,
    DbSession,
    Perm,
    Role,
    client_ip,
    create_token,
    hash_password,
    login_throttle,
    validate_password_policy,
    verify_dummy,
    verify_password,
)
from ..schemas import LoginRequest, PasswordChange, ProfileUpdate
from ..serializers import user_dict
from ..settings import get_settings

router = APIRouter(prefix="/auth", tags=["auth"])


def _set_cookies(response: Response, token: str, csrf: str) -> None:
    s = get_settings()
    max_age = s.access_token_ttl_minutes * 60
    secure = bool(s.cookie_secure)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=max_age,
        samesite="lax",
        secure=secure,
        path="/",
        httponly=True,
    )
    # readable by the page so it can echo the value in X-CSRF-Token (double-submit)
    response.set_cookie(
        CSRF_COOKIE, csrf, max_age=max_age, samesite="lax", secure=secure, path="/", httponly=False
    )


@router.post("/login")
def login(
    body: LoginRequest, request: Request, response: Response, db: DbSession
) -> dict[str, Any]:
    username = body.username.strip().lower()
    ip = client_ip(request)
    wait = login_throttle.check(ip, username)
    if wait:
        raise HTTPException(
            429,
            f"Too many failed attempts. Try again in {wait} seconds.",
            headers={"Retry-After": str(wait)},
        )
    user = db.scalar(select(User).where(User.username == username))
    ok = False
    if user is not None:
        ok = verify_password(body.password, user.password_hash) and user.is_active
    else:
        verify_dummy(body.password)  # equalize timing
    if not ok:
        login_throttle.fail(ip, username)
        audit(
            db, user, "auth.login_failed", "user", username, {"reason": "bad_credentials"}, request
        )
        db.commit()
        raise HTTPException(401, "Invalid username or password")
    assert user is not None
    login_throttle.success(ip, username)
    user.last_login_at = utcnow()
    audit(db, user, "auth.login", "user", user.id, {}, request)
    db.commit()
    token, csrf, _ = create_token(user)
    _set_cookies(response, token, csrf)
    # Token is also returned for API/CLI clients; browsers rely on the HttpOnly cookie.
    return {"user": user_dict(user, detail=True), "csrf_token": csrf, "access_token": token}


@router.post("/logout")
def logout(
    request: Request, response: Response, db: DbSession, user: CurrentUserAllowReset
) -> dict[str, Any]:
    audit(db, user, "auth.logout", "user", user.id, {}, request)
    db.commit()
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
def me(user: CurrentUserAllowReset) -> dict[str, Any]:
    return {"user": user_dict(user, detail=True)}


@router.post("/password")
def change_password(
    body: PasswordChange,
    request: Request,
    response: Response,
    db: DbSession,
    user: CurrentUserAllowReset,
) -> dict[str, Any]:
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(403, "Current password is incorrect")
    validate_password_policy(body.new_password, user.username)
    if verify_password(body.new_password, user.password_hash):
        raise HTTPException(422, "New password must differ from the current one")
    user.password_hash = hash_password(body.new_password)
    user.must_change_password = False
    user.token_version += 1  # invalidates every other session
    audit(db, user, "auth.password_changed", "user", user.id, {}, request)
    db.commit()
    token, csrf, _ = create_token(user)
    _set_cookies(response, token, csrf)
    return {"ok": True, "csrf_token": csrf}


@router.patch("/profile")
def update_profile(
    body: ProfileUpdate, request: Request, db: DbSession, user: CurrentUserAllowReset
) -> dict[str, Any]:
    assert_no_cji(display_name=body.display_name, email=body.email)
    if body.display_name is not None:
        user.display_name = body.display_name.strip()
    if body.email is not None:
        user.email = body.email.strip() or None
    audit(db, user, "user.profile_updated", "user", user.id, {}, request)
    db.commit()
    return {"user": user_dict(user, detail=True)}


@router.get("/roles")
def roles(user: CurrentUserAllowReset) -> dict[str, Any]:
    """Role -> permission matrix (shown in the admin console and used for onboarding clients)."""
    return {
        "permissions": [p.value for p in Perm],
        "roles": [
            {
                "value": r.value,
                "label": ROLE_LABELS[r],
                "permissions": sorted(p.value for p in ROLE_PERMISSIONS[r]),
            }
            for r in Role
        ],
    }
