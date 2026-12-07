"""Dashboard application assembly: API routers, static UI, security headers, lifecycle."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from pathlib import Path

from fastapi import APIRouter, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .bootstrap import ensure_bootstrap_admin
from .core import db as dbmod
from .routers import admin, auth, feeds, models, records, reports, training, users
from .services import feeds as feedsvc
from .services import inference, registry, storage
from .services import training as trainsvc
from .settings import get_settings

log = logging.getLogger("aquadome.dashboard")
WEB_DIR = Path(__file__).parent / "web"

CSP = (
    "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; "
    "style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self' ws: wss:; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'"
)


def build_api_router() -> APIRouter:
    api = APIRouter(prefix="/api")
    for module in (auth, users, records, models, feeds, training, reports, admin):
        api.include_router(module.router)
    return api


async def _retention_loop() -> None:
    while True:
        await asyncio.sleep(6 * 3600)
        try:
            with dbmod.session_scope() as db:
                n = await asyncio.to_thread(storage.purge_expired, db)
            if n:
                log.info("retention purge removed %d media assets", n)
        except Exception:  # noqa: BLE001
            log.exception("retention purge failed")


async def dashboard_startup() -> None:
    get_settings().ensure_dirs()
    dbmod.init_engine()
    with dbmod.session_scope() as db:
        registry.seed_models(db)
        ensure_bootstrap_admin(db)
        inference.recover_interrupted_jobs(db)
        trainsvc.recover_interrupted_runs(db)
        if get_settings().retention_days:
            storage.purge_expired(db)


async def dashboard_shutdown() -> None:
    feedsvc.manager.shutdown()
    trainsvc.manager.shutdown()
    inference.runner.shutdown()


def install_middleware(app: FastAPI) -> None:
    s = get_settings()
    max_body = (s.max_video_mb + 64) * 1024 * 1024
    app.add_middleware(
        CORSMiddleware,
        allow_origins=s.cors_origins,
        allow_credentials=bool(s.cors_origins),
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "X-CSRF-Token", "Authorization"],
    )

    @app.middleware("http")
    async def _guards(request: Request, call_next):  # type: ignore[no-untyped-def]
        length = request.headers.get("content-length")
        if (
            length
            and length.isdigit()
            and int(length) > max_body
            and request.url.path.startswith("/api")
        ):
            return JSONResponse({"detail": "Request body too large"}, status_code=413)
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("X-Frame-Options", "DENY")
        if not request.url.path.startswith("/api"):
            response.headers.setdefault("Content-Security-Policy", CSP)
        else:
            response.headers.setdefault("Cache-Control", "no-store")
        return response


def mount_dashboard(app: FastAPI) -> None:
    """Attach the dashboard API (+ UI at /) to an existing FastAPI app."""
    app.include_router(build_api_router())
    install_middleware(app)
    if WEB_DIR.is_dir():
        app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="dashboard-ui")


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    await dashboard_startup()
    task = asyncio.create_task(_retention_loop())
    try:
        yield
    finally:
        task.cancel()
        await dashboard_shutdown()


def create_app() -> FastAPI:
    """Standalone dashboard app (dev / small deployments)."""
    app = FastAPI(
        title="AquaDome Dashboard",
        version=__version__,
        lifespan=lifespan,
        docs_url="/api/docs" if get_settings().environment == "dev" else None,
        openapi_url="/api/openapi.json" if get_settings().environment == "dev" else None,
        redoc_url=None,
    )
    mount_dashboard(app)
    return app
