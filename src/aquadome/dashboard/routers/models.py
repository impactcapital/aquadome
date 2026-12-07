"""Model catalog, inference defaults, and same-image multi-model comparison."""

from __future__ import annotations

import time
from typing import Any

import cv2
import numpy as np
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from sqlalchemy import select

from ..core.audit import audit
from ..core.guards import sniff_kind
from ..core.orm import ModelVersion, User
from ..core.security import DbSession, Perm, require
from ..schemas import InferenceDefaults, ModelUpdate
from ..serializers import model_dict
from ..services import inference, registry
from ..services.detectors import FrameContext, RawDetections

router = APIRouter(prefix="/models", tags=["models"])
Viewer = Depends(require(Perm.MODELS_VIEW))
Manager = Depends(require(Perm.MODELS_MANAGE))
Comparer = Depends(require(Perm.MODELS_VIEW, Perm.DETECT))

MAX_COMPARE_MODELS = 4
MAX_COMPARE_BYTES = 20 * 1024 * 1024


@router.get("")
def list_models(db: DbSession, user: User = Viewer) -> dict[str, Any]:
    models = db.scalars(
        select(ModelVersion).order_by(ModelVersion.created_at, ModelVersion.id)
    ).all()
    defaults = registry.get_inference_defaults(db)
    try:
        effective = registry.resolve_default_model(db).id
    except registry.ModelUnavailableError:
        effective = None
    return {
        "items": [model_dict(m, user) for m in models],
        "defaults": defaults,
        "effective_default_model_id": effective,
        "classes": registry.ONTOLOGY_CLASSES,
        "blocked_license_patterns": list(registry.BLOCKED_LICENSE_PATTERNS),
    }


@router.get("/defaults")
def get_defaults(db: DbSession, user: User = Viewer) -> dict[str, Any]:
    return registry.get_inference_defaults(db)


@router.put("/defaults")
def put_defaults(
    body: InferenceDefaults, request: Request, db: DbSession, admin: User = Manager
) -> dict[str, Any]:
    values = body.model_dump(exclude_unset=True)
    if values.get("default_model_id"):
        model = db.get(ModelVersion, values["default_model_id"])
        if model is None:
            raise HTTPException(404, "Unknown model")
        try:
            registry.assert_usable(model)
        except (registry.ModelBlockedError, registry.ModelUnavailableError) as exc:
            raise HTTPException(403, str(exc)) from exc
        _mark_default(db, model)
    merged = registry.set_inference_defaults(
        db, {k: v for k, v in values.items() if v is not None}, admin.id
    )
    audit(db, admin, "models.defaults_updated", "settings", "inference_defaults", values, request)
    db.commit()
    return merged


def _mark_default(db: DbSession, model: ModelVersion) -> None:
    for m in db.scalars(select(ModelVersion).where(ModelVersion.role == "default")):
        if m.id != model.id:
            m.role = "standby"
    model.role = "default"


@router.patch("/{model_id}")
def update_model(
    model_id: str, body: ModelUpdate, request: Request, db: DbSession, admin: User = Manager
) -> dict[str, Any]:
    model = db.get(ModelVersion, model_id)
    if model is None:
        raise HTTPException(404, "Model not found")
    if model.license_status == "blocked":
        raise HTTPException(
            403,
            f"Blocked by license policy ({model.license_spdx}); it cannot be enabled or promoted",
        )
    changes: dict[str, Any] = {}
    if body.display_name is not None:
        model.display_name = body.display_name
    if body.description is not None:
        model.description = body.description
    if body.enabled is not None:
        model.enabled = body.enabled
        changes["enabled"] = body.enabled
        if not body.enabled:
            registry.pool.evict(model.id)
    if body.role is not None:
        try:
            registry.assert_usable(model)
        except (registry.ModelBlockedError, registry.ModelUnavailableError) as exc:
            raise HTTPException(409, str(exc)) from exc
        if body.role == "default":
            _mark_default(db, model)
            registry.set_inference_defaults(db, {"default_model_id": model.id}, admin.id)
        else:
            model.role = body.role
        changes["role"] = body.role
    audit(db, admin, "model.updated", "model", model.id, changes, request)
    db.commit()
    return {"model": model_dict(model, admin)}


@router.post("/compare")
def compare_models(
    db: DbSession,
    user: User = Comparer,
    image: UploadFile = File(...),
    model_ids: str = Form(..., description="comma-separated model ids"),
    confidence: float = Form(default=0.4, ge=0.05, le=0.95),
    iou: float = Form(default=0.7, ge=0.1, le=0.95),
) -> dict[str, Any]:
    """Run one image through several models with identical parameters. Nothing is stored."""
    ids = [m.strip() for m in model_ids.split(",") if m.strip()][:MAX_COMPARE_MODELS]
    if not ids:
        raise HTTPException(422, "Select at least one model")
    data = image.file.read(MAX_COMPARE_BYTES + 1)
    if len(data) > MAX_COMPARE_BYTES:
        raise HTTPException(413, "Image exceeds 20 MB")
    if sniff_kind(data[:16]) != "image":
        raise HTTPException(415, "Upload a JPEG, PNG or WebP image")
    frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        raise HTTPException(422, "Image could not be decoded")
    h, w = frame.shape[:2]
    results = []
    for mid in ids:
        model = db.get(ModelVersion, mid)
        if model is None:
            results.append({"model_id": mid, "error": "Unknown model"})
            continue
        entry: dict[str, Any] = {
            "model_id": mid,
            "name": model.display_name,
            "is_demo": model.is_demo,
        }
        try:
            registry.assert_usable(model)
            registry.preflight(model)
            loaded = registry.pool.get(model)
            t0 = time.perf_counter()
            use_tiles = max(h, w) > inference.TILING_AUTO_THRESHOLD_PX
            ctx = FrameContext(0, 0.0, "compare")
            if use_tiles:
                from ..services.tiling import predict_tiled

                def _predict(
                    crop: np.ndarray, _l: Any = loaded, _c: FrameContext = ctx
                ) -> RawDetections:
                    det: RawDetections = _l.predict(crop, _c, confidence, iou)
                    return det

                raw = predict_tiled(_predict, frame)
            else:
                raw = loaded.predict(frame, ctx, confidence, iou)
            entry["ms"] = round((time.perf_counter() - t0) * 1000, 1)
            boxes = []
            for i, label in enumerate(raw.labels):
                cls = registry.map_label(model, label)
                if cls:
                    b = raw.boxes[i]
                    boxes.append(
                        {
                            "class_name": cls,
                            "confidence": round(float(raw.scores[i]), 3),
                            "x1": float(b[0]),
                            "y1": float(b[1]),
                            "x2": float(b[2]),
                            "y2": float(b[3]),
                        }
                    )
            entry["objects"] = len(boxes)
            entry["boxes"] = boxes
        except (registry.ModelBlockedError, registry.ModelUnavailableError) as exc:
            entry["error"] = str(exc)
        results.append(entry)
    return {"width": w, "height": h, "confidence": confidence, "iou": iou, "results": results}
