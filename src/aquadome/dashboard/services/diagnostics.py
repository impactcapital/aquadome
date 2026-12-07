"""System diagnostics for the admin console (no secrets, ever)."""

from __future__ import annotations

import importlib.metadata
import importlib.util
import platform
import sys
from typing import Any

import cv2

from ..settings import get_settings
from .storage import disk_free_bytes


def _pkg(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def collect(deep: bool = False) -> dict[str, Any]:
    s = get_settings()
    build = cv2.getBuildInformation()
    ffmpeg = any(
        line.strip().startswith("FFMPEG:") and "YES" in line for line in build.splitlines()
    )
    out: dict[str, Any] = {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "environment": s.environment,
        "opencv": cv2.__version__,
        "opencv_ffmpeg": ffmpeg,
        "rfdetr": _pkg("rfdetr"),
        "torch": _pkg("torch"),
        "anthropic": _pkg("anthropic"),
        "gpu": None,
        "database": s.database_url.split(":", 1)[0],
        "disk_free_gb": round(disk_free_bytes() / 1e9, 1),
        "retention_days": s.retention_days,
        "cjis_scope_guard": s.cjis_scope_guard,
        "demo_detector_enabled": bool(s.allow_demo_detector),
        "job_workers": s.job_workers,
        "report_llm": {
            "enabled": s.report_llm_enabled,
            "model": s.report_llm_model,
            "api_key_present": bool(_anthropic_key()),
        },
    }
    if deep and importlib.util.find_spec("torch"):
        import torch

        out["gpu"] = torch.cuda.get_device_name(0) if torch.cuda.is_available() else "none (CPU)"
    return out


def _anthropic_key() -> bool:
    import os

    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))
