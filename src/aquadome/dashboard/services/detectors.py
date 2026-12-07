"""Detector backends for the dashboard.

Every backend returns *source* labels; the registry maps them onto the AquaDome
ontology (``ObjectClass``) so downstream code only ever sees ontology classes.

Backends
--------
* ``RFDETRBackend``    -- RF-DETR (Nano..Large are Apache-2.0). Lazy import; needs ``rfdetr`` + torch.
* ``SyntheticBackend`` -- deterministic *fake* targets for UI/pipeline testing without a GPU.
                          Results are flagged ``is_demo`` end to end and are excluded from evidence.

Ultralytics YOLO (AGPL-3.0) and RF-DETR XL/2XL (PML-1.0) are intentionally *not*
implemented; the registry lists them as blocked.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from typing import Protocol

import numpy as np


@dataclass(frozen=True)
class FrameContext:
    frame_index: int
    t_s: float
    seed: str  # stable per media asset (its SHA-256)


@dataclass
class RawDetections:
    boxes: np.ndarray  # (N, 4) float32 xyxy, pixels
    scores: np.ndarray  # (N,) float32
    labels: list[str]  # source-model labels

    @staticmethod
    def empty() -> RawDetections:
        return RawDetections(np.zeros((0, 4), np.float32), np.zeros((0,), np.float32), [])

    def __len__(self) -> int:
        return len(self.labels)


class DetectorBackend(Protocol):
    def load(self) -> None: ...

    def predict(
        self, image_bgr: np.ndarray, ctx: FrameContext, conf: float, iou: float
    ) -> RawDetections: ...


class DetectorUnavailableError(RuntimeError):
    """Raised when a backend's optional dependency or weights are missing."""


# --------------------------------------------------------------------------- synthetic
class SyntheticBackend:
    """Deterministic moving targets, seeded by the media hash. NOT a real detector."""

    classes = ("boat", "boat", "boat", "buoy", "debris")

    def load(self) -> None:
        return None

    def predict(
        self, image_bgr: np.ndarray, ctx: FrameContext, conf: float, iou: float
    ) -> RawDetections:
        h, w = image_bgr.shape[:2]
        digest = hashlib.sha256(ctx.seed.encode()).digest()
        n = 3 + digest[0] % 3
        boxes, scores, labels = [], [], []
        for i in range(n):
            b = digest[1 + i * 6 : 7 + i * 6]
            cx0, cy0 = (b[0] / 255) * 0.7 + 0.15, (b[1] / 255) * 0.7 + 0.15
            vx, vy = (b[2] / 255 - 0.5) * 0.02, (b[3] / 255 - 0.5) * 0.01  # fraction / second
            size = 0.05 + (b[4] / 255) * 0.07
            cx = (cx0 + vx * ctx.t_s) % 1.0
            cy = (cy0 + vy * ctx.t_s + 0.004 * math.sin(ctx.t_s * 1.7 + i)) % 1.0
            bw, bh = size * w * (1.6 if i < 3 else 0.7), size * h * (0.8 if i < 3 else 0.7)
            x1, y1 = cx * w - bw / 2, cy * h - bh / 2
            score = 0.55 + (b[5] / 255) * 0.4
            if score < conf:
                continue
            boxes.append(
                [max(0.0, x1), max(0.0, y1), min(float(w), x1 + bw), min(float(h), y1 + bh)]
            )
            scores.append(score)
            labels.append(self.classes[i % len(self.classes)])
        if not boxes:
            return RawDetections.empty()
        return RawDetections(np.asarray(boxes, np.float32), np.asarray(scores, np.float32), labels)


# --------------------------------------------------------------------------- RF-DETR
# Verified against rfdetr 1.13: Nano..Large are Apache-2.0; RFDETRBase is deprecated; XL/2XL are PML-1.0.
_RFDETR_CLASSES = {
    "nano": "RFDETRNano",
    "small": "RFDETRSmall",
    "medium": "RFDETRMedium",
    "large": "RFDETRLarge",
}
PERMITTED_RFDETR_VARIANTS = frozenset(_RFDETR_CLASSES)


class RFDETRBackend:
    """RF-DETR inference. DETR-family models are NMS-free, so ``iou`` is ignored."""

    def __init__(
        self,
        variant: str,
        weights_path: str | None,
        device: str = "cpu",
        class_names: list[str] | None = None,
    ) -> None:
        if variant not in PERMITTED_RFDETR_VARIANTS:
            raise DetectorUnavailableError(
                f"RF-DETR variant '{variant}' is not permitted (only Apache-2.0 sizes: "
                f"{sorted(PERMITTED_RFDETR_VARIANTS)})."
            )
        self.variant = variant
        self.weights_path = weights_path
        self.device = device
        self._class_names = class_names
        self._model = None
        self._names: dict[int, str] = {}

    def load(self) -> None:
        try:
            import rfdetr
        except ImportError as exc:
            raise DetectorUnavailableError(
                "RF-DETR is not installed. Install with: pip install rfdetr "
                "(Apache-2.0; needs PyTorch, GPU recommended)."
            ) from exc
        # RF-DETR picks its own device (CUDA when available); there is no per-model device argument.
        if self.weights_path:
            self._model = rfdetr.from_checkpoint(
                self.weights_path
            )  # fine-tuned: class inferred from file
        else:
            self._model = getattr(
                rfdetr, _RFDETR_CLASSES[self.variant]
            )()  # COCO-pretrained, auto-download
        self._names = self._resolve_names()

    def _resolve_names(self) -> dict[int, str]:
        """Map prediction class ids -> names the way RF-DETR itself does (handles sparse COCO ids)."""
        try:
            from rfdetr.utilities.class_names import prediction_labels

            mapping = dict(prediction_labels(self._model).class_id_to_name)
            if mapping:
                return {int(k): str(v) for k, v in mapping.items()}
        except Exception:  # noqa: BLE001 - private-ish helper; fall back to the public property
            pass
        names = getattr(self._model, "class_names", None)
        if names:
            return dict(enumerate(map(str, names)))
        if self._class_names:
            return dict(enumerate(self._class_names))
        raise DetectorUnavailableError(
            "Cannot resolve class names for this RF-DETR model; refusing to guess."
        )

    def predict(
        self, image_bgr: np.ndarray, ctx: FrameContext, conf: float, iou: float
    ) -> RawDetections:
        if self._model is None:
            raise DetectorUnavailableError("Detector not loaded")
        rgb = np.ascontiguousarray(image_bgr[:, :, ::-1])
        det = self._model.predict(rgb, threshold=conf)  # RGB in, supervision.Detections out
        if det is None or len(det) == 0:
            return RawDetections.empty()
        labels = [self._names.get(int(c), f"class_{int(c)}") for c in det.class_id]
        return RawDetections(
            np.asarray(det.xyxy, np.float32),
            np.asarray(det.confidence, np.float32),
            labels,
        )
