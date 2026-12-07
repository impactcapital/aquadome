"""FastAPI application entry point for AquaDome.

One process serves both the legacy pipeline API (``/health``, ``/flights``, ``/entities``,
``/reports``) and the operations dashboard (JSON API under ``/api`` and the web UI at ``/``).
Every endpoint except ``/health`` requires authentication.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI

from ..config import settings
from ..dashboard.app import dashboard_shutdown, dashboard_startup, mount_dashboard
from ..dashboard.core.security import current_user
from .routers import entities, flights, health, reports


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    await dashboard_startup()
    try:
        yield
    finally:
        await dashboard_shutdown()


app = FastAPI(
    title="AquaDome",
    description="Aerial drone analytics for waterway regulatory compliance",
    version="0.2.0",
    lifespan=lifespan,
)

app.include_router(health.router, prefix="/health", tags=["health"])
_authenticated = [Depends(current_user)]
app.include_router(flights.router, prefix="/flights", tags=["flights"], dependencies=_authenticated)
app.include_router(
    entities.router, prefix="/entities", tags=["entities"], dependencies=_authenticated
)
app.include_router(reports.router, prefix="/reports", tags=["reports"], dependencies=_authenticated)

# Dashboard API, CORS (same-origin by default), security headers and the web UI at "/".
mount_dashboard(app)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=settings.api_host, port=settings.api_port)
