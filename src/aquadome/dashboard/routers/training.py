"""Active-learning loop: reviewed frames -> dataset -> training run -> candidate model."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select

from ..core.audit import audit
from ..core.guards import assert_no_cji
from ..core.orm import Dataset, DetectionJob, FrameReview, ModelVersion, TrainingRun, User
from ..core.security import DbSession, Perm, require
from ..schemas import DatasetCreate, TrainingCreate
from ..serializers import iso
from ..services import datasets as ds_service
from ..services import training as tr_service

router = APIRouter(prefix="/training", tags=["training"])
Trainer = Depends(require(Perm.TRAIN))


def dataset_dict(d: Dataset) -> dict[str, Any]:
    return {
        "id": d.id,
        "name": d.name,
        "tenant_scope": d.tenant_scope,
        "classes": d.classes,
        "stats": d.stats,
        "created_at": iso(d.created_at),
    }


def run_dict(r: TrainingRun, full: bool = False) -> dict[str, Any]:
    out = {
        "id": r.id,
        "name": r.name,
        "status": r.status,
        "progress": round(r.progress or 0.0, 3),
        "backend": r.backend,
        "base_model_id": r.base_model_id,
        "dataset_id": r.dataset_id,
        "dataset_name": r.dataset.name if r.dataset else None,
        "hyperparams": r.hyperparams,
        "error": r.error,
        "result_model_id": r.result_model_id,
        "created_at": iso(r.created_at),
        "started_at": iso(r.started_at),
        "finished_at": iso(r.finished_at),
        "epochs_done": len(r.metrics_history or []),
    }
    if full:
        out["metrics_history"] = r.metrics_history or []
        out["log_tail"] = r.log_tail or ""
    return out


@router.get("/overview")
def overview(db: DbSession, user: User = Trainer) -> dict[str, Any]:
    reviewed = db.execute(
        select(DetectionJob.tenant_id, func.count(FrameReview.id))
        .join(DetectionJob, DetectionJob.id == FrameReview.job_id)
        .where(DetectionJob.is_demo.is_(False))
        .group_by(DetectionJob.tenant_id)
    ).all()
    return {
        "backends": tr_service.backends(),
        "reviewed_frames": {t: n for t, n in reviewed},
        "reviewed_total": sum(n for _, n in reviewed),
        "datasets": db.scalar(select(func.count()).select_from(Dataset)) or 0,
        "runs": db.scalar(select(func.count()).select_from(TrainingRun)) or 0,
        "recommended_min_frames": 300,
        "bases": [
            {"id": m.id, "name": m.display_name}
            for m in db.scalars(
                select(ModelVersion)
                .where(
                    ModelVersion.family == "rfdetr",
                    ModelVersion.license_status == "permitted",
                    ModelVersion.enabled.is_(True),
                )
                .order_by(ModelVersion.created_at, ModelVersion.id)
            )
        ],
    }


@router.get("/datasets")
def list_datasets(db: DbSession, user: User = Trainer) -> dict[str, Any]:
    rows = db.scalars(select(Dataset).order_by(Dataset.created_at.desc())).all()
    return {"items": [dataset_dict(d) for d in rows]}


@router.post("/datasets", status_code=201)
def create_dataset(
    body: DatasetCreate, request: Request, db: DbSession, user: User = Trainer
) -> dict[str, Any]:
    assert_no_cji(name=body.name)
    try:
        ds = ds_service.build_dataset(
            db, user, body.name.strip(), body.tenant_scope, body.min_frames
        )
    except ds_service.DatasetError as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from exc
    audit(db, user, "dataset.created", "dataset", ds.id, {"images": ds.stats["images"]}, request)
    db.commit()
    return {"dataset": dataset_dict(ds)}


@router.get("/runs")
def list_runs(db: DbSession, user: User = Trainer) -> dict[str, Any]:
    rows = db.scalars(select(TrainingRun).order_by(TrainingRun.created_at.desc())).unique().all()
    return {"items": [run_dict(r) for r in rows]}


@router.get("/runs/{run_id}")
def get_run(run_id: str, db: DbSession, user: User = Trainer) -> dict[str, Any]:
    run = db.get(TrainingRun, run_id)
    if run is None:
        raise HTTPException(404, "Training run not found")
    return {"run": run_dict(run, full=True)}


@router.post("/runs", status_code=201)
def create_run(
    body: TrainingCreate, request: Request, db: DbSession, user: User = Trainer
) -> dict[str, Any]:
    assert_no_cji(name=body.name)
    ds = db.get(Dataset, body.dataset_id)
    base = db.get(ModelVersion, body.base_model_id)
    if ds is None or base is None:
        raise HTTPException(404, "Dataset or base model not found")
    hyper = {
        "epochs": body.epochs,
        "batch_size": body.batch_size,
        "grad_accum_steps": body.grad_accum_steps,
        "lr": body.lr,
    }
    try:
        run = tr_service.create_run(db, user, body.name.strip(), ds, base, body.backend, hyper)
    except tr_service.TrainingError as exc:
        raise HTTPException(409, str(exc)) from exc
    audit(
        db,
        user,
        "training.started",
        "training_run",
        run.id,
        {"backend": body.backend, "base": base.id, **hyper},
        request,
    )
    db.commit()
    tr_service.manager.start(run.id)
    db.refresh(run)
    return {"run": run_dict(run)}


@router.post("/runs/{run_id}/cancel")
def cancel_run(
    run_id: str, request: Request, db: DbSession, user: User = Trainer
) -> dict[str, Any]:
    run = db.get(TrainingRun, run_id)
    if run is None:
        raise HTTPException(404, "Training run not found")
    if run.status not in ("queued", "running"):
        raise HTTPException(409, f"Run is already {run.status}")
    if not tr_service.manager.cancel(run.id):
        raise HTTPException(409, "Run is not active in this server process")
    audit(db, user, "training.cancel_requested", "training_run", run.id, {}, request)
    db.commit()
    return {"ok": True}
