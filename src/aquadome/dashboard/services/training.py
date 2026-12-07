"""Training run orchestration: start the runner subprocess, follow its metrics, register the model."""

from __future__ import annotations

import contextlib
import csv
import hashlib
import importlib.util
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.db import session_scope
from ..core.orm import Dataset, ModelVersion, TrainingRun, User, new_id, utcnow
from ..settings import get_settings
from . import registry
from .datasets import dataset_root
from .detectors import PERMITTED_RFDETR_VARIANTS

log = logging.getLogger("aquadome.dashboard.training")

_METRIC_COLUMNS = {
    "train/loss": "train_loss",
    "val/loss": "val_loss",
    "val/mAP_50": "map50",
    "val/mAP_50_95": "map50_95",
    "val/ema_mAP_50": "ema_map50",
    "val/ema_mAP_50_95": "ema_map50_95",
    "val/F1": "f1",
    "val/precision": "precision",
    "val/recall": "recall",
}


class TrainingError(Exception):
    pass


def backends() -> dict[str, dict[str, Any]]:
    have = importlib.util.find_spec("rfdetr") is not None
    lightning = importlib.util.find_spec("pytorch_lightning") is not None
    reason = None
    if not have:
        reason = "Install on the training machine: pip install 'rfdetr[train,loggers]' (Apache-2.0)"
    elif not lightning:
        reason = "RF-DETR training extras missing: pip install 'rfdetr[train,loggers]'"
    return {
        "rfdetr": {"available": have and lightning, "reason": reason, "label": "RF-DETR fine-tune"},
        "dry-run": {"available": True, "reason": None, "label": "Dry run (validate dataset only)"},
    }


def create_run(
    db: Session,
    user: User,
    name: str,
    dataset: Dataset,
    base: ModelVersion,
    backend: str,
    hyper: dict[str, Any],
) -> TrainingRun:
    if backend not in backends() or not backends()[backend]["available"]:
        raise TrainingError(
            backends().get(backend, {}).get("reason") or f"Backend '{backend}' is unavailable"
        )
    if backend == "rfdetr":
        if base.family != "rfdetr" or base.variant not in PERMITTED_RFDETR_VARIANTS:
            raise TrainingError(
                "Fine-tuning supports Apache-2.0 RF-DETR bases only (nano, small, medium, large)"
            )
        try:
            registry.assert_usable(base)
        except (registry.ModelBlockedError, registry.ModelUnavailableError) as exc:
            raise TrainingError(str(exc)) from exc
    busy = db.scalar(
        select(TrainingRun.id).where(TrainingRun.status.in_(("queued", "running"))).limit(1)
    )
    if busy:
        raise TrainingError(
            "Another training run is in progress. Wait for it to finish or cancel it."
        )
    run = TrainingRun(
        id=new_id(),
        name=name,
        dataset_id=dataset.id,
        base_model_id=base.id,
        backend=backend,
        hyperparams=hyper,
        status="queued",
        created_by=user.id,
    )
    run.output_dir = str(
        (get_settings().training_dir / "runs" / run.id).relative_to(get_settings().data_dir)
    )
    db.add(run)
    db.flush()
    return run


class TrainingManager:
    def __init__(self) -> None:
        self._procs: dict[str, subprocess.Popen[bytes]] = {}
        self._lock = threading.Lock()
        self._cancelled: set[str] = set()

    # ----------------------------------------------------------------- launch
    def start(self, run_id: str) -> None:
        settings = get_settings()
        with session_scope() as db:
            run = db.get(TrainingRun, run_id)
            assert run is not None
            base = db.get(ModelVersion, run.base_model_id)
            ds = run.dataset
            out = settings.data_dir / run.output_dir
            out.mkdir(parents=True, exist_ok=True)
            weights = None
            if base and base.weights_path:
                weights = str(settings.data_dir / base.weights_path)
            spec = {
                "backend": run.backend,
                "dataset_dir": str(dataset_root(ds)),
                "output_dir": str(out),
                "base": {"variant": base.variant if base else "small", "weights_path": weights},
                "epochs": run.hyperparams["epochs"],
                "batch_size": run.hyperparams["batch_size"],
                "grad_accum_steps": run.hyperparams["grad_accum_steps"],
                "lr": run.hyperparams["lr"],
            }
            spec_path = out / "spec.json"
            spec_path.write_text(json.dumps(spec))
            log_file = open(out / "train.log", "wb")  # noqa: SIM115 - handed to the subprocess
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "aquadome.dashboard.training.runner",
                    "--spec",
                    str(spec_path),
                ],
                stdout=log_file,
                stderr=subprocess.STDOUT,
                cwd=str(out),
                start_new_session=True,
                env={**os.environ, "PYTHONUNBUFFERED": "1"},
            )
            run.status, run.started_at, run.pid = "running", utcnow(), proc.pid
        with self._lock:
            self._procs[run_id] = proc
        threading.Thread(
            target=self._monitor, args=(run_id, proc), name=f"aq-train-{run_id[:6]}", daemon=True
        ).start()

    def cancel(self, run_id: str) -> bool:
        with self._lock:
            proc = self._procs.get(run_id)
            if proc is None:
                return False
            self._cancelled.add(run_id)
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGTERM)
        return True

    def shutdown(self) -> None:
        with self._lock:
            procs = list(self._procs.items())
        for run_id, _proc in procs:
            self.cancel(run_id)

    # ----------------------------------------------------------------- monitoring
    def _monitor(self, run_id: str, proc: subprocess.Popen[bytes]) -> None:
        out = None
        try:
            with session_scope() as db:
                run = db.get(TrainingRun, run_id)
                out = get_settings().data_dir / run.output_dir  # type: ignore[union-attr]
                epochs = run.hyperparams["epochs"]  # type: ignore[union-attr]
            while proc.poll() is None:
                self._sync(run_id, out, epochs)
                time.sleep(3.0)
                with self._lock:
                    if run_id in self._cancelled:
                        try:
                            proc.wait(timeout=15)
                        except subprocess.TimeoutExpired:
                            os.killpg(proc.pid, signal.SIGKILL)
            self._sync(run_id, out, epochs)
            self._finalize(run_id, out, proc.returncode)
        except Exception:  # noqa: BLE001
            log.exception("training monitor for %s crashed", run_id)
            with session_scope() as db:
                run = db.get(TrainingRun, run_id)
                if run and run.status == "running":
                    run.status, run.error, run.finished_at = (
                        "failed",
                        "Monitor error; see server log",
                        utcnow(),
                    )
        finally:
            with self._lock:
                self._procs.pop(run_id, None)
                self._cancelled.discard(run_id)

    def _sync(self, run_id: str, out: Path, epochs: int) -> None:
        history = read_metrics_csv(out / "metrics.csv")
        tail = _tail(out / "train.log")
        with session_scope() as db:
            run = db.get(TrainingRun, run_id)
            if run is None:
                return
            run.metrics_history = history[-500:]
            run.log_tail = tail
            if history:
                run.progress = min(0.99, (history[-1]["epoch"] + 1) / max(epochs, 1))

    def _finalize(self, run_id: str, out: Path, returncode: int | None) -> None:
        status: dict[str, Any] = {}
        sp = out / "status.json"
        if sp.exists():
            try:
                status = json.loads(sp.read_text())
            except json.JSONDecodeError:
                status = {}
        with session_scope() as db:
            run = db.get(TrainingRun, run_id)
            if run is None:
                return
            run.finished_at = utcnow()
            with self._lock:
                cancelled = run_id in self._cancelled
            if cancelled:
                run.status = "canceled"
                return
            if returncode != 0 or not status.get("ok"):
                run.status = "failed"
                run.error = status.get("error") or f"Training process exited with code {returncode}"
                return
            run.status, run.progress = "completed", 1.0
            if status.get("dry_run"):
                run.log_tail = (run.log_tail or "") + "\n" + json.dumps(status.get("report", {}))
                return
            model = self._register_model(db, run, out, status)
            run.result_model_id = model.id

    @staticmethod
    def _register_model(
        db: Session, run: TrainingRun, out: Path, status: dict[str, Any]
    ) -> ModelVersion:
        settings = get_settings()
        base = db.get(ModelVersion, run.base_model_id)
        ds = run.dataset
        src = out / status["weights"]
        model_id = f"aqd-{base.variant if base else 'rfdetr'}-{utcnow():%Y%m%d}-{run.id[:4]}"
        dest_rel = Path("weights") / f"{model_id}.pth"
        settings.weights_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, settings.data_dir / dest_rel)
        h = hashlib.sha256()
        with open(settings.data_dir / dest_rel, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        best = best_epoch(run.metrics_history)
        metrics: dict[str, Any] = {
            "epochs": len(run.metrics_history),
            "evaluation": (
                f"RF-DETR validation split of dataset '{ds.name}' "
                f"({ds.stats['images']['valid']} frames from AquaDome human-reviewed data); "
                "not a live-accuracy guarantee"
            ),
        }
        if best:
            metrics.update(
                {
                    k: best.get(k)
                    for k in ("map50", "map50_95", "precision", "recall", "f1")
                    if best.get(k) is not None
                }
            )
            metrics["best_epoch"] = best["epoch"]
        metrics["train_images"], metrics["val_images"] = (
            ds.stats["images"]["train"],
            ds.stats["images"]["valid"],
        )
        class_names = status.get("class_names") or ds.classes
        model = ModelVersion(
            id=model_id,
            display_name=f"{run.name} ({base.variant if base else 'rfdetr'})",
            family="rfdetr",
            variant=base.variant if base else "small",
            description=f"Fine-tuned from {base.display_name if base else 'RF-DETR'} on dataset '{ds.name}'.",
            license_spdx="Apache-2.0",
            license_status="permitted",
            role="candidate",
            enabled=True,
            classes=list(class_names),
            class_map={c: c for c in class_names if c in registry.ONTOLOGY_CLASSES},
            weights_path=dest_rel.as_posix(),
            version_hash=h.hexdigest()[:16],
            metrics=metrics,
            parent_id=run.base_model_id,
            training_run_id=run.id,
            trained_on=utcnow(),
            created_by=run.created_by,
        )
        db.add(model)
        return model


def read_metrics_csv(path: Path) -> list[dict[str, Any]]:
    """Fold PyTorch Lightning's sparse per-step CSV rows into one record per epoch."""
    if not path.is_file():
        return []
    by_epoch: dict[int, dict[str, Any]] = {}
    try:
        with open(path, newline="") as f:
            for row in csv.DictReader(f):
                try:
                    epoch = int(float(row.get("epoch") or ""))
                except ValueError:
                    continue
                rec = by_epoch.setdefault(epoch, {"epoch": epoch})
                for col, key in _METRIC_COLUMNS.items():
                    val = row.get(col)
                    if val not in (None, ""):
                        with contextlib.suppress(ValueError):
                            rec[key] = round(float(val), 5)
    except OSError:
        return []
    return [by_epoch[e] for e in sorted(by_epoch)]


def best_epoch(history: list[dict[str, Any]]) -> dict[str, Any] | None:
    def score(r: dict[str, Any]) -> float:
        return float(max(r.get("ema_map50_95", -1.0), r.get("map50_95", -1.0)))

    scored = [r for r in history if score(r) >= 0]
    if not scored:
        return None
    top: dict[str, Any] = max(scored, key=score)
    best: dict[str, Any] = dict(top)
    if best.get("ema_map50_95", -1.0) > best.get("map50_95", -1.0):
        for k in ("map50", "map50_95"):  # prefer EMA numbers when EMA was the better checkpoint
            if f"ema_{k}" in best:
                best[k] = best[f"ema_{k}"]
    return best


def _tail(path: Path, n: int = 4000) -> str:
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - n))
            return f.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def recover_interrupted_runs(db: Session) -> int:
    rows = db.scalars(
        select(TrainingRun).where(TrainingRun.status.in_(("queued", "running")))
    ).all()
    for r in rows:
        r.status, r.error, r.finished_at = "failed", "Interrupted by server restart", utcnow()
    if rows:
        db.commit()
    return len(rows)


manager = TrainingManager()
