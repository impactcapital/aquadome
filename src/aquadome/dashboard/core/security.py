"""Authentication, authorization (RBAC + tenant scoping) and CSRF protection.

* Passwords: scrypt (stdlib), per-user random salt, constant-time verification.
* Sessions: HS256 JWT in an HttpOnly cookie (browser) or ``Authorization: Bearer`` (API).
* CSRF: cookie-authenticated unsafe requests must echo the token bound inside the JWT
  in ``X-CSRF-Token`` (double submit, signed). Bearer requests are exempt.
* Roles: admin, analyst (internal staff, all tenants); client (agency viewer, one tenant,
  read-only); partner (data contributor, one tenant, own records only).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Request, WebSocket, status
from jose import JWTError, jwt
from sqlalchemy import Select
from sqlalchemy.orm import Session

from ..settings import get_settings
from .db import get_db
from .orm import User

SESSION_COOKIE = "aq_session"
CSRF_COOKIE = "aq_csrf"
CSRF_HEADER = "X-CSRF-Token"
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_ALGORITHM = "HS256"

# scrypt parameters (OWASP-recommended minimum: N=2^17 r=8 p=1; 2^15 keeps login < 150 ms)
_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2**15, 8, 1


# ---------------------------------------------------------------------------- roles
class Role(StrEnum):
    ADMIN = "admin"
    ANALYST = "analyst"
    PARTNER = "partner"
    CLIENT = "client"


class Perm(StrEnum):
    RECORDS_READ = "records:read"
    UPLOAD = "media:upload"
    DETECT = "detect:run"
    REVIEW = "records:review"
    MODELS_VIEW = "models:view"
    MODELS_MANAGE = "models:manage"
    TRAIN = "train:run"
    FEEDS_VIEW = "feeds:view"
    FEEDS_MANAGE = "feeds:manage"
    REPORTS = "reports:read"
    REPORTS_AI = "reports:ai"
    RESOURCES = "resources:view"
    USERS = "users:manage"
    AUDIT = "audit:read"
    SYSTEM = "system:admin"


ROLE_PERMISSIONS: dict[Role, frozenset[Perm]] = {
    Role.ADMIN: frozenset(Perm),
    Role.ANALYST: frozenset(
        {
            Perm.RECORDS_READ,
            Perm.UPLOAD,
            Perm.DETECT,
            Perm.REVIEW,
            Perm.MODELS_VIEW,
            Perm.TRAIN,
            Perm.FEEDS_VIEW,
            Perm.FEEDS_MANAGE,
            Perm.REPORTS,
            Perm.REPORTS_AI,
            Perm.RESOURCES,
        }
    ),
    Role.PARTNER: frozenset(
        {
            Perm.RECORDS_READ,
            Perm.UPLOAD,
            Perm.DETECT,
            Perm.MODELS_VIEW,
            Perm.REPORTS,
            Perm.RESOURCES,
        }
    ),
    Role.CLIENT: frozenset(
        {Perm.RECORDS_READ, Perm.MODELS_VIEW, Perm.FEEDS_VIEW, Perm.REPORTS, Perm.RESOURCES}
    ),
}

ROLE_LABELS = {
    Role.ADMIN: "Administrator",
    Role.ANALYST: "Analyst (internal)",
    Role.PARTNER: "Partner (data contributor)",
    Role.CLIENT: "Client (agency viewer)",
}


def permissions_for(role: str) -> frozenset[Perm]:
    try:
        return ROLE_PERMISSIONS[Role(role)]
    except ValueError:
        return frozenset()


def has_perm(user: User, perm: Perm) -> bool:
    return perm in permissions_for(user.role)


# ---------------------------------------------------------------------------- tenant scope
@dataclass(frozen=True)
class Scope:
    all_tenants: bool
    tenant_id: str
    owner_id: str | None  # set for partners: own records only


def scope_for(user: User) -> Scope:
    if user.role in (Role.ADMIN, Role.ANALYST):
        return Scope(True, user.tenant_id, None)
    if user.role == Role.PARTNER:
        return Scope(False, user.tenant_id, user.id)
    return Scope(False, user.tenant_id, None)


def scoped(stmt: Select[Any], model: Any, user: User) -> Select[Any]:
    """Restrict a SELECT on a model with ``tenant_id`` (and optionally ``owner_id``)."""
    s = scope_for(user)
    if s.all_tenants:
        return stmt
    stmt = stmt.where(model.tenant_id == s.tenant_id)
    if s.owner_id is not None and hasattr(model, "owner_id"):
        stmt = stmt.where(model.owner_id == s.owner_id)
    return stmt


def can_access(user: User, tenant_id: str, owner_id: str | None = None) -> bool:
    s = scope_for(user)
    if s.all_tenants:
        return True
    if tenant_id != s.tenant_id:
        return False
    return not (s.owner_id is not None and owner_id is not None and owner_id != s.owner_id)


def enforce_tenant(user: User, tenant_id: str) -> None:
    """Refuse access to a tenant outside the caller's scope (used by tenant_id query/form params)."""
    if not can_access(user, tenant_id):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You do not have access to this tenant")


# ---------------------------------------------------------------------------- passwords
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode(),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        maxmem=128 * 1024 * 1024,
        dklen=32,
    )

    def b64(b: bytes) -> str:
        return base64.b64encode(b).decode()

    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${b64(salt)}${b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_b64, hash_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
        digest = hashlib.scrypt(
            password.encode(),
            salt=salt,
            n=int(n),
            r=int(r),
            p=int(p),
            maxmem=128 * 1024 * 1024,
            dklen=len(expected),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest, expected)


# a valid hash of a random password, used to equalize timing for unknown usernames
_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def verify_dummy(password: str) -> None:
    verify_password(password, _DUMMY_HASH)


def validate_password_policy(password: str, username: str) -> None:
    min_len = get_settings().min_password_length
    if len(password) < min_len:
        raise HTTPException(422, f"Password must be at least {min_len} characters")
    if password.lower() == username.lower():
        raise HTTPException(422, "Password must not equal the username")
    if len(set(password)) < 5:
        raise HTTPException(422, "Password is too repetitive")


# ---------------------------------------------------------------------------- tokens
def create_token(user: User) -> tuple[str, str, datetime]:
    """Return (jwt, csrf_token, expiry)."""
    settings = get_settings()
    now = datetime.now(UTC)
    exp = now + timedelta(minutes=settings.access_token_ttl_minutes)
    csrf = secrets.token_urlsafe(24)
    claims = {
        "sub": user.id,
        "role": user.role,
        "tid": user.tenant_id,
        "tv": user.token_version,
        "csrf": csrf,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    return jwt.encode(claims, settings.api_secret_key, algorithm=_ALGORITHM), csrf, exp


def decode_token(token: str) -> dict[str, Any] | None:
    try:
        claims: dict[str, Any] = jwt.decode(
            token, get_settings().api_secret_key, algorithms=[_ALGORITHM]
        )
        return claims
    except JWTError:
        return None


def _load_user(db: Session, claims: dict[str, Any] | None) -> User | None:
    if not claims:
        return None
    user = db.get(User, claims.get("sub"))
    if user is None or not user.is_active or user.token_version != claims.get("tv"):
        return None
    return user


# ---------------------------------------------------------------------------- dependencies
@dataclass
class AuthContext:
    user: User
    via_cookie: bool


def _auth_context(request: Request, db: Session) -> AuthContext:
    token: str | None = None
    via_cookie = False
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        token = header[7:].strip()
    else:
        token = request.cookies.get(SESSION_COOKIE)
        via_cookie = token is not None
    claims = decode_token(token) if token else None
    user = _load_user(db, claims)
    if user is None or claims is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
    if via_cookie and request.method not in _SAFE_METHODS:
        sent = request.headers.get(CSRF_HEADER, "")
        if not sent or not hmac.compare_digest(sent, str(claims.get("csrf", ""))):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "CSRF token missing or invalid")
    return AuthContext(user=user, via_cookie=via_cookie)


def current_user_allow_reset(request: Request, db: Annotated[Session, Depends(get_db)]) -> User:
    """Authenticated user, even if a password change is pending (auth endpoints only)."""
    return _auth_context(request, db).user


def current_user(user: Annotated[User, Depends(current_user_allow_reset)]) -> User:
    if user.must_change_password:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "password_change_required")
    return user


CurrentUser = Annotated[User, Depends(current_user)]
CurrentUserAllowReset = Annotated[User, Depends(current_user_allow_reset)]
DbSession = Annotated[Session, Depends(get_db)]


def require(*perms: Perm):  # type: ignore[no-untyped-def]
    """Dependency factory: the user must hold *all* listed permissions."""

    def _dep(user: CurrentUser) -> User:
        granted = permissions_for(user.role)
        if not all(p in granted for p in perms):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role does not allow this action")
        return user

    return _dep


def user_from_websocket(websocket: WebSocket, db: Session) -> User | None:
    token = websocket.cookies.get(SESSION_COOKIE)
    return _load_user(db, decode_token(token) if token else None)


def client_ip(request: Request | WebSocket) -> str:
    return request.client.host if request.client else "unknown"


# ---------------------------------------------------------------------------- login throttle
class LoginThrottle:
    """In-memory failure counter keyed by (ip, username). Process-local by design."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: dict[tuple[str, str], tuple[int, float]] = {}

    def check(self, ip: str, username: str) -> int:
        """Return seconds remaining if locked, else 0."""
        s = get_settings()
        with self._lock:
            count, locked_until = self._state.get((ip, username), (0, 0.0))
            now = time.monotonic()
            if count >= s.login_max_failures and now < locked_until:
                return int(locked_until - now) + 1
            if count >= s.login_max_failures and now >= locked_until:
                self._state.pop((ip, username), None)
            return 0

    def fail(self, ip: str, username: str) -> None:
        s = get_settings()
        with self._lock:
            count, _ = self._state.get((ip, username), (0, 0.0))
            self._state[(ip, username)] = (count + 1, time.monotonic() + s.login_lockout_seconds)

    def success(self, ip: str, username: str) -> None:
        with self._lock:
            self._state.pop((ip, username), None)

    def reset(self) -> None:
        with self._lock:
            self._state.clear()


login_throttle = LoginThrottle()
