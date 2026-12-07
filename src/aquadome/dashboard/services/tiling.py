"""Overlapping-tile inference for small objects in high-resolution drone frames.

At altitude a vessel may be only tens of pixels wide in a 4K frame; a detector that
resizes the whole frame to ~600 px loses it. Tiling runs the detector on
overlapping crops at (near) native resolution and merges the results.
"""

from __future__ import annotations

from collections.abc import Callable

import numpy as np

from .detectors import RawDetections
from .tracker import iou_matrix

Predictor = Callable[[np.ndarray], RawDetections]


def tile_origins(length: int, tile: int, overlap: float) -> list[int]:
    if length <= tile:
        return [0]
    step = max(1, int(tile * (1.0 - overlap)))
    starts = list(range(0, length - tile + 1, step))
    if starts[-1] != length - tile:
        starts.append(length - tile)
    return starts


def class_aware_nms(det: RawDetections, iou_thresh: float) -> RawDetections:
    if len(det) <= 1:
        return det
    keep: list[int] = []
    labels = np.array(det.labels)
    for label in np.unique(labels):
        idx = np.where(labels == label)[0]
        order = idx[np.argsort(-det.scores[idx])]
        while len(order):
            best = order[0]
            keep.append(int(best))
            if len(order) == 1:
                break
            ious = iou_matrix(det.boxes[[best]], det.boxes[order[1:]])[0]
            order = order[1:][ious < iou_thresh]
    keep.sort()
    return RawDetections(det.boxes[keep], det.scores[keep], [det.labels[i] for i in keep])


def predict_tiled(
    predict: Predictor,
    image: np.ndarray,
    tile: int = 1024,
    overlap: float = 0.2,
    nms_iou: float = 0.5,
) -> RawDetections:
    h, w = image.shape[:2]
    boxes: list[np.ndarray] = []
    scores: list[np.ndarray] = []
    labels: list[str] = []
    for y0 in tile_origins(h, tile, overlap):
        for x0 in tile_origins(w, tile, overlap):
            crop = image[y0 : y0 + tile, x0 : x0 + tile]
            det = predict(crop)
            if len(det) == 0:
                continue
            shifted = det.boxes.copy()
            shifted[:, [0, 2]] += x0
            shifted[:, [1, 3]] += y0
            boxes.append(shifted)
            scores.append(det.scores)
            labels.extend(det.labels)
    if not boxes:
        return RawDetections.empty()
    merged = RawDetections(np.concatenate(boxes), np.concatenate(scores), labels)
    return class_aware_nms(merged, nms_iou)
