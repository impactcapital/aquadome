"""Convert ORM rows to API dictionaries (single place that decides what each role may see)."""

from __future__ import annotations

from typing import Any

from .core.orm import DetectionJob, Feed, MediaAsset, ModelVersion, User
from .core.security import ROLE_LABELS, Perm, Role, has_perm, permissions_for, scope_for


def iso(dt: Any) -> str | None:
    return dt.isoformat() if dt else None


def user_dict(u: User, detail: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": u.id,
        "username": u.username,
        "display_name": u.display_name or u.username,
        "email": u.email,
        "role": u.role,
        "role_label": ROLE_LABELS.get(Role(u.role), u.role),
        "tenant_id": u.tenant_id,
        "organization": u.organization,
        "is_active": u.is_active,
        "created_at": iso(u.created_at),
        "last_login_at": iso(u.last_login_at),
    }
    if detail:
        s = scope_for(u)
        out["permissions"] = sorted(p.value for p in permissions_for(u.role))
        out["scope"] = {"all_tenants": s.all_tenants, "own_records_only": s.owner_id is not None}
        out["must_change_password"] = u.must_change_password
    return out


def media_dict(m: MediaAsset) -> dict[str, Any]:
    return {
        "id": m.id,
        "kind": m.kind,
        "original_name": m.original_name,
        "mime": m.mime,
        "size_bytes": m.size_bytes,
        "sha256": m.sha256,
        "width": m.width,
        "height": m.height,
        "fps": m.fps,
        "frame_count": m.frame_count,
        "duration_s": m.duration_s,
        "capture_device_id": m.capture_device_id,
        "pilot_cert_id": m.pilot_cert_id,
        "hardware_tier": m.hardware_tier,
        "captured_at": iso(m.captured_at),
        "device_clock_start": m.device_clock_start,
        "telemetry_sha256": m.telemetry_sha256,
        "telemetry_frames": m.telemetry_frames,
        "altitude_m": m.altitude_m,
        "notes": m.notes,
        "created_at": iso(m.created_at),
        "expires_at": iso(m.expires_at),
        "legal_hold": m.legal_hold,
        "purged": m.purged_at is not None,
        "source": m.source,
    }


def job_dict(j: DetectionJob, with_media: bool = True) -> dict[str, Any]:
    out = {
        "id": j.id,
        "code": j.code,
        "status": j.status,
        "progress": round(j.progress or 0.0, 3),
        "error": j.error,
        "tenant_id": j.tenant_id,
        "source": j.source,
        "is_demo": j.is_demo,
        "model_id": j.model_id,
        "model_name": j.model.display_name if j.model else j.model_id,
        "params": j.params,
        "summary": j.summary or {},
        "submitted_by": j.owner.username if j.owner else None,
        "created_at": iso(j.created_at),
        "started_at": iso(j.started_at),
        "finished_at": iso(j.finished_at),
    }
    if with_media and j.media:
        out["media"] = media_dict(j.media)
    return out


def model_dict(m: ModelVersion, viewer: User) -> dict[str, Any]:
    out = {
        "id": m.id,
        "display_name": m.display_name,
        "family": m.family,
        "variant": m.variant,
        "description": m.description,
        "license_spdx": m.license_spdx,
        "license_status": m.license_status,
        "license_note": m.license_note,
        "role": m.role,
        "is_demo": m.is_demo,
        "enabled": m.enabled,
        "classes": m.classes,
        "metrics": m.metrics,
        "version_hash": m.version_hash,
        "trained_on": iso(m.trained_on),
        "created_at": iso(m.created_at),
        "parent_id": m.parent_id,
        "training_run_id": m.training_run_id,
        "uses_nms": m.family not in ("rfdetr", "rtdetr", "demo"),
        "usable": m.license_status != "blocked" and m.enabled,
    }
    if has_perm(viewer, Perm.MODELS_MANAGE):
        out["has_weights"] = bool(m.weights_path)  # path itself is never serialized
    return out


def feed_dict(f: Feed) -> dict[str, Any]:
    # Source URLs can embed credentials (rtsp://user:pass@host); mask them for display.
    return {
        "id": f.id,
        "tenant_id": f.tenant_id,
        "name": f.name,
        "kind": f.kind,
        "source": mask_source(f.source),
        "model_id": f.model_id,
        "params": f.params,
        "last_error": f.last_error,
        "created_at": iso(f.created_at),
    }


def mask_source(src: str) -> str:
    if "://" not in src:
        return src
    scheme, rest = src.split("://", 1)
    if "@" in rest.split("/", 1)[0]:
        rest = "***@" + rest.split("@", 1)[1]
    return f"{scheme}://{rest}"
