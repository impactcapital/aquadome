"""Upload storage, media probing, frame extraction and retention.

Uploads are streamed to disk while hashing (SHA-256 = chain-of-custody anchor), the
type is verified from magic bytes and by actually decoding with OpenCV, and files are
stored under server-generated names (the client filename is display-only).
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import threading
from collections import OrderedDict
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import BinaryIO

import cv2
import numpy as np
from fastapi import HTTPException, UploadFile

from ..core.guards import IMAGE_EXTS, VIDEO_EXTS, mime_for_ext, sniff_kind
from ..core.orm import MediaAsset, new_id, utcnow
from ..settings import get_settings

_CHUNK = 1024 * 1024


@dataclass
class StoredUpload:
    path: Path
    sha256: str
    size: int
    kind: str
    ext: str


@dataclass
class MediaProbe:
    width: int
    height: int
    fps: float | None = None
    frame_count: int | None = None
    duration_s: float | None = None


def media_abspath(asset: MediaAsset) -> Path:
    if not asset.stored_path or asset.purged_at:
        raise HTTPException(410, "Media file is no longer available (retention purge)")
    path = (get_settings().media_dir / asset.stored_path).resolve()
    if not path.is_relative_to(get_settings().media_dir.resolve()):
        raise HTTPException(500, "Invalid media path")
    if not path.is_file():
        raise HTTPException(410, "Media file is missing from storage")
    return path


def stream_to_disk(
    upload: UploadFile, max_image_mb: int | None = None, max_video_mb: int | None = None
) -> StoredUpload:
    """Write an upload to a temp file, hashing as it goes; enforce type and size limits."""
    settings = get_settings()
    settings.ensure_dirs()
    name = upload.filename or ""
    ext = Path(name).suffix.lower()
    if ext not in IMAGE_EXTS | VIDEO_EXTS:
        raise HTTPException(
            415,
            f"Unsupported file type '{ext or 'unknown'}'. "
            f"Allowed: {sorted(IMAGE_EXTS | VIDEO_EXTS)}",
        )
    tmp = settings.media_dir / f".incoming-{new_id()}{ext}"
    h = hashlib.sha256()
    size = 0
    head = b""
    limit_img = (max_image_mb or settings.max_image_mb) * 1024 * 1024
    limit_vid = (max_video_mb or settings.max_video_mb) * 1024 * 1024
    kind_by_ext = "image" if ext in IMAGE_EXTS else "video"
    limit = limit_img if kind_by_ext == "image" else limit_vid
    try:
        with open(tmp, "wb") as out:
            src: BinaryIO = upload.file
            while chunk := src.read(_CHUNK):
                if not head:
                    head = chunk[:16]
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, f"File exceeds the {limit // (1024 * 1024)} MB limit")
                h.update(chunk)
                out.write(chunk)
        if size == 0:
            raise HTTPException(422, "Empty file")
        sniffed = sniff_kind(head)
        if sniffed is None or sniffed != kind_by_ext:
            raise HTTPException(
                415, "File content does not match its extension or is not a supported media type"
            )
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return StoredUpload(path=tmp, sha256=h.hexdigest(), size=size, kind=kind_by_ext, ext=ext)


def probe_media(path: Path, kind: str) -> MediaProbe:
    """Decode-check the file and read its geometry. Raises 422 if OpenCV cannot decode it."""
    if kind == "image":
        img = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if img is None:
            raise HTTPException(422, "Image could not be decoded")
        h, w = img.shape[:2]
        return MediaProbe(width=w, height=h)
    cap = cv2.VideoCapture(str(path))
    try:
        if not cap.isOpened():
            raise HTTPException(
                422,
                "Video could not be opened (unsupported codec or corrupt file). "
                "Try re-exporting as H.264 MP4.",
            )
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        fps = float(cap.get(cv2.CAP_PROP_FPS)) or None
        frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or None
        ok, _ = cap.read()
        if not ok or w <= 0 or h <= 0:
            raise HTTPException(422, "Video has no decodable frames")
        if fps and fps > 240:
            fps = None
        duration = (frames / fps) if (frames and fps) else None
        return MediaProbe(width=w, height=h, fps=fps, frame_count=frames, duration_s=duration)
    finally:
        cap.release()


def finalize_upload(stored: StoredUpload, tenant_id: str, media_id: str) -> str:
    """Move the temp file to its permanent server-generated location; return the relative path."""
    now = utcnow()
    rel = Path(tenant_id) / f"{now:%Y}" / f"{now:%m}" / f"{media_id}{stored.ext}"
    dest = get_settings().media_dir / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(stored.path), dest)
    return rel.as_posix()


def store_array_as_media(
    image_bgr: np.ndarray, tenant_id: str, media_id: str
) -> tuple[str, str, int]:
    """Persist an in-memory frame (e.g. a live-feed snapshot) as a JPEG. Returns (rel, sha, size)."""
    ok, buf = cv2.imencode(".jpg", image_bgr, [cv2.IMWRITE_JPEG_QUALITY, 92])
    if not ok:
        raise HTTPException(500, "Could not encode frame")
    data = buf.tobytes()
    now = utcnow()
    rel = Path(tenant_id) / f"{now:%Y}" / f"{now:%m}" / f"{media_id}.jpg"
    dest = get_settings().media_dir / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return rel.as_posix(), hashlib.sha256(data).hexdigest(), len(data)


def mime_of(asset: MediaAsset) -> str:
    return asset.mime or mime_for_ext(Path(asset.stored_path or "").suffix)


# ---------------------------------------------------------------------------- frame access
class FrameReader:
    """Frame-accurate reads from a video with a small LRU of open captures."""

    def __init__(self, max_open: int = 4) -> None:
        self._lock = threading.Lock()
        self._caps: OrderedDict[str, tuple[cv2.VideoCapture, int, threading.Lock]] = OrderedDict()
        self._max_open = max_open

    def read(self, media_id: str, path: Path, frame_index: int) -> np.ndarray | None:
        with self._lock:
            entry = self._caps.get(media_id)
            if entry is None:
                cap = cv2.VideoCapture(str(path))
                entry = (cap, -1, threading.Lock())
                self._caps[media_id] = entry
                while len(self._caps) > self._max_open:
                    _, (old, _, _) = self._caps.popitem(last=False)
                    old.release()
            self._caps.move_to_end(media_id)
            cap, _, cap_lock = entry
        with cap_lock:
            cur = self._caps.get(media_id)
            last = cur[1] if cur else -1
            if frame_index != last + 1:
                cap.set(cv2.CAP_PROP_POS_FRAMES, frame_index)
            ok, frame = cap.read()
            with self._lock:
                if media_id in self._caps:
                    self._caps[media_id] = (cap, frame_index if ok else -1, cap_lock)
            return frame if ok else None

    def close(self, media_id: str | None = None) -> None:
        with self._lock:
            ids = [media_id] if media_id else list(self._caps)
            for mid in ids:
                entry = self._caps.pop(mid, None)
                if entry:
                    entry[0].release()


frame_reader = FrameReader()


def read_frame(asset: MediaAsset, frame_index: int) -> np.ndarray:
    path = media_abspath(asset)
    if asset.kind == "image":
        img = cv2.imread(str(path), cv2.IMREAD_COLOR)
    else:
        img = frame_reader.read(asset.id, path, frame_index)
    if img is None:
        raise HTTPException(404, "Frame could not be read")
    return img


# ---------------------------------------------------------------------------- retention
def retention_deadline() -> object:
    days = get_settings().retention_days
    return utcnow() + timedelta(days=days) if days > 0 else None


def purge_expired(db) -> int:  # type: ignore[no-untyped-def]
    """Delete imagery past its retention deadline (unless under legal hold).

    Detection rows and aggregate metrics are kept; the pixels are not. Returns the
    number of media assets purged.
    """
    from sqlalchemy import select

    now = utcnow()
    rows = db.scalars(
        select(MediaAsset).where(
            MediaAsset.expires_at.is_not(None),
            MediaAsset.expires_at <= now,
            MediaAsset.legal_hold.is_(False),
            MediaAsset.purged_at.is_(None),
        )
    ).all()
    for asset in rows:
        frame_reader.close(asset.id)
        for rel in (asset.stored_path, asset.telemetry_path):
            if rel:
                with contextlib.suppress(OSError):
                    (get_settings().media_dir / rel).unlink(missing_ok=True)
        asset.purged_at = now
    if rows:
        db.commit()
    return len(rows)


def disk_free_bytes() -> int:
    return (
        shutil.disk_usage(get_settings().data_dir).free
        if os.path.isdir(get_settings().data_dir)
        else 0
    )
