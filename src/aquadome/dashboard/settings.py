"""Dashboard runtime configuration (environment variables, prefix AQUADOME_).

Kept separate from the legacy global ``aquadome.config.Settings`` so the dashboard
can be configured and tested without touching the Postgres/PostGIS pipeline settings.
"""

from __future__ import annotations

import secrets
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEFAULT_SECRET = "change-me-in-production"


class DashboardSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AQUADOME_", env_file=".env", extra="ignore")

    environment: Literal["dev", "production"] = "dev"

    # Storage -----------------------------------------------------------------
    data_dir: Path = Path("data/dashboard")
    dashboard_database_url: str | None = None  # default: sqlite file inside data_dir

    # Auth --------------------------------------------------------------------
    api_secret_key: str = _DEFAULT_SECRET
    access_token_ttl_minutes: int = Field(default=480, ge=5, le=7 * 24 * 60)
    cookie_secure: bool | None = None  # default: True in production
    min_password_length: int = Field(default=12, ge=8)
    bootstrap_admin_username: str = "admin"
    bootstrap_admin_password: str | None = None
    login_max_failures: int = 5
    login_lockout_seconds: int = 300

    # Uploads / retention -----------------------------------------------------
    max_image_mb: int = 50
    max_video_mb: int = 4096
    retention_days: int = Field(default=90, ge=0)  # 0 disables automatic purge
    cjis_scope_guard: bool = True

    # Inference ---------------------------------------------------------------
    job_workers: int = Field(default=2, ge=1, le=16)
    detector_device: str = "cpu"
    allow_demo_detector: bool | None = None  # default: True in dev, False in production
    video_default_stride: int = Field(default=3, ge=1)

    # Live feeds --------------------------------------------------------------
    feed_allow_local_devices: bool = False
    feed_max_active: int = 4
    feed_target_fps: float = 5.0

    # Reports (Claude) --------------------------------------------------------
    report_llm_enabled: bool = True
    report_llm_model: str = "claude-opus-5-5"

    # CORS: same-origin by default. Never combine "*" with cookie auth.
    cors_origins: list[str] = Field(default_factory=list)

    # Resource hub (JSON list of links; see services/resources.py)
    resource_links_json: str | None = None

    # Integrations (status only; secrets are never returned by the API) --------
    agol_client_id: str | None = None
    agol_client_secret: str | None = None
    cesium_api_key: str | None = None
    dclimate_api_key: str | None = None
    sustainacities_api_key: str | None = None
    miamiverse_webhook_url: str | None = None
    pinata_jwt: str | None = None

    @model_validator(mode="after")
    def _finalize(self) -> DashboardSettings:
        prod = self.environment == "production"
        if self.allow_demo_detector is None:
            self.allow_demo_detector = not prod
        if self.cookie_secure is None:
            self.cookie_secure = prod
        if self.api_secret_key == _DEFAULT_SECRET:
            if prod:
                raise ValueError("AQUADOME_API_SECRET_KEY must be set in production")
            # Dev: ephemeral per-process key (sessions end on restart).
            self.api_secret_key = secrets.token_urlsafe(48)
        elif prod and len(self.api_secret_key) < 32:
            raise ValueError("AQUADOME_API_SECRET_KEY must be at least 32 characters")
        return self

    # Derived paths -----------------------------------------------------------
    @property
    def database_url(self) -> str:
        if self.dashboard_database_url:
            return self.dashboard_database_url
        return f"sqlite:///{(self.data_dir / 'dashboard.db').resolve()}"

    @property
    def media_dir(self) -> Path:
        return self.data_dir / "media"

    @property
    def training_dir(self) -> Path:
        return self.data_dir / "training"

    @property
    def weights_dir(self) -> Path:
        return self.data_dir / "weights"

    @property
    def exports_dir(self) -> Path:
        return self.data_dir / "exports"

    def ensure_dirs(self) -> None:
        for p in (
            self.data_dir,
            self.media_dir,
            self.training_dir,
            self.weights_dir,
            self.exports_dir,
        ):
            p.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> DashboardSettings:
    return DashboardSettings()


def reset_settings_cache() -> None:
    get_settings.cache_clear()
