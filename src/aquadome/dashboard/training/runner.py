"""Training subprocess entry point.

Run as ``python -m aquadome.dashboard.training.runner --spec spec.json``. It is a separate
process so a CUDA out-of-memory error or crash cannot take the web server down, and so the
GPU is released when training ends. Progress is read by the server from ``metrics.csv``
(written by RF-DETR's PyTorch Lightning stack) and the final outcome from ``status.json``.

Backends
--------
rfdetr   fine-tune RF-DETR (Apache-2.0 sizes only) on the exported COCO dataset.
dry-run  validate the dataset on disk (files, boxes, classes); trains nothing and reports
         no metrics. Use it to check an export before spending GPU time.
"""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from pathlib import Path
from typing import Any

_RFDETR_CLASSES = {
    "nano": "RFDETRNano",
    "small": "RFDETRSmall",
    "medium": "RFDETRMedium",
    "large": "RFDETRLarge",
}
_CHECKPOINT_PREFERENCE = (
    "checkpoint_best_total.pth",
    "checkpoint_best_ema.pth",
    "checkpoint_best_regular.pth",
)


def _write_status(out: Path, payload: dict[str, Any]) -> None:
    tmp = out / "status.json.tmp"
    tmp.write_text(json.dumps(payload))
    tmp.replace(out / "status.json")


def run_dry(spec: dict[str, Any]) -> dict[str, Any]:
    root = Path(spec["dataset_dir"])
    report: dict[str, Any] = {"splits": {}}
    for split in ("train", "valid", "test"):
        ann_path = root / split / "_annotations.coco.json"
        if not ann_path.exists():
            if split == "test":
                continue
            raise FileNotFoundError(f"Missing {ann_path}")
        data = json.loads(ann_path.read_text())
        images = {im["id"]: im for im in data["images"]}
        missing = [
            im["file_name"]
            for im in images.values()
            if not (root / split / im["file_name"]).exists()
        ]
        if missing:
            raise FileNotFoundError(
                f"{len(missing)} image files missing in {split}, e.g. {missing[0]}"
            )
        cats = {c["id"] for c in data["categories"]}
        bad = 0
        for a in data["annotations"]:
            im = images.get(a["image_id"])
            x, y, w, h = a["bbox"]
            if (
                im is None
                or a["category_id"] not in cats
                or w <= 0
                or h <= 0
                or x < 0
                or y < 0
                or x + w > im["width"] + 1
                or y + h > im["height"] + 1
            ):
                bad += 1
        if bad:
            raise ValueError(f"{bad} invalid boxes in {split}")
        report["splits"][split] = {"images": len(images), "boxes": len(data["annotations"])}
    return {
        "dry_run": True,
        "weights": None,
        "report": report,
        "message": "Dataset validated. No training was performed.",
    }


def run_rfdetr(spec: dict[str, Any]) -> dict[str, Any]:
    import rfdetr

    base = spec["base"]
    cls = getattr(rfdetr, _RFDETR_CLASSES[base["variant"]])
    model = cls(pretrain_weights=base["weights_path"]) if base.get("weights_path") else cls()
    out = Path(spec["output_dir"])
    model.train(
        dataset_dir=spec["dataset_dir"],
        output_dir=str(out),
        epochs=spec["epochs"],
        batch_size=spec["batch_size"],
        grad_accum_steps=spec["grad_accum_steps"],
        lr=spec["lr"],
    )
    weights = next((n for n in _CHECKPOINT_PREFERENCE if (out / n).exists()), None)
    if weights is None:
        candidates = sorted(out.glob("*.pth"), key=lambda p: p.stat().st_mtime)
        weights = candidates[-1].name if candidates else None
    if weights is None:
        raise RuntimeError("Training finished but no checkpoint was written")
    class_names: list[str] | None = None
    cfg = out / "training_config.json"
    if cfg.exists():
        try:
            class_names = json.loads(cfg.read_text()).get("class_names")
        except json.JSONDecodeError:
            class_names = None
    if not class_names:
        class_names = list(getattr(model, "class_names", []) or [])
    return {"dry_run": False, "weights": weights, "class_names": class_names}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--spec", required=True)
    args = parser.parse_args(argv)
    spec = json.loads(Path(args.spec).read_text())
    out = Path(spec["output_dir"])
    out.mkdir(parents=True, exist_ok=True)
    try:
        result = run_dry(spec) if spec["backend"] == "dry-run" else run_rfdetr(spec)
        _write_status(out, {"ok": True, **result})
        return 0
    except Exception as exc:  # noqa: BLE001 - process boundary
        traceback.print_exc()
        _write_status(out, {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:600]})
        return 1


if __name__ == "__main__":
    sys.exit(main())
