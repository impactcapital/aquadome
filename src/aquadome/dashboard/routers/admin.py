"""Admin console: overview, audit log, diagnostics, retention, tenants, resources."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import func, select

from ..core.audit import audit
from ..core.orm import (
    AuditEvent,
    Detection,
    DetectionJob,
    Feed,
    FrameReview,
    MediaAsset,
    ModelVersion,
    User,
    utcnow,
)
from ..core.security import DbSession, Perm, require, scope_for, scoped
from ..serializers import iso, job_dict
from ..services import diagnostics, resources, storage

router = APIRouter(tags=["admin"])
_Reader = Depends(require(Perm.RECORDS_READ))
_AuditReader = Depends(require(Perm.AUDIT))
_SystemAdmin = Depends(require(Perm.SYSTEM))
_UserAdmin = Depends(require(Perm.USERS))
_ResourceReader = Depends(require(Perm.RESOURCES))


@router.get("/overview")
def overview(
    db: DbSession,
    user: User = _Reader,
    days: int = Query(default=7, ge=1, le=90),
) -> dict[str, Any]:
    """Role-scoped dashboard numbers (admin: everything; client/partner: their own scope)."""
    now = utcnow()
    start = (now - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    base = scoped(select(DetectionJob), DetectionJob, user)
    in_range = base.where(DetectionJob.created_at >= start)

    sub = in_range.order_by(None).subquery()
    by_day = {
        str(k): v
        for k, v in db.execute(
            select(func.date(sub.c.created_at), func.count()).group_by(func.date(sub.c.created_at))
        ).all()
    }
    trend = []
    for i in range(days):
        d = (start + timedelta(days=i)).date().isoformat()
        trend.append({"date": d, "count": int(by_day.get(d, 0))})

    rows = db.scalars(in_range.order_by(DetectionJob.created_at.desc())).unique().all()
    kinds: dict[str, int] = {"image": 0, "video": 0, "feed": 0}
    status: dict[str, int] = {"completed": 0, "processing": 0, "failed": 0, "canceled": 0}
    objects = 0
    for j in rows:
        kinds["feed" if j.source == "feed" else j.media.kind] += 1
        key = "processing" if j.status == "queued" else j.status
        status[key] = status.get(key, 0) + 1
        if j.status == "completed":
            objects += int((j.summary or {}).get("objects") or 0)

    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    today = sum(1 for j in rows if j.created_at >= today_start)
    models = db.scalars(select(ModelVersion)).all()
    usable = [
        m
        for m in models
        if m.license_status != "blocked" and m.enabled and not (m.is_demo and not _demo_ok())
    ]
    out: dict[str, Any] = {
        "range": {"days": days, "from": start.date().isoformat(), "to": now.date().isoformat()},
        "cards": {
            "tasks": len(rows),
            "today": today,
            "objects": objects,
            "models_available": f"{len(usable)}/{len(models)}",
        },
        "trend": trend,
        "input_types": kinds,
        "status": status,
        "latest": [job_dict(j) for j in rows[:8]],
        "scope": "all" if scope_for(user).all_tenants else user.tenant_id,
    }
    if user.role == "admin":
        users = db.scalars(select(User)).all()
        out["cards"]["users"] = {"total": len(users), "active": sum(u.is_active for u in users)}
        out["cards"]["reviewed_frames"] = (
            db.scalar(select(func.count()).select_from(FrameReview)) or 0
        )
    return out


def _demo_ok() -> bool:
    from ..settings import get_settings

    return bool(get_settings().allow_demo_detector)


@router.get("/admin/audit")
def audit_log(
    db: DbSession,
    admin: User = _AuditReader,
    action: str | None = None,
    actor: str | None = None,
    limit: int = Query(default=50, le=500),
    offset: int = 0,
) -> dict[str, Any]:
    stmt = select(AuditEvent)
    if action:
        stmt = stmt.where(AuditEvent.action.like(f"{action}%"))
    if actor:
        stmt = stmt.where(AuditEvent.actor_name == actor)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(stmt.order_by(AuditEvent.id.desc()).limit(limit).offset(offset)).all()
    return {
        "total": total,
        "items": [
            {
                "id": e.id,
                "ts": iso(e.ts),
                "actor": e.actor_name,
                "action": e.action,
                "target_type": e.target_type,
                "target_id": e.target_id,
                "detail": e.detail,
                "ip": e.ip,
            }
            for e in rows
        ],
    }


@router.get("/admin/diagnostics")
def get_diagnostics(
    db: DbSession, admin: User = _SystemAdmin, deep: bool = False
) -> dict[str, Any]:
    info = diagnostics.collect(deep=deep)
    info["counts"] = {
        "records": db.scalar(select(func.count()).select_from(DetectionJob)) or 0,
        "detections": db.scalar(select(func.count()).select_from(Detection)) or 0,
        "media": db.scalar(select(func.count()).select_from(MediaAsset)) or 0,
        "media_bytes": int(
            db.scalar(
                select(func.coalesce(func.sum(MediaAsset.size_bytes), 0)).where(
                    MediaAsset.purged_at.is_(None)
                )
            )
            or 0
        ),
        "feeds": db.scalar(select(func.count()).select_from(Feed)) or 0,
        "unfinished_jobs": db.scalar(
            select(func.count())
            .select_from(DetectionJob)
            .where(DetectionJob.status.in_(("queued", "processing")))
        )
        or 0,
    }
    return info


@router.post("/admin/retention/purge")
def purge(request: Request, db: DbSession, admin: User = _SystemAdmin) -> dict[str, Any]:
    n = storage.purge_expired(db)
    audit(db, admin, "retention.purge", "media", "", {"purged": n}, request)
    db.commit()
    return {"purged": n}


class LegalHold(BaseModel):
    legal_hold: bool


@router.patch("/admin/media/{media_id}/legal-hold")
def set_legal_hold(
    media_id: str,
    body: LegalHold,
    request: Request,
    db: DbSession,
    admin: User = _SystemAdmin,
) -> dict[str, Any]:
    media = db.get(MediaAsset, media_id)
    if media is None:
        raise HTTPException(404, "Media not found")
    if media.purged_at:
        raise HTTPException(409, "Media was already purged")
    media.legal_hold = body.legal_hold
    audit(
        db,
        admin,
        "media.legal_hold",
        "media",
        media.id,
        {"legal_hold": body.legal_hold, "sha256": media.sha256},
        request,
    )
    db.commit()
    return {"ok": True, "legal_hold": media.legal_hold}


@router.get("/admin/tenants")
def tenants(db: DbSession, admin: User = _UserAdmin) -> dict[str, Any]:
    names = set(db.scalars(select(User.tenant_id).distinct())) | set(
        db.scalars(select(MediaAsset.tenant_id).distinct())
    )
    return {"items": sorted(names)}


@router.get("/resources")
def get_resources(user: User = _ResourceReader) -> dict[str, Any]:
    return {
        "items": resources.resources_for(user.role),
        "integrations": resources.integration_status() if user.role in ("admin", "analyst") else [],
    }
