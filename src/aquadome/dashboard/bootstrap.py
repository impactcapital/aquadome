"""Startup tasks: first admin, catalog seeding, crash recovery."""

from __future__ import annotations

import logging
import secrets
import sys

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .core.audit import audit
from .core.orm import User
from .core.security import hash_password, validate_password_policy
from .settings import get_settings

log = logging.getLogger("aquadome.dashboard")


def ensure_bootstrap_admin(db: Session) -> None:
    """Create the first administrator when the user table is empty.

    No default credentials exist: either AQUADOME_BOOTSTRAP_ADMIN_PASSWORD is set, or a
    random password is generated, printed once to stderr, and must be changed at first login.
    """
    if db.scalar(select(func.count()).select_from(User)):
        return
    s = get_settings()
    generated = s.bootstrap_admin_password is None
    password = s.bootstrap_admin_password or secrets.token_urlsafe(14)
    if not generated:
        validate_password_policy(password, s.bootstrap_admin_username)
    user = User(
        username=s.bootstrap_admin_username.lower(),
        display_name="Administrator",
        role="admin",
        tenant_id="aquadome",
        organization="SustainaCities LLC",
        password_hash=hash_password(password),
        must_change_password=generated,
    )
    db.add(user)
    audit(
        db, None, "user.bootstrap_admin", "user", user.username, {"generated_password": generated}
    )
    db.commit()
    if generated:
        banner = "=" * 64
        print(
            f"\n{banner}\n AquaDome dashboard: first-run administrator created\n"
            f"   username: {user.username}\n   password: {password}\n"
            f" (shown once; you will be asked to change it at first login)\n{banner}\n",
            file=sys.stderr,
            flush=True,
        )
    else:
        log.info("Bootstrap administrator '%s' created from environment", user.username)
