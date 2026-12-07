"""Build COCO-format training datasets from human-reviewed frames.

Only frames a person has verified (saved through the review UI) become ground truth.
Synthetic demo output, purged media, and unreviewed model predictions are never used.

Leakage control: adjacent video frames are near-duplicates, so splitting at frame level
would leak validation data into training. Frames are split by *source media* (all frames
of one video land in the same split). With fewer than three source media there is no way
to do that, so a chronological block split is used and the dataset is flagged.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import cv2
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.orm import Annotation, Dataset, DetectionJob, FrameReview, MediaAsset, User, new_id
from ..settings import get_settings
from . import storage
from .registry import ONTOLOGY_CLASSES

SPLITS = ("train", "valid", "test")


class DatasetError(ValueError):
    pass


def _split_media(media: list[MediaAsset]) -> dict[str, str]:
    """Deterministic media-level split by hash rank (80/10/10, valid always non-empty)."""
    ranked = sorted(media, key=lambda m: (int(m.sha256[:8], 16), m.id))
    n = len(ranked)
    n_valid = max(1, round(n * 0.1))
    n_test = max(1, round(n * 0.1)) if n >= 5 else 0
    out: dict[str, str] = {}
    for i, m in enumerate(ranked):
        if i < n - n_valid - n_test:
            out[m.id] = "train"
        elif i < n - n_test:
            out[m.id] = "valid"
        else:
            out[m.id] = "test"
    return out


def build_dataset(
    db: Session, user: User, name: str, tenant_scope: str | None, min_frames: int
) -> Dataset:
    stmt = (
        select(FrameReview, DetectionJob)
        .join(DetectionJob, DetectionJob.id == FrameReview.job_id)
        .join(MediaAsset, MediaAsset.id == DetectionJob.media_id)
        .where(
            DetectionJob.status == "completed",
            DetectionJob.is_demo.is_(False),
            MediaAsset.purged_at.is_(None),
        )
    )
    if tenant_scope:
        stmt = stmt.where(DetectionJob.tenant_id == tenant_scope)
    rows = db.execute(stmt.order_by(FrameReview.reviewed_at.desc())).unique().all()

    # one entry per (media, frame): the most recent review wins
    chosen: dict[tuple[str, int], tuple[FrameReview, DetectionJob]] = {}
    for review, job in rows:
        chosen.setdefault((job.media_id, review.frame_index), (review, job))
    if len(chosen) < min_frames:
        raise DatasetError(
            f"Only {len(chosen)} reviewed frame{'' if len(chosen) == 1 else 's'} {'is' if len(chosen) == 1 else 'are'} available; at least {min_frames} are required. "
            "Review more frames in the record viewer first."
        )

    media_by_id = {job.media_id: job.media for _, job in chosen.values()}
    by_media: dict[str, list[tuple[FrameReview, DetectionJob]]] = defaultdict(list)
    for (mid, _), val in chosen.items():
        by_media[mid].append(val)

    warnings: list[str] = []
    assignment: dict[tuple[str, int], str] = {}
    if len(media_by_id) >= 3:
        split_of = _split_media(list(media_by_id.values()))
        for key in chosen:
            assignment[key] = split_of[key[0]]
    else:
        warnings.append(
            "Fewer than 3 source media: frames were split chronologically within each media file. "
            "Validation metrics may be optimistic; add more distinct flights."
        )
        for mid, items in by_media.items():
            ordered = sorted(items, key=lambda it: it[0].frame_index)
            n = len(ordered)
            n_val = max(1, round(n * 0.1))
            n_test = max(1, round(n * 0.1)) if n >= 10 else 0
            for i, (review, _) in enumerate(ordered):
                key = (mid, review.frame_index)
                assignment[key] = (
                    "train" if i < n - n_val - n_test else ("valid" if i < n - n_test else "test")
                )

    ds_id = new_id()
    root = get_settings().training_dir / "datasets" / ds_id
    for split in SPLITS:
        (root / split).mkdir(parents=True, exist_ok=True)

    cat_ids = {c: i + 1 for i, c in enumerate(ONTOLOGY_CLASSES)}
    coco: dict[str, dict[str, Any]] = {
        s: {
            "images": [],
            "annotations": [],
            "categories": [
                {"id": cid, "name": c, "supercategory": "none"} for c, cid in cat_ids.items()
            ],
        }
        for s in SPLITS
    }
    box_stats: dict[str, Counter[str]] = {s: Counter() for s in SPLITS}
    manifest: list[dict[str, Any]] = []
    ann_id = 1
    negatives = 0

    for (mid, frame_index), (review, job) in sorted(chosen.items()):
        split = assignment[(mid, frame_index)]
        frame = storage.read_frame(job.media, frame_index)
        h, w = frame.shape[:2]
        fname = f"{job.code}_{frame_index:07d}.jpg"
        cv2.imwrite(str(root / split / fname), frame, [cv2.IMWRITE_JPEG_QUALITY, 95])
        image_id = len(coco[split]["images"]) + 1
        coco[split]["images"].append({"id": image_id, "file_name": fname, "width": w, "height": h})
        boxes = db.scalars(
            select(Annotation).where(
                Annotation.job_id == job.id, Annotation.frame_index == frame_index
            )
        ).all()
        if not boxes:
            negatives += 1
        for b in boxes:
            bw, bh = b.x2 - b.x1, b.y2 - b.y1
            coco[split]["annotations"].append(
                {
                    "id": ann_id,
                    "image_id": image_id,
                    "category_id": cat_ids[b.class_name],
                    "bbox": [round(b.x1, 2), round(b.y1, 2), round(bw, 2), round(bh, 2)],
                    "area": round(bw * bh, 2),
                    "iscrowd": 0,
                }
            )
            ann_id += 1
            box_stats[split][b.class_name] += 1
        manifest.append(
            {
                "file": f"{split}/{fname}",
                "record": job.code,
                "media_sha256": job.media.sha256,
                "frame_index": frame_index,
                "reviewer_id": review.reviewer_id,
                "reviewed_at": review.reviewed_at.isoformat(),
            }
        )

    for split in SPLITS:
        (root / split / "_annotations.coco.json").write_text(json.dumps(coco[split]))
    (root / "manifest.json").write_text(
        json.dumps({"classes": ONTOLOGY_CLASSES, "frames": manifest}, indent=1)
    )

    total_boxes = sum(sum(c.values()) for c in box_stats.values())
    if total_boxes == 0:
        raise DatasetError("The reviewed frames contain no boxes; there is nothing to learn from.")
    if not coco["valid"]["images"]:
        raise DatasetError(
            "No validation frames could be allocated; review frames from more media."
        )
    present = {c for s in SPLITS for c in box_stats[s]}
    missing = [c for c in ONTOLOGY_CLASSES if c not in present]
    if missing:
        warnings.append(
            "No examples for: " + ", ".join(missing) + ". The model will not learn these classes."
        )

    ds = Dataset(
        id=ds_id,
        name=name,
        tenant_scope=tenant_scope,
        path=str(root.relative_to(get_settings().data_dir)),
        classes=list(ONTOLOGY_CLASSES),
        created_by=user.id,
        stats={
            "images": {s: len(coco[s]["images"]) for s in SPLITS},
            "boxes": {s: dict(box_stats[s]) for s in SPLITS},
            "media": len(media_by_id),
            "negatives": negatives,
            "warnings": warnings,
            "reviewers": sorted({r.reviewer_id for r, _ in chosen.values()}),
        },
    )
    db.add(ds)
    db.flush()
    return ds


def dataset_root(ds: Dataset) -> Path:
    return get_settings().data_dir / ds.path
