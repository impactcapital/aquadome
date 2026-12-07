"""Multi-object tracker (ByteTrack-style two-stage association, no external deps).

Why this exists: the license policy blocks AGPL code and the ``boxmot`` package is
AGPL-3.0, while ``supervision`` no longer ships ByteTrack. This tracker is
dependency-light (numpy + scipy, both BSD) and fits the dashboard's needs:
stable IDs for vessels that anchor or drift slowly in footage from a mostly
stationary or slowly moving drone.

Limitations (documented, not hidden): there is no camera-motion compensation or
appearance model. Fast pans/zooms will fragment tracks. The ``Tracker`` protocol
lets a BoT-SORT implementation (Apache-2.0 ``trackers`` package) drop in later.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Protocol

import numpy as np

try:  # scipy ships with supervision; fall back to greedy matching if absent
    from scipy.optimize import linear_sum_assignment
except ImportError:  # pragma: no cover
    linear_sum_assignment = None


class Tracker(Protocol):
    def update(self, boxes: np.ndarray, scores: np.ndarray, labels: list[str]) -> list[int]:
        """Return a track id for every input detection (same order)."""
        ...

    def reset(self) -> None: ...


def iou_matrix(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Pairwise IoU between (N,4) and (M,4) xyxy boxes."""
    if len(a) == 0 or len(b) == 0:
        return np.zeros((len(a), len(b)), dtype=np.float32)
    ix1 = np.maximum(a[:, None, 0], b[None, :, 0])
    iy1 = np.maximum(a[:, None, 1], b[None, :, 1])
    ix2 = np.minimum(a[:, None, 2], b[None, :, 2])
    iy2 = np.minimum(a[:, None, 3], b[None, :, 3])
    inter = np.clip(ix2 - ix1, 0, None) * np.clip(iy2 - iy1, 0, None)
    area_a = (a[:, 2] - a[:, 0]) * (a[:, 3] - a[:, 1])
    area_b = (b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1])
    union = area_a[:, None] + area_b[None, :] - inter
    result: np.ndarray = np.where(union > 0, inter / np.maximum(union, 1e-9), 0.0).astype(
        np.float32
    )
    return result


def _assign(iou: np.ndarray, min_iou: float) -> list[tuple[int, int]]:
    """Maximize total IoU; drop pairs below ``min_iou``."""
    if iou.size == 0:
        return []
    if linear_sum_assignment is not None:
        rows, cols = linear_sum_assignment(-iou)
        return [(int(r), int(c)) for r, c in zip(rows, cols, strict=True) if iou[r, c] >= min_iou]
    pairs: list[tuple[int, int]] = []  # greedy fallback
    used_r: set[int] = set()
    used_c: set[int] = set()
    for flat in np.argsort(-iou, axis=None):
        r, c = divmod(int(flat), iou.shape[1])
        if iou[r, c] < min_iou:
            break
        if r in used_r or c in used_c:
            continue
        pairs.append((r, c))
        used_r.add(r)
        used_c.add(c)
    return pairs


@dataclass
class _Track:
    id: int
    box: np.ndarray
    velocity: np.ndarray = field(default_factory=lambda: np.zeros(4, dtype=np.float32))
    hits: int = 1
    misses: int = 0
    votes: dict[str, float] = field(default_factory=lambda: defaultdict(float))

    def predicted(self) -> np.ndarray:
        pred: np.ndarray = self.box + self.velocity * (self.misses + 1)
        return pred

    def update(self, box: np.ndarray, label: str, score: float) -> None:
        steps = self.misses + 1
        self.velocity = 0.6 * self.velocity + 0.4 * (box - self.box) / steps
        self.box = box
        self.hits += 1
        self.misses = 0
        self.votes[label] += float(score)

    @property
    def label(self) -> str:
        return max(self.votes, key=self.votes.get) if self.votes else "Unknown"  # type: ignore[arg-type]


class IoUTracker:
    """Two-stage (high/low confidence) IoU tracker with constant-velocity prediction."""

    def __init__(
        self,
        high_thresh: float = 0.5,
        match_iou: float = 0.3,
        low_match_iou: float = 0.2,
        max_misses: int = 15,
        min_hits: int = 2,
    ) -> None:
        self.high_thresh = high_thresh
        self.match_iou = match_iou
        self.low_match_iou = low_match_iou
        self.max_misses = max_misses
        self.min_hits = min_hits
        self._tracks: list[_Track] = []
        self._next_id = 1

    def reset(self) -> None:
        self._tracks.clear()
        self._next_id = 1

    @property
    def confirmed_track_ids(self) -> set[int]:
        return {t.id for t in self._tracks if t.hits >= self.min_hits}

    def update(self, boxes: np.ndarray, scores: np.ndarray, labels: list[str]) -> list[int]:
        n = len(boxes)
        ids = [-1] * n
        boxes = np.asarray(boxes, dtype=np.float32).reshape(-1, 4)
        scores = np.asarray(scores, dtype=np.float32).reshape(-1)

        high = [i for i in range(n) if scores[i] >= self.high_thresh]
        low = [i for i in range(n) if scores[i] < self.high_thresh]
        unmatched_tracks = list(range(len(self._tracks)))

        # Stage 1: high-confidence detections vs all tracks
        pred = np.array([t.predicted() for t in self._tracks], dtype=np.float32).reshape(-1, 4)
        matched_high: set[int] = set()
        if high and self._tracks:
            iou = iou_matrix(boxes[high], pred)
            for r, c in _assign(iou, self.match_iou):
                di = high[r]
                self._tracks[c].update(boxes[di], labels[di], float(scores[di]))
                ids[di] = self._tracks[c].id
                matched_high.add(di)
                unmatched_tracks.remove(c)

        # Stage 2: low-confidence detections rescue still-unmatched tracks
        if low and unmatched_tracks:
            iou = iou_matrix(boxes[low], pred[unmatched_tracks])
            matched_t: list[int] = []
            for r, c in _assign(iou, self.low_match_iou):
                di, ti = low[r], unmatched_tracks[c]
                self._tracks[ti].update(boxes[di], labels[di], float(scores[di]))
                ids[di] = self._tracks[ti].id
                matched_t.append(ti)
            unmatched_tracks = [t for t in unmatched_tracks if t not in matched_t]

        # Age out unmatched tracks
        for ti in unmatched_tracks:
            self._tracks[ti].misses += 1
        self._tracks = [t for t in self._tracks if t.misses <= self.max_misses]

        # New tracks only from unmatched high-confidence detections
        for di in high:
            if ids[di] == -1:
                track = _Track(id=self._next_id, box=boxes[di].copy())
                track.votes[labels[di]] += float(scores[di])
                self._tracks.append(track)
                ids[di] = track.id
                self._next_id += 1

        # Low-confidence detections that matched nothing stay untracked (id -1 -> None upstream)
        return ids

    def label_for(self, track_id: int) -> str | None:
        for t in self._tracks:
            if t.id == track_id:
                return t.label
        return None
