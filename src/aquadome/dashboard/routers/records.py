"""Detection records: upload, list, inspect, review, export."""

from __future__ import annotations

import csv
import io
import json
from collections import Counter, defaultdict
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import cv2
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from sqlalchemy import delete, func, or_, select

from ..core.audit import audit
from ..core.guards import assert_no_cji, mime_for_ext, safe_display_name, validate_tenant_slug
from ..core.orm import (
    Annotation,
    Detection,
    DetectionJob,
    FrameReview,
    MediaAsset,
    ModelVersion,
    User,
    new_id,
    utcnow,
)
from ..core.security import (
    DbSession,
    Perm,
    can_access,
    require,
    scope_for,
    scoped,
)
from ..schemas import FrameAnnotations, RerunRequest
from ..serializers import job_dict
from ..services import inference, registry, storage
from ..services.telemetry import TelemetryError, parse_srt
from ..settings import get_settings

router = APIRouter(prefix="/records", tags=["records"])

UploaderPerm = Depends(require(Perm.UPLOAD, Perm.DETECT))
ReviewerPerm = Depends(require(Perm.REVIEW))
ReaderPerm = Depends(require(Perm.RECORDS_READ))  # every role may read; scope does the filtering


# ----------------------------------------------------------------------- helpers
def get_job(db: DbSession, user: User, job_id: str) -> DetectionJob:
    job = db.get(DetectionJob, job_id)
    # 404 (not 403) so records outside the caller's scope are indistinguishable from missing ones
    if job is None or not can_access(user, job.tenant_id, job.owner_id):
        raise HTTPException(404, "Record not found")
    return job


def _model_or_error(db: DbSession, model_id: str | None) -> ModelVersion:
    try:
        model = db.get(ModelVersion, model_id) if model_id else registry.resolve_default_model(db)
        if model is None:
            raise HTTPException(404, f"Unknown model '{model_id}'")
        registry.assert_usable(model)
        registry.preflight(model)
        return model
    except registry.ModelBlockedError as exc:
        raise HTTPException(403, str(exc)) from exc
    except registry.ModelUnavailableError as exc:
        raise HTTPException(503, str(exc)) from exc


def _parse_captured_at(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(422, "captured_at must be ISO-8601 with a timezone") from exc
    if dt.tzinfo is None:
        raise HTTPException(
            422, "captured_at must include a timezone offset (e.g. 2026-12-07T14:03:00-05:00)"
        )
    return dt.astimezone(UTC)


# ----------------------------------------------------------------------- create
@router.post("", status_code=201)
def create_record(
    request: Request,
    db: DbSession,
    user: User = UploaderPerm,
    file: UploadFile = File(...),
    telemetry: UploadFile | None = File(default=None),
    model_id: str | None = Form(default=None),
    confidence: float | None = Form(default=None),
    iou: float | None = Form(default=None),
    imgsz: int | None = Form(default=None),
    video_stride: int | None = Form(default=None),
    tiling: str | None = Form(default=None),
    tenant_id: str | None = Form(default=None),
    notes: str = Form(default="", max_length=1000),
    capture_device_id: str | None = Form(default=None, max_length=128),
    pilot_cert_id: str | None = Form(default=None, max_length=64),
    hardware_tier: str = Form(default="commercial"),
    captured_at: str | None = Form(default=None),
) -> dict[str, Any]:
    """Upload an image or video (optionally with a DJI .SRT sidecar) and queue detection."""
    settings = get_settings()
    scope = scope_for(user)
    tenant = user.tenant_id
    if tenant_id and tenant_id.strip():
        requested = validate_tenant_slug(tenant_id)
        if not scope.all_tenants and requested != user.tenant_id:
            raise HTTPException(403, "You can only upload into your own tenant")
        tenant = requested
    if hardware_tier not in ("commercial", "blue_uas"):
        raise HTTPException(422, "hardware_tier must be 'commercial' or 'blue_uas'")
    display_name = safe_display_name(file.filename)
    assert_no_cji(
        notes=notes,
        capture_device_id=capture_device_id,
        pilot_cert_id=pilot_cert_id,
        filename=display_name,
    )
    captured = _parse_captured_at(captured_at)
    model = _model_or_error(db, model_id)
    params = inference.normalize_params(
        {
            "confidence": confidence,
            "iou": iou,
            "imgsz": imgsz,
            "video_stride": video_stride,
            "tiling": tiling or "auto",
        },
        registry.get_inference_defaults(db),
    )

    stored = storage.stream_to_disk(file)
    try:
        probe = storage.probe_media(stored.path, stored.kind)
        track = None
        tele_bytes = None
        if telemetry is not None and telemetry.filename:
            if Path(telemetry.filename).suffix.lower() != ".srt":
                raise HTTPException(415, "Telemetry sidecar must be a DJI-style .SRT file")
            tele_bytes = telemetry.file.read(20 * 1024 * 1024 + 1)
            if len(tele_bytes) > 20 * 1024 * 1024:
                raise HTTPException(413, "Telemetry file too large")
            tmp_srt = settings.media_dir / f".incoming-{new_id()}.srt"
            tmp_srt.write_bytes(tele_bytes)
            try:
                track = parse_srt(tmp_srt)
            except TelemetryError as exc:
                raise HTTPException(422, str(exc)) from exc
            finally:
                tmp_srt.unlink(missing_ok=True)
    except BaseException:
        stored.path.unlink(missing_ok=True)
        raise

    media_id = new_id()
    rel = storage.finalize_upload(stored, tenant, media_id)
    tele_rel = None
    if track is not None and tele_bytes is not None:
        tele_rel = str(Path(rel).with_suffix(".srt").as_posix())
        (settings.media_dir / tele_rel).write_bytes(tele_bytes)
    media = MediaAsset(
        id=media_id,
        tenant_id=tenant,
        owner_id=user.id,
        kind=stored.kind,
        original_name=display_name,
        stored_path=rel,
        mime=mime_for_ext(stored.ext),
        size_bytes=stored.size,
        sha256=stored.sha256,
        width=probe.width,
        height=probe.height,
        fps=probe.fps,
        frame_count=probe.frame_count,
        duration_s=probe.duration_s,
        capture_device_id=capture_device_id,
        pilot_cert_id=pilot_cert_id,
        hardware_tier=hardware_tier,
        captured_at=captured,
        notes=notes,
        telemetry_sha256=track.sha256 if track else None,
        telemetry_path=tele_rel,
        telemetry_frames=len(track) if track else None,
        altitude_m=track.median_altitude_m if track else None,
        device_clock_start=track.device_clock_start if track else None,
        expires_at=storage.retention_deadline(),
    )
    db.add(media)
    db.flush()
    job = inference.create_job(db, media, user, model, params)
    audit(
        db,
        user,
        "record.created",
        "record",
        job.code,
        {"media_sha256": media.sha256, "model": model.id, "kind": media.kind, "tenant": tenant},
        request,
    )
    db.commit()
    inference.runner.submit(job.id)
    return {"record": job_dict(job)}


# ----------------------------------------------------------------------- list / detail
def _filtered(stmt, user: User, q, status, kind, model_id, tenant_id, owner, date_from, date_to):  # type: ignore[no-untyped-def]
    stmt = scoped(stmt, DetectionJob, user)
    if q:
        like = f"%{q.lower()}%"
        stmt = stmt.join(MediaAsset, MediaAsset.id == DetectionJob.media_id).where(
            or_(
                func.lower(MediaAsset.original_name).like(like),
                func.lower(DetectionJob.code).like(like),
            )
        )
    if status:
        stmt = stmt.where(DetectionJob.status == status)
    if kind:
        stmt = stmt.where(DetectionJob.media.has(MediaAsset.kind == kind))
    if model_id:
        stmt = stmt.where(DetectionJob.model_id == model_id)
    if tenant_id and scope_for(user).all_tenants:
        stmt = stmt.where(DetectionJob.tenant_id == tenant_id)
    if owner and scope_for(user).all_tenants:
        stmt = stmt.where(DetectionJob.owner.has(User.username == owner))
    for bound, op in ((date_from, "ge"), (date_to, "le")):
        if bound:
            try:
                d = datetime.fromisoformat(bound).replace(tzinfo=UTC)
            except ValueError as exc:
                raise HTTPException(422, "Dates must be ISO-8601 (YYYY-MM-DD)") from exc
            if op == "le" and len(bound) <= 10:
                d = d.replace(hour=23, minute=59, second=59)
            stmt = stmt.where(
                DetectionJob.created_at >= d if op == "ge" else DetectionJob.created_at <= d
            )
    return stmt


@router.get("")
def list_records(
    db: DbSession,
    user: User = ReaderPerm,
    q: str | None = None,
    status: str | None = None,
    kind: str | None = None,
    model_id: str | None = None,
    tenant_id: str | None = None,
    owner: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = Query(default=25, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    base = _filtered(
        select(DetectionJob), user, q, status, kind, model_id, tenant_id, owner, date_from, date_to
    )
    total = db.scalar(select(func.count()).select_from(base.order_by(None).subquery())) or 0
    rows = (
        db.scalars(base.order_by(DetectionJob.created_at.desc()).limit(limit).offset(offset))
        .unique()
        .all()
    )
    # status counts follow the current filters except the status filter itself
    cbase = _filtered(
        select(DetectionJob.status, func.count()),
        user,
        q,
        None,
        kind,
        model_id,
        tenant_id,
        owner,
        date_from,
        date_to,
    ).group_by(DetectionJob.status)
    counts = {s: n for s, n in db.execute(cbase).all()}
    return {
        "items": [job_dict(j) for j in rows],
        "total": total,
        "limit": limit,
        "offset": offset,
        "counts": {
            "tasks": sum(counts.values()),
            "completed": counts.get("completed", 0),
            "processing": counts.get("processing", 0) + counts.get("queued", 0),
            "failed": counts.get("failed", 0),
            "canceled": counts.get("canceled", 0),
        },
    }


@router.get("/{job_id}")
def get_record(job_id: str, db: DbSession, user: User = ReaderPerm) -> dict[str, Any]:
    job = get_job(db, user, job_id)
    reviewed = (
        db.scalar(select(func.count()).select_from(FrameReview).where(FrameReview.job_id == job.id))
        or 0
    )
    return {"record": job_dict(job), "reviewed_frames": reviewed}


@router.post("/{job_id}/cancel")
def cancel_record(
    job_id: str, request: Request, db: DbSession, user: User = UploaderPerm
) -> dict[str, Any]:
    job = get_job(db, user, job_id)
    if job.status not in ("queued", "processing"):
        raise HTTPException(409, f"Record is already {job.status}")
    inference.runner.cancel(job.id)
    audit(db, user, "record.cancel_requested", "record", job.code, {}, request)
    db.commit()
    return {"ok": True}


@router.post("/{job_id}/rerun", status_code=201)
def rerun_record(
    job_id: str, body: RerunRequest, request: Request, db: DbSession, user: User = UploaderPerm
) -> dict[str, Any]:
    src = get_job(db, user, job_id)
    model = _model_or_error(db, body.model_id or src.model_id)
    overrides = {k: v for k, v in body.model_dump().items() if k != "model_id" and v is not None}
    params = inference.normalize_params(
        {**src.params, **overrides}, registry.get_inference_defaults(db)
    )
    job = inference.create_job(db, src.media, user, model, params, source=src.source)
    audit(
        db, user, "record.rerun", "record", job.code, {"from": src.code, "model": model.id}, request
    )
    db.commit()
    inference.runner.submit(job.id)
    return {"record": job_dict(job)}


@router.delete("/{job_id}")
def delete_record(
    job_id: str, request: Request, db: DbSession, user: User = UploaderPerm
) -> dict[str, Any]:
    job = get_job(db, user, job_id)
    if job.status in ("queued", "processing"):
        raise HTTPException(409, "Cancel the record before deleting it")
    media = job.media
    code = job.code
    db.execute(delete(Detection).where(Detection.job_id == job.id))
    db.execute(delete(Annotation).where(Annotation.job_id == job.id))
    db.execute(delete(FrameReview).where(FrameReview.job_id == job.id))
    db.delete(job)
    db.flush()
    others = (
        db.scalar(
            select(func.count()).select_from(DetectionJob).where(DetectionJob.media_id == media.id)
        )
        or 0
    )
    removed_media = False
    if others == 0 and not media.legal_hold:
        storage.frame_reader.close(media.id)
        for rel in (media.stored_path, media.telemetry_path):
            if rel:
                (get_settings().media_dir / rel).unlink(missing_ok=True)
        db.delete(media)
        removed_media = True
    audit(db, user, "record.deleted", "record", code, {"media_removed": removed_media}, request)
    db.commit()
    return {"ok": True, "media_removed": removed_media}


# ----------------------------------------------------------------------- media access
@router.get("/{job_id}/media")
def get_media(job_id: str, db: DbSession, user: User = ReaderPerm) -> FileResponse:
    job = get_job(db, user, job_id)
    path = storage.media_abspath(job.media)
    return FileResponse(
        path,
        media_type=storage.mime_of(job.media),
        filename=job.media.original_name,
        headers={"Cache-Control": "private, max-age=600", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/{job_id}/frame/{frame_index}.jpg")
def get_frame(
    job_id: str,
    frame_index: int,
    db: DbSession,
    user: User = ReaderPerm,
    max_w: int = Query(default=1600, ge=160, le=4096),
) -> Response:
    job = get_job(db, user, job_id)
    media = job.media
    if frame_index < 0 or (media.frame_count and frame_index >= media.frame_count):
        raise HTTPException(404, "Frame index out of range")
    img = storage.read_frame(media, frame_index)
    h, w = img.shape[:2]
    if w > max_w:
        img = cv2.resize(img, (max_w, int(h * max_w / w)), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
    if not ok:
        raise HTTPException(500, "Could not encode frame")
    return Response(
        buf.tobytes(),
        media_type="image/jpeg",
        headers={
            "Cache-Control": "private, max-age=3600",
            "X-Source-Width": str(w),
            "X-Source-Height": str(h),
        },
    )


# ----------------------------------------------------------------------- detections & tracks
def _det_dict(d: Detection) -> dict[str, Any]:
    return {
        "id": d.id,
        "track_id": d.track_id,
        "class_name": d.class_name,
        "confidence": d.confidence,
        "x1": d.x1,
        "y1": d.y1,
        "x2": d.x2,
        "y2": d.y2,
    }


@router.get("/{job_id}/detections")
def get_detections(
    job_id: str,
    db: DbSession,
    user: User = ReaderPerm,
    frame_from: int | None = None,
    frame_to: int | None = None,
) -> dict[str, Any]:
    job = get_job(db, user, job_id)
    stmt = select(Detection).where(Detection.job_id == job.id)
    if frame_from is not None:
        stmt = stmt.where(Detection.frame_index >= frame_from)
    if frame_to is not None:
        stmt = stmt.where(Detection.frame_index <= frame_to)
    rows = db.scalars(stmt.order_by(Detection.frame_index, Detection.id).limit(100_000)).all()
    frames: dict[int, dict[str, Any]] = {}
    for d in rows:
        f = frames.setdefault(
            d.frame_index, {"frame_index": d.frame_index, "t_s": d.t_s, "detections": []}
        )
        f["detections"].append(_det_dict(d))
    summary = job.summary or {}
    return {
        "width": job.media.width,
        "height": job.media.height,
        "kind": job.media.kind,
        "fps": job.media.fps,
        "frames_total": summary.get("frames_total") or job.media.frame_count or 1,
        "stride": summary.get("stride", 1),
        "is_demo": job.is_demo,
        "frames": [frames[k] for k in sorted(frames)],
    }


@router.get("/{job_id}/tracks")
def get_tracks(
    job_id: str, db: DbSession, user: User = ReaderPerm, min_hits: int = Query(default=2, ge=1)
) -> dict[str, Any]:
    job = get_job(db, user, job_id)
    rows = db.scalars(
        select(Detection)
        .where(Detection.job_id == job.id, Detection.track_id.is_not(None))
        .order_by(Detection.frame_index)
    ).all()
    agg: dict[int, dict[str, Any]] = {}
    classes: dict[int, Counter[str]] = defaultdict(Counter)
    for d in rows:
        assert d.track_id is not None  # filtered by the query
        t = agg.setdefault(
            d.track_id,
            {
                "track_id": d.track_id,
                "first_frame": d.frame_index,
                "first_t_s": d.t_s,
                "hits": 0,
                "conf_sum": 0.0,
            },
        )
        t["hits"] += 1
        t["conf_sum"] += d.confidence
        t["last_frame"], t["last_t_s"] = d.frame_index, d.t_s
        classes[d.track_id][d.class_name] += 1
    tracks = []
    for tid, t in sorted(agg.items()):
        tracks.append(
            {
                "track_id": tid,
                "class_name": classes[tid].most_common(1)[0][0],
                "hits": t["hits"],
                "first_frame": t["first_frame"],
                "last_frame": t["last_frame"],
                "first_t_s": round(t["first_t_s"], 2),
                "last_t_s": round(t["last_t_s"], 2),
                "visible_s": round(t["last_t_s"] - t["first_t_s"], 2),
                "mean_confidence": round(t["conf_sum"] / t["hits"], 3),
                "confirmed": t["hits"] >= min_hits,
            }
        )
    return {"tracks": tracks, "confirmed": sum(t["confirmed"] for t in tracks)}


# ----------------------------------------------------------------------- review / annotation
@router.get("/{job_id}/review")
def get_review(
    job_id: str, db: DbSession, user: User = ReaderPerm, frame_index: int | None = None
) -> dict[str, Any]:
    job = get_job(db, user, job_id)
    reviewed = db.scalars(
        select(FrameReview.frame_index)
        .where(FrameReview.job_id == job.id)
        .order_by(FrameReview.frame_index)
    ).all()
    out: dict[str, Any] = {"reviewed_frames": list(reviewed), "classes": registry.ONTOLOGY_CLASSES}
    if frame_index is not None:
        boxes = db.scalars(
            select(Annotation).where(
                Annotation.job_id == job.id, Annotation.frame_index == frame_index
            )
        ).all()
        out["frame_index"] = frame_index
        out["is_reviewed"] = frame_index in reviewed
        out["boxes"] = [
            {
                "id": a.id,
                "class_name": a.class_name,
                "x1": a.x1,
                "y1": a.y1,
                "x2": a.x2,
                "y2": a.y2,
                "origin": a.origin,
                "detection_id": a.detection_id,
            }
            for a in boxes
        ]
    return out


@router.put("/{job_id}/frames/{frame_index}/annotations")
def save_annotations(
    job_id: str,
    frame_index: int,
    body: FrameAnnotations,
    request: Request,
    db: DbSession,
    user: User = ReviewerPerm,
) -> dict[str, Any]:
    """Replace the verified box set for one frame. Saving marks the frame as human-reviewed."""
    job = get_job(db, user, job_id)
    if job.status != "completed":
        raise HTTPException(409, "Only completed records can be reviewed")
    if job.is_demo:
        raise HTTPException(409, "Synthetic demo output cannot be used as ground truth")
    media = job.media
    total = (job.summary or {}).get("frames_total") or media.frame_count or 1
    if frame_index < 0 or frame_index >= total:
        raise HTTPException(404, "Frame index out of range")
    assert_no_cji(note=body.note)
    w, h = float(media.width or 0), float(media.height or 0)
    clean: list[Annotation] = []
    for b in body.boxes:
        if b.class_name not in registry.ONTOLOGY_CLASSES:
            raise HTTPException(
                422, f"Unknown class '{b.class_name}'. Allowed: {registry.ONTOLOGY_CLASSES}"
            )
        x1, x2 = sorted((max(0.0, min(b.x1, w)), max(0.0, min(b.x2, w))))
        y1, y2 = sorted((max(0.0, min(b.y1, h)), max(0.0, min(b.y2, h))))
        if x2 - x1 < 2 or y2 - y1 < 2:
            raise HTTPException(422, "Boxes must be at least 2x2 pixels")
        clean.append(
            Annotation(
                job_id=job.id,
                frame_index=frame_index,
                class_name=b.class_name,
                x1=x1,
                y1=y1,
                x2=x2,
                y2=y2,
                origin=b.origin,
                detection_id=b.detection_id,
            )
        )
    db.execute(
        delete(Annotation).where(Annotation.job_id == job.id, Annotation.frame_index == frame_index)
    )
    db.add_all(clean)
    review = db.scalar(
        select(FrameReview).where(
            FrameReview.job_id == job.id, FrameReview.frame_index == frame_index
        )
    )
    if review is None:
        db.add(
            FrameReview(job_id=job.id, frame_index=frame_index, reviewer_id=user.id, note=body.note)
        )
    else:
        review.reviewer_id, review.reviewed_at, review.note = user.id, utcnow(), body.note
    audit(
        db,
        user,
        "record.frame_reviewed",
        "record",
        job.code,
        {"frame": frame_index, "boxes": len(clean)},
        request,
    )
    db.commit()
    return {"ok": True, "frame_index": frame_index, "boxes": len(clean)}


@router.delete("/{job_id}/frames/{frame_index}/annotations")
def clear_review(
    job_id: str, frame_index: int, request: Request, db: DbSession, user: User = ReviewerPerm
) -> dict[str, Any]:
    job = get_job(db, user, job_id)
    db.execute(
        delete(Annotation).where(Annotation.job_id == job.id, Annotation.frame_index == frame_index)
    )
    db.execute(
        delete(FrameReview).where(
            FrameReview.job_id == job.id, FrameReview.frame_index == frame_index
        )
    )
    audit(db, user, "record.review_cleared", "record", job.code, {"frame": frame_index}, request)
    db.commit()
    return {"ok": True}


# ----------------------------------------------------------------------- export
_CSV_FIELDS = [
    "record_code",
    "frame_index",
    "t_s",
    "track_id",
    "class_name",
    "confidence",
    "x1",
    "y1",
    "x2",
    "y2",
    "sensor_lat",
    "sensor_lon",
    "sensor_alt_m",
    "model_id",
    "is_demo",
]


@router.get("/{job_id}/export")
def export_record(
    job_id: str,
    request: Request,
    db: DbSession,
    user: User = ReaderPerm,
    format: str = Query(default="csv", pattern="^(csv|json|geojson)$"),
) -> StreamingResponse:
    job = get_job(db, user, job_id)
    audit(db, user, "record.exported", "record", job.code, {"format": format}, request)
    db.commit()
    rows = db.scalars(
        select(Detection)
        .where(Detection.job_id == job.id)
        .order_by(Detection.frame_index, Detection.id)
    ).yield_per(1000)
    fname = f"{job.code}.{format if format != 'geojson' else 'geojson'}"
    headers = {"Content-Disposition": f'attachment; filename="{fname}"'}

    def csv_gen() -> Iterator[str]:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(_CSV_FIELDS)
        yield buf.getvalue()
        for d in rows:
            buf.seek(0), buf.truncate()
            w.writerow(
                [
                    job.code,
                    d.frame_index,
                    d.t_s,
                    d.track_id,
                    d.class_name,
                    d.confidence,
                    d.x1,
                    d.y1,
                    d.x2,
                    d.y2,
                    d.sensor_lat,
                    d.sensor_lon,
                    d.sensor_alt_m,
                    job.model_id,
                    job.is_demo,
                ]
            )
            yield buf.getvalue()

    def json_gen() -> Iterator[str]:
        meta = {"record": job_dict(job), "detections": []}
        yield json.dumps(meta, default=str)[:-2]  # keep the opening "[" of "detections"
        first = True
        for d in rows:
            yield ("" if first else ",") + json.dumps(
                {**_det_dict(d), "frame_index": d.frame_index, "t_s": d.t_s}
            )
            first = False
        yield "]}"

    def geojson_gen() -> Iterator[str]:
        props_head = json.dumps(
            {
                "record_code": job.code,
                "model_id": job.model_id,
                "synthetic_demo": job.is_demo,
                "position_semantics": "platform (drone) position at detection time, "
                "not the object's ground position",
                "geolocation_source": "gnss_direct",
            }
        )
        yield '{"type":"FeatureCollection","properties":' + props_head + ',"features":['
        first = True
        for d in rows:
            if d.sensor_lat is None or d.sensor_lon is None:
                continue
            feat = {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [d.sensor_lon, d.sensor_lat]},
                "properties": {
                    "frame_index": d.frame_index,
                    "t_s": d.t_s,
                    "track_id": d.track_id,
                    "class_name": d.class_name,
                    "confidence": d.confidence,
                    "sensor_alt_m": d.sensor_alt_m,
                },
            }
            yield ("" if first else ",") + json.dumps(feat)
            first = False
        yield "]}"

    gen, mt = {
        "csv": (csv_gen, "text/csv"),
        "json": (json_gen, "application/json"),
        "geojson": (geojson_gen, "application/geo+json"),
    }[format]
    return StreamingResponse(gen(), media_type=mt, headers=headers)
