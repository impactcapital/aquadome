"""Live feeds: manage sources, start/stop, MJPEG, JSON events over WebSocket, snapshot-to-record."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import select

from ..core.audit import audit
from ..core.db import session_factory
from ..core.guards import assert_no_cji, validate_tenant_slug
from ..core.orm import Feed, MediaAsset, ModelVersion, User, new_id
from ..core.security import (
    DbSession,
    Perm,
    can_access,
    has_perm,
    require,
    scoped,
    user_from_websocket,
)
from ..schemas import FeedCreate
from ..serializers import feed_dict, job_dict
from ..services import feeds as feedsvc
from ..services import inference, registry, storage
from ..settings import get_settings

router = APIRouter(prefix="/feeds", tags=["feeds"])
Viewer = Depends(require(Perm.FEEDS_VIEW))
Manager = Depends(require(Perm.FEEDS_MANAGE))
Snapshotter = Depends(require(Perm.FEEDS_MANAGE, Perm.UPLOAD))


def _get_feed(db: DbSession, user: User, feed_id: str) -> Feed:
    feed = db.get(Feed, feed_id)
    if feed is None or not can_access(user, feed.tenant_id):
        raise HTTPException(404, "Feed not found")
    return feed


def _config(db: DbSession, feed: Feed) -> feedsvc.FeedConfig:
    model = db.get(ModelVersion, feed.model_id)
    if model is None:
        raise HTTPException(409, "The feed's model no longer exists")
    try:
        registry.assert_usable(model)
        registry.preflight(model)
    except registry.ModelBlockedError as exc:
        raise HTTPException(403, str(exc)) from exc
    except registry.ModelUnavailableError as exc:
        raise HTTPException(503, str(exc)) from exc
    source = feed.source
    if feed.kind == "media":
        media = db.get(MediaAsset, feed.source)
        if media is None or media.kind != "video":
            raise HTTPException(409, "The source video no longer exists")
        source = str(storage.media_abspath(media))
    p = feed.params or {}
    defaults = registry.get_inference_defaults(db)
    return feedsvc.FeedConfig(
        feed_id=feed.id,
        name=feed.name,
        kind=feed.kind,
        source=source,
        model=model,
        confidence=p.get("confidence", defaults["confidence"]),
        iou=p.get("iou", defaults["iou"]),
        target_fps=p.get("target_fps", get_settings().feed_target_fps),
    )


@router.get("")
def list_feeds(db: DbSession, user: User = Viewer) -> dict[str, Any]:
    feeds = db.scalars(scoped(select(Feed), Feed, user).order_by(Feed.created_at)).all()
    can_manage = has_perm(user, Perm.FEEDS_MANAGE)
    return {
        "items": [{**feed_dict(f), "runtime": feedsvc.manager.status(f.id)} for f in feeds],
        "can_manage": can_manage,
        "max_active": get_settings().feed_max_active,
        "allow_local_devices": get_settings().feed_allow_local_devices,
    }


@router.post("", status_code=201)
def create_feed(
    body: FeedCreate, request: Request, db: DbSession, user: User = Manager
) -> dict[str, Any]:
    s = get_settings()
    assert_no_cji(name=body.name)
    tenant = validate_tenant_slug(body.tenant_id) if body.tenant_id else user.tenant_id
    source = body.source.strip()
    if body.kind == "device":
        if not s.feed_allow_local_devices:
            raise HTTPException(
                403, "Local camera devices are disabled (AQUADOME_FEED_ALLOW_LOCAL_DEVICES)"
            )
        if not source.isdigit():
            raise HTTPException(422, "Device feeds take a camera index such as 0")
    elif body.kind == "media":
        media = db.get(MediaAsset, source)
        if (
            media is None
            or media.kind != "video"
            or not can_access(user, media.tenant_id, media.owner_id)
        ):
            raise HTTPException(404, "Source video not found")
        tenant = media.tenant_id
    else:
        try:
            source = feedsvc.validate_network_source(body.kind, source)
        except feedsvc.FeedSourceError as exc:
            raise HTTPException(422, str(exc)) from exc
    try:
        model = (
            db.get(ModelVersion, body.model_id)
            if body.model_id
            else registry.resolve_default_model(db)
        )
        if model is None:
            raise HTTPException(404, "Unknown model")
        registry.assert_usable(model)
    except registry.ModelBlockedError as exc:
        raise HTTPException(403, str(exc)) from exc
    except registry.ModelUnavailableError as exc:
        raise HTTPException(503, str(exc)) from exc
    defaults = registry.get_inference_defaults(db)
    feed = Feed(
        id=new_id(),
        tenant_id=tenant,
        name=body.name.strip(),
        kind=body.kind,
        source=source,
        model_id=model.id,
        created_by=user.id,
        params={
            "confidence": body.confidence or defaults["confidence"],
            "iou": body.iou or defaults["iou"],
            "target_fps": body.target_fps or s.feed_target_fps,
        },
    )
    db.add(feed)
    audit(
        db, user, "feed.created", "feed", feed.id, {"kind": body.kind, "model": model.id}, request
    )
    db.commit()
    return {"feed": feed_dict(feed)}


@router.delete("/{feed_id}")
def delete_feed(
    feed_id: str, request: Request, db: DbSession, user: User = Manager
) -> dict[str, Any]:
    feed = _get_feed(db, user, feed_id)
    feedsvc.manager.stop(feed.id)
    audit(db, user, "feed.deleted", "feed", feed.id, {"name": feed.name}, request)
    db.delete(feed)
    db.commit()
    return {"ok": True}


@router.post("/{feed_id}/start")
def start_feed(
    feed_id: str, request: Request, db: DbSession, user: User = Manager
) -> dict[str, Any]:
    feed = _get_feed(db, user, feed_id)
    cfg = _config(db, feed)
    try:
        feedsvc.manager.start(cfg)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    audit(db, user, "feed.started", "feed", feed.id, {}, request)
    db.commit()
    return {"runtime": feedsvc.manager.status(feed.id)}


@router.post("/{feed_id}/stop")
def stop_feed(
    feed_id: str, request: Request, db: DbSession, user: User = Manager
) -> dict[str, Any]:
    feed = _get_feed(db, user, feed_id)
    feedsvc.manager.stop(feed.id)
    audit(db, user, "feed.stopped", "feed", feed.id, {}, request)
    db.commit()
    return {"runtime": {"feed_id": feed.id, "status": "stopped"}}


@router.get("/{feed_id}/status")
def feed_status(feed_id: str, db: DbSession, user: User = Viewer) -> dict[str, Any]:
    feed = _get_feed(db, user, feed_id)
    return {"feed": feed_dict(feed), "runtime": feedsvc.manager.status(feed.id)}


MAX_STREAM_VIEWERS = 12
_viewers = 0
_viewers_lock = threading.Lock()


@router.get("/{feed_id}/mjpeg")
def mjpeg(feed_id: str, db: DbSession, user: User = Viewer) -> StreamingResponse:
    global _viewers
    feed = _get_feed(db, user, feed_id)
    worker = feedsvc.manager.get(feed.id)
    if worker is None:
        raise HTTPException(409, "Feed is not running")
    with _viewers_lock:
        if _viewers >= MAX_STREAM_VIEWERS:
            raise HTTPException(503, "Too many concurrent viewers")
        _viewers += 1

    def gen() -> Iterator[bytes]:
        global _viewers
        try:
            last = -1
            while not worker.stopped:
                jpg, seq = worker.wait_frame(last, timeout=1.0)
                if jpg is None:
                    continue
                last = seq
                yield (
                    b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                    + str(len(jpg)).encode()
                    + b"\r\n\r\n"
                    + jpg
                    + b"\r\n"
                )
        finally:
            with _viewers_lock:
                _viewers -= 1

    return StreamingResponse(
        gen(),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/{feed_id}/frame.jpg")
def latest_frame(feed_id: str, db: DbSession, user: User = Viewer) -> Response:
    feed = _get_feed(db, user, feed_id)
    worker = feedsvc.manager.get(feed.id)
    if worker is None or worker.jpeg is None:
        raise HTTPException(409, "No frame available yet")
    return Response(worker.jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.post("/{feed_id}/snapshot", status_code=201)
def snapshot_to_record(
    feed_id: str,
    request: Request,
    db: DbSession,
    user: User = Snapshotter,
) -> dict[str, Any]:
    """Save the newest raw frame as a still image and run a full-quality detection record on it."""
    feed = _get_feed(db, user, feed_id)
    worker = feedsvc.manager.get(feed.id)
    if worker is None or worker.raw_frame is None:
        raise HTTPException(409, "Feed is not running or has no frame yet")
    model = db.get(ModelVersion, feed.model_id)
    if model is None:
        raise HTTPException(409, "The feed's model no longer exists")
    media_id = new_id()
    h, w = worker.raw_frame.shape[:2]
    rel, sha, size = storage.store_array_as_media(worker.raw_frame, feed.tenant_id, media_id)
    media = MediaAsset(
        id=media_id,
        tenant_id=feed.tenant_id,
        owner_id=user.id,
        kind="image",
        source="feed",
        original_name=f"feed-{feed.name[:40]}-snapshot.jpg",
        stored_path=rel,
        mime="image/jpeg",
        size_bytes=size,
        sha256=sha,
        width=w,
        height=h,
        notes=f"Snapshot of live feed '{feed.name}'",
        expires_at=storage.retention_deadline(),
    )
    db.add(media)
    db.flush()
    params = inference.normalize_params(feed.params or {}, registry.get_inference_defaults(db))
    try:
        job = inference.create_job(db, media, user, model, params, source="feed")
    except (registry.ModelBlockedError, registry.ModelUnavailableError) as exc:
        raise HTTPException(409, str(exc)) from exc
    audit(
        db,
        user,
        "feed.snapshot",
        "feed",
        feed.id,
        {"record": job.code, "media_sha256": sha},
        request,
    )
    db.commit()
    inference.runner.submit(job.id)
    return {"record": job_dict(job)}


@router.websocket("/{feed_id}/ws")
async def feed_events(websocket: WebSocket, feed_id: str) -> None:
    """Push the JSON payload for each processed frame (counts, tracks, fps, latency)."""
    origin = websocket.headers.get("origin")
    if origin and urlparse(origin).netloc != websocket.headers.get("host"):
        await websocket.close(code=4403)  # block cross-site WebSocket hijacking
        return
    with session_factory()() as db:
        user = user_from_websocket(websocket, db)
        feed = db.get(Feed, feed_id)
        allowed = bool(
            user and feed and has_perm(user, Perm.FEEDS_VIEW) and can_access(user, feed.tenant_id)
        )
    if not allowed:
        await websocket.close(code=4403)
        return
    await websocket.accept()
    last = -1
    try:
        while True:
            worker = feedsvc.manager.get(feed_id)
            if worker is None:
                await websocket.send_json({"status": "stopped"})
                await asyncio.sleep(1.0)
                continue
            payload = worker.payload
            if payload and payload.get("seq") != last:
                last = payload["seq"]
                await websocket.send_json({**payload, "runtime": worker.status_dict()})
            elif worker.status != "running":
                await websocket.send_json({"status": worker.status, "error": worker.error})
            await asyncio.sleep(0.2)
    except (WebSocketDisconnect, RuntimeError):
        return
