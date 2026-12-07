"""Command line: run the dashboard and manage accounts when the web UI is not an option."""

from __future__ import annotations

from contextlib import AbstractContextManager

import click
from sqlalchemy.orm import Session

from .settings import get_settings


@click.group()
def main() -> None:
    """AquaDome dashboard administration."""


@main.command()
@click.option(
    "--host",
    default="127.0.0.1",
    show_default=True,
    help="Use 0.0.0.0 to listen on all interfaces.",
)
@click.option("--port", default=8000, show_default=True, type=int)
@click.option("--reload", is_flag=True, help="Auto-reload on code changes (development only).")
def serve(host: str, port: int, reload: bool) -> None:
    """Start the dashboard (API + web UI)."""
    import uvicorn

    get_settings()  # fail fast on bad configuration (e.g. weak secret in production)
    uvicorn.run(
        "aquadome.dashboard.app:create_app", factory=True, host=host, port=port, reload=reload
    )


def _db() -> AbstractContextManager[Session]:
    from .core import db

    get_settings().ensure_dirs()
    db.init_engine()
    return db.session_scope()


@main.command("create-user")
@click.argument("username")
@click.option("--role", type=click.Choice(["admin", "analyst", "partner", "client"]), required=True)
@click.option(
    "--tenant",
    default="aquadome",
    show_default=True,
    help="Clients and partners need their own tenant.",
)
@click.option("--name", "display_name", default="")
@click.option("--password", default=None, help="Omit to be prompted (recommended).")
def create_user(
    username: str, role: str, tenant: str, display_name: str, password: str | None
) -> None:
    """Create an account. The user must change the password at first sign-in."""
    from .core.guards import validate_tenant_slug
    from .core.orm import User
    from .core.security import hash_password, validate_password_policy

    username = username.lower()
    if password is None:
        password = click.prompt("Password", hide_input=True, confirmation_prompt=True)
    try:
        validate_password_policy(password, username)
        tenant = validate_tenant_slug(tenant)
    except Exception as exc:  # noqa: BLE001 - HTTPException carries the message
        raise click.ClickException(getattr(exc, "detail", str(exc))) from exc
    with _db() as db:
        if db.query(User).filter(User.username == username).first():
            raise click.ClickException(f"User '{username}' already exists")
        db.add(
            User(
                username=username,
                display_name=display_name or username,
                role=role,
                tenant_id=tenant,
                password_hash=hash_password(password),
                must_change_password=True,
            )
        )
    click.echo(
        f"Created {role} '{username}' (tenant {tenant}). A password change is required at first sign-in."
    )


@main.command("reset-password")
@click.argument("username")
def reset_password(username: str) -> None:
    """Reset a password and re-enable the account (recover a locked-out administrator)."""
    from .core.orm import User
    from .core.security import hash_password, validate_password_policy

    username = username.lower()
    password = click.prompt("New password", hide_input=True, confirmation_prompt=True)
    try:
        validate_password_policy(password, username)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(getattr(exc, "detail", str(exc))) from exc
    with _db() as db:
        user = db.query(User).filter(User.username == username).first()
        if user is None:
            raise click.ClickException(f"No such user '{username}'")
        user.password_hash = hash_password(password)
        user.must_change_password = True
        user.is_active = True
        user.token_version += 1
    click.echo(f"Password reset for '{username}'. Sessions were revoked.")


@main.command()
def purge() -> None:
    """Delete imagery past its retention period (legal holds are exempt)."""
    from .services import storage

    with _db() as db:
        n = storage.purge_expired(db)
    click.echo(f"{n} media asset(s) purged")


@main.command()
def check() -> None:
    """Print environment diagnostics (OpenCV/FFmpeg, RF-DETR, GPU, report LLM)."""
    from .services import diagnostics

    for key, value in diagnostics.collect(deep=True).items():
        click.echo(f"{key:>22}: {value}")


if __name__ == "__main__":
    main()
