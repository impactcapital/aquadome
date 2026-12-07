"""Model registry: license gate, seeded catalog, detector pool, inference defaults.

The registry enforces the project license policy at the point of use: a model whose
license matches a blocked pattern can be *listed* (so you can see why it is
unavailable) but never loaded, set as default, or used for a job or feed.
"""

from __future__ import annotations

import importlib.util
import threading
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...ontology.enums import ObjectClass
from ..core.orm import AppSetting, ModelVersion
from ..settings import get_settings
from .detectors import (
    DetectorBackend,
    DetectorUnavailableError,
    FrameContext,
    RawDetections,
    RFDETRBackend,
    SyntheticBackend,
)

# Mirrors scripts/check_licenses.py (+ Roboflow PML, used by RF-DETR XL / 2XL).
BLOCKED_LICENSE_PATTERNS = ("AGPL", "GPL", "SSPL", "CC-BY-NC", "RAIL", "PML")

ONTOLOGY_CLASSES: list[str] = [c.value for c in ObjectClass]
DEFAULT_INFERENCE: dict[str, Any] = {
    "default_model_id": None,
    "confidence": 0.40,
    "iou": 0.70,
    "imgsz": 640,
    "video_stride": 3,
}


class ModelBlockedError(Exception):
    """Model is blocked by license policy."""


class ModelUnavailableError(Exception):
    """Model cannot run here (disabled, missing weights, missing dependency)."""


def license_allowed(spdx: str) -> bool:
    upper = spdx.upper()
    if upper in ("", "N/A", "N/A (SYNTHETIC)"):
        return True
    return not any(p in upper for p in BLOCKED_LICENSE_PATTERNS)


# ----------------------------------------------------------------------- catalog
_COCO_BOAT_MAP: dict[str, str | None] = {"boat": ObjectClass.VESSEL.value}

SEED_MODELS: list[dict[str, Any]] = [
    {
        "id": "demo-synthetic",
        "display_name": "Synthetic demo (not a detector)",
        "family": "demo",
        "variant": "synthetic",
        "license_spdx": "n/a",
        "is_demo": True,
        "description": "Deterministic fake targets for testing the UI and pipeline without a GPU. "
        "Output is flagged DEMO everywhere and is excluded from evidence packages.",
        "classes": ["boat", "buoy", "debris"],
        "class_map": {"boat": "Vessel", "buoy": "Trap", "debris": "DebrisItem"},
    },
    *[
        {
            "id": f"rfdetr-{v}-coco",
            "display_name": f"RF-DETR {v.title()} (COCO pretrained)",
            "family": "rfdetr",
            "variant": v,
            "license_spdx": "Apache-2.0",
            "description": "Zero-shot bootstrap: COCO-pretrained, only the 'boat' class is mapped to "
            "Vessel; everything else (including people) is dropped. Use it to "
            "pre-label footage for human review, then fine-tune on Miami waterways.",
            "classes": ["boat"],
            "class_map": dict(_COCO_BOAT_MAP),
        }
        for v in ("nano", "small", "medium", "large")
    ],
    {
        "id": "rfdetr-xlarge",
        "display_name": "RF-DETR XLarge",
        "family": "rfdetr",
        "variant": "xlarge",
        "license_spdx": "PML-1.0",
        "role": "blocked",
        "license_note": "Roboflow Platform Model License: commercial self-hosting requires an "
        "Enterprise agreement. Blocked by policy.",
    },
    {
        "id": "rfdetr-2xlarge",
        "display_name": "RF-DETR 2XLarge",
        "family": "rfdetr",
        "variant": "2xlarge",
        "license_spdx": "PML-1.0",
        "role": "blocked",
        "license_note": "Roboflow Platform Model License. Blocked by policy.",
    },
    *[
        {
            "id": f"ultralytics-{slug}",
            "display_name": name,
            "family": "ultralytics",
            "variant": slug,
            "license_spdx": "AGPL-3.0",
            "role": "blocked",
            "license_note": "Ultralytics YOLO is AGPL-3.0. Network use of AGPL code in a served SaaS "
            "triggers source disclosure. Blocked by policy.",
        }
        for slug, name in (("yolo26n", "YOLO26n"), ("yolo11n", "YOLO11n"), ("yolov8n", "YOLOv8n"))
    ],
]


def seed_models(db: Session) -> None:
    """Insert catalog entries that don't exist yet; never overwrite user-managed fields."""
    settings = get_settings()
    existing = {m.id for m in db.scalars(select(ModelVersion))}
    for spec in SEED_MODELS:
        if spec["id"] in existing:
            continue
        allowed = license_allowed(spec["license_spdx"])
        is_demo = bool(spec.get("is_demo"))
        role = spec.get("role") or "standby"
        enabled = allowed and (not is_demo or bool(settings.allow_demo_detector))
        db.add(
            ModelVersion(
                id=spec["id"],
                display_name=spec["display_name"],
                family=spec["family"],
                variant=spec.get("variant", ""),
                description=spec.get("description", ""),
                license_spdx=spec["license_spdx"],
                license_status="permitted" if allowed else "blocked",
                license_note=spec.get("license_note", ""),
                role="blocked" if not allowed else role,
                is_demo=is_demo,
                enabled=enabled,
                classes=spec.get("classes", []),
                class_map=spec.get("class_map", {}),
                metrics={},
                created_by=None,
            )
        )
    db.commit()


def get_inference_defaults(db: Session) -> dict[str, Any]:
    row = db.get(AppSetting, "inference_defaults")
    out = {**DEFAULT_INFERENCE, **(row.value if row else {})}
    out["video_stride"] = out.get("video_stride") or get_settings().video_default_stride
    return out


def set_inference_defaults(
    db: Session, values: dict[str, Any], actor_id: str | None
) -> dict[str, Any]:
    row = db.get(AppSetting, "inference_defaults")
    merged = {**DEFAULT_INFERENCE, **(row.value if row else {}), **values}
    if row is None:
        db.add(AppSetting(key="inference_defaults", value=merged, updated_by=actor_id))
    else:
        row.value = merged
        row.updated_by = actor_id
    return merged


def assert_usable(model: ModelVersion) -> None:
    if model.license_status == "blocked" or not license_allowed(model.license_spdx):
        raise ModelBlockedError(
            f"{model.display_name} is blocked by license policy ({model.license_spdx}). "
            f"{model.license_note}".strip()
        )
    if not model.enabled:
        raise ModelUnavailableError(f"{model.display_name} is disabled")
    if model.is_demo and not get_settings().allow_demo_detector:
        raise ModelUnavailableError("The synthetic demo model is disabled in this environment")


def preflight(model: ModelVersion) -> None:
    """Fail fast (at upload time) when a model's runtime dependency is not installed."""
    if model.family == "rfdetr" and importlib.util.find_spec("rfdetr") is None:
        raise ModelUnavailableError(
            f"{model.display_name} needs the 'rfdetr' package on the server "
            "(pip install rfdetr; Apache-2.0, PyTorch, GPU recommended)."
        )


def resolve_default_model(db: Session) -> ModelVersion:
    """Default model: configured one if usable, else best usable real model, else demo (dev)."""
    defaults = get_inference_defaults(db)
    candidates: list[ModelVersion] = []
    if defaults.get("default_model_id"):
        m = db.get(ModelVersion, defaults["default_model_id"])
        if m:
            candidates.append(m)
    models = list(db.scalars(select(ModelVersion).where(ModelVersion.enabled.is_(True))))
    # fine-tuned (trained) models first, then bootstrap models, demo last
    models.sort(key=lambda m: (m.is_demo, m.training_run_id is None, m.family != "rfdetr", m.id))
    candidates.extend(models)
    for m in candidates:
        try:
            assert_usable(m)
            preflight(m)
        except (ModelBlockedError, ModelUnavailableError):
            continue
        return m
    raise ModelUnavailableError("No usable detection model is configured")


# ----------------------------------------------------------------------- label mapping
def map_label(model: ModelVersion, label: str) -> str | None:
    """Map a source label to an ontology class; ``None`` means drop the detection."""
    if model.class_map:
        return model.class_map.get(label)
    for c in ONTOLOGY_CLASSES:
        if c.lower() == label.lower():
            return c
    return None


# ----------------------------------------------------------------------- detector pool
@dataclass
class LoadedDetector:
    model_id: str
    backend: DetectorBackend
    lock: threading.Lock = field(default_factory=threading.Lock)

    def predict(
        self, image_bgr: np.ndarray, ctx: FrameContext, conf: float, iou: float
    ) -> RawDetections:
        with self.lock:  # GPU models are not thread-safe
            return self.backend.predict(image_bgr, ctx, conf, iou)


class DetectorPool:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loaded: dict[tuple[str, str], LoadedDetector] = {}

    def get(self, model: ModelVersion) -> LoadedDetector:
        assert_usable(model)
        key = (model.id, model.version_hash)
        with self._lock:
            hit = self._loaded.get(key)
            if hit:
                return hit
            backend = self._build(model)
            try:
                backend.load()
            except DetectorUnavailableError as exc:
                raise ModelUnavailableError(str(exc)) from exc
            loaded = LoadedDetector(model_id=model.id, backend=backend)
            self._loaded[key] = loaded
            return loaded

    def evict(self, model_id: str | None = None) -> None:
        with self._lock:
            for key in [k for k in self._loaded if model_id is None or k[0] == model_id]:
                self._loaded.pop(key, None)

    @staticmethod
    def _build(model: ModelVersion) -> DetectorBackend:
        settings = get_settings()
        if model.family == "demo":
            return SyntheticBackend()
        if model.family == "rfdetr":
            weights = None
            if model.weights_path:
                path = settings.data_dir / model.weights_path
                if not path.is_file():
                    raise ModelUnavailableError(f"Weights file missing for {model.display_name}")
                weights = str(path)
            try:
                return RFDETRBackend(
                    model.variant,
                    weights,
                    settings.detector_device,
                    class_names=model.classes or None,
                )
            except DetectorUnavailableError as exc:
                raise ModelUnavailableError(str(exc)) from exc
        raise ModelUnavailableError(f"No inference backend for model family '{model.family}'")


pool = DetectorPool()
