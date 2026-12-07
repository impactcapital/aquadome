"""Live feeds: capture -> detect -> track -> annotated MJPEG + JSON events.

One worker thread per active feed. Sources:
  rtsp / rtmp / http   network streams (drone -> MediaMTX/RTSP, IP cameras, MJPEG/HLS)
  media                an uploaded video, looped at its native frame rate (simulated live feed)
  device               a local camera index (disabled unless AQUADOME_FEED_ALLOW_LOCAL_DEVICES=true)

Frames are processed at ``target_fps`` (default 5): the capture loop keeps draining the
stream so latency does not build up, and only the newest frame is run through the model.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import socket
import threading
import time
from collections import Counter, deque
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import cv2
import numpy as np

from ..core.orm import ModelVersion, utcnow
from ..settings import get_settings
from . import registry
from .detectors import FrameContext
from .tracker import IoUTracker

log = logging.getLogger("aquadome.dashboard.feeds")

# Force TCP for RTSP (UDP drops packets on Wi-Fi/LTE links); short open timeout.
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp|stimeout;5000000")

_COLORS = {
    "Vessel": (219, 169, 0),
    "Trap": (0, 165, 255),
    "DebrisItem": (60, 60, 255),
    "Structure": (190, 120, 190),
    "Unknown": (160, 160, 160),
}
_SCHEMES = {"rtsp": ("rtsp", "rtsps"), "rtmp": ("rtmp", "rtmps"), "http": ("http", "https")}


class FeedSourceError(ValueError):
    pass


def validate_network_source(kind: str, source: str) -> str:
    """SSRF guard for user-supplied stream URLs (staff-only feature, still defended)."""
    parsed = urlparse(source.strip())
    if parsed.scheme.lower() not in _SCHEMES[kind]:
        raise FeedSourceError(f"A {kind} feed must use one of: {', '.join(_SCHEMES[kind])}://")
    host = parsed.hostname
    if not host:
        raise FeedSourceError("Stream URL has no host")
    if host.lower() in ("metadata.google.internal", "metadata", "instance-data"):
        raise FeedSourceError("That host is not allowed")
    try:
        addrs = {ipaddress.ip_address(i[4][0]) for i in socket.getaddrinfo(host, None)}
    except (socket.gaierror, ValueError):
        addrs = (
            set()
        )  # unresolved here (e.g. drone LAN name); the worker will report connect errors
    for a in addrs:
        if a.is_link_local or a.is_multicast or a.is_unspecified or str(a).startswith("169.254."):
            raise FeedSourceError("Link-local, multicast and metadata addresses are not allowed")
    return source.strip()


@dataclass
class FeedConfig:
    feed_id: str
    name: str
    kind: str
    source: str  # url, device index, or absolute path for 'media'
    model: ModelVersion
    confidence: float
    iou: float
    target_fps: float


class FeedWorker(threading.Thread):
    def __init__(self, cfg: FeedConfig) -> None:
        super().__init__(name=f"aq-feed-{cfg.feed_id[:6]}", daemon=True)
        self.cfg = cfg
        self.stop_event = threading.Event()
        self._cond = threading.Condition()
        self.status = "starting"
        self.error: str | None = None
        self.started_at = utcnow()
        self.seq = 0
        self.jpeg: bytes | None = None
        self.raw_frame: np.ndarray | None = None
        self.payload: dict[str, Any] = {}
        self.frames_read = 0
        self.frames_processed = 0
        self.proc_fps = 0.0
        self.latency_ms = 0.0
        self.width = self.height = 0
        self.tracker = IoUTracker(high_thresh=max(cfg.confidence, 0.35))
        self.track_classes: dict[int, Counter[str]] = {}
        self.events: deque[dict[str, Any]] = deque(maxlen=50)
        self._recent: deque[float] = deque(maxlen=30)

    # ----------------------------------------------------------------- control
    def stop(self) -> None:
        self.stop_event.set()
        with self._cond:
            self._cond.notify_all()

    @property
    def stopped(self) -> bool:
        return self.stop_event.is_set()

    def wait_frame(self, last_seq: int, timeout: float = 1.0) -> tuple[bytes | None, int]:
        with self._cond:
            if self.seq == last_seq and not self.stopped:
                self._cond.wait(timeout)
            return (self.jpeg, self.seq) if self.seq != last_seq else (None, self.seq)

    def status_dict(self) -> dict[str, Any]:
        return {
            "feed_id": self.cfg.feed_id,
            "status": self.status,
            "error": self.error,
            "frames_read": self.frames_read,
            "frames_processed": self.frames_processed,
            "processing_fps": round(self.proc_fps, 2),
            "latency_ms": round(self.latency_ms, 1),
            "width": self.width,
            "height": self.height,
            "started_at": self.started_at.isoformat(),
            "unique_tracks": len(self.track_classes),
            "events": list(self.events)[-20:],
            "is_demo": self.cfg.model.is_demo,
            "model": self.cfg.model.display_name,
        }

    # ----------------------------------------------------------------- loop
    def _open(self) -> cv2.VideoCapture:
        src: Any = int(self.cfg.source) if self.cfg.kind == "device" else self.cfg.source
        cap = (
            cv2.VideoCapture(src, cv2.CAP_FFMPEG)
            if self.cfg.kind != "device"
            else cv2.VideoCapture(src)
        )
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        return cap

    def run(self) -> None:  # noqa: C901 - single linear capture loop
        try:
            loaded = registry.pool.get(self.cfg.model)
        except (registry.ModelUnavailableError, registry.ModelBlockedError) as exc:
            self._fail(str(exc))
            return
        backoff = 1.0
        interval = 1.0 / max(self.cfg.target_fps, 0.5)
        while not self.stopped:
            cap = self._open()
            if not cap.isOpened():
                cap.release()
                self.status, self.error = (
                    "reconnecting",
                    "Cannot open stream (check URL, network and credentials)",
                )
                if self.stop_event.wait(min(backoff, 10.0)):
                    break
                backoff = min(backoff * 2, 10.0)
                continue
            backoff = 1.0
            self.status, self.error = "running", None
            native_fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
            last_proc = 0.0
            idx = 0
            try:
                while not self.stopped:
                    t_frame = time.monotonic()
                    if not cap.grab():
                        if self.cfg.kind == "media":
                            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)  # loop the simulated feed
                            idx = 0
                            continue
                        self.status, self.error = "reconnecting", "Stream ended or connection lost"
                        break
                    self.frames_read += 1
                    idx += 1
                    now = time.monotonic()
                    if now - last_proc >= interval:
                        ok, frame = cap.retrieve()
                        if ok:
                            last_proc = now
                            self._process(loaded, frame, idx, idx / native_fps)
                    if self.cfg.kind == "media":  # pace a file like a live stream
                        delay = 1.0 / native_fps - (time.monotonic() - t_frame)
                        if delay > 0:
                            self.stop_event.wait(delay)
            except Exception as exc:  # noqa: BLE001 - keep the feed alive; surface the error
                log.exception("feed %s processing error", self.cfg.feed_id)
                self.status, self.error = "reconnecting", f"{type(exc).__name__}: {exc}"[:300]
            finally:
                cap.release()
            if not self.stopped:
                self.stop_event.wait(1.0)
        self.status = "stopped"
        with self._cond:
            self._cond.notify_all()

    def _fail(self, message: str) -> None:
        self.status, self.error = "error", message
        with self._cond:
            self._cond.notify_all()

    # ----------------------------------------------------------------- processing
    def _process(
        self, loaded: registry.LoadedDetector, frame: np.ndarray, idx: int, t_s: float
    ) -> None:
        t0 = time.perf_counter()
        h, w = frame.shape[:2]
        self.width, self.height = w, h
        raw = loaded.predict(
            frame, FrameContext(idx, t_s, self.cfg.feed_id), self.cfg.confidence, self.cfg.iou
        )
        keep, classes = [], []
        for i, lab in enumerate(raw.labels):
            cls = registry.map_label(self.cfg.model, lab)
            if cls:
                keep.append(i)
                classes.append(cls)
        boxes = raw.boxes[keep] if keep else np.zeros((0, 4), np.float32)
        scores = raw.scores[keep] if keep else np.zeros((0,), np.float32)
        ids = self.tracker.update(boxes, scores, classes)

        annotated = frame.copy()
        tracks_out: list[dict[str, Any]] = []
        counts: Counter[str] = Counter()
        for i, cls in enumerate(classes):
            x1, y1, x2, y2 = (int(v) for v in boxes[i])
            tid = ids[i] if ids[i] > 0 else None
            color = _COLORS.get(cls, _COLORS["Unknown"])
            cv2.rectangle(annotated, (x1, y1), (x2, y2), color, max(2, w // 640))
            label = f"{'#' + str(tid) + ' ' if tid else ''}{cls} {scores[i]:.2f}"
            cv2.putText(
                annotated,
                label,
                (x1, max(14, y1 - 6)),
                cv2.FONT_HERSHEY_SIMPLEX,
                max(0.5, w / 1920),
                color,
                2,
                cv2.LINE_AA,
            )
            counts[cls] += 1
            tracks_out.append(
                {
                    "id": tid,
                    "class": cls,
                    "conf": round(float(scores[i]), 3),
                    "bbox": [
                        round(x1 / w, 4),
                        round(y1 / h, 4),
                        round(x2 / w, 4),
                        round(y2 / h, 4),
                    ],
                }
            )
            if tid is not None:
                seen = self.track_classes.setdefault(tid, Counter())
                if not seen:
                    self.events.append(
                        {
                            "ts": utcnow().isoformat(),
                            "track_id": tid,
                            "class": cls,
                            "conf": round(float(scores[i]), 3),
                        }
                    )
                seen[cls] += 1
        if self.cfg.model.is_demo:
            cv2.putText(
                annotated,
                "DEMO - SYNTHETIC OUTPUT",
                (12, 28),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.8,
                (0, 0, 255),
                2,
                cv2.LINE_AA,
            )
        out = annotated
        if w > 1280:
            out = cv2.resize(annotated, (1280, int(h * 1280 / w)), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", out, [cv2.IMWRITE_JPEG_QUALITY, 75])
        now = time.monotonic()
        self._recent.append(now)
        if len(self._recent) > 1:
            self.proc_fps = (len(self._recent) - 1) / max(self._recent[-1] - self._recent[0], 1e-6)
        self.latency_ms = (time.perf_counter() - t0) * 1000
        self.frames_processed += 1
        with self._cond:
            self.raw_frame = frame
            if ok:
                self.jpeg = buf.tobytes()
            self.seq += 1
            self.payload = {
                "seq": self.seq,
                "ts": utcnow().isoformat(),
                "status": self.status,
                "fps": round(self.proc_fps, 2),
                "latency_ms": round(self.latency_ms, 1),
                "width": w,
                "height": h,
                "counts": dict(counts),
                "tracks": tracks_out,
                "unique_tracks": len(self.track_classes),
                "is_demo": self.cfg.model.is_demo,
            }
            self._cond.notify_all()


class FeedManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._workers: dict[str, FeedWorker] = {}

    def get(self, feed_id: str) -> FeedWorker | None:
        with self._lock:
            w = self._workers.get(feed_id)
            return w if w and w.is_alive() else None

    def status(self, feed_id: str) -> dict[str, Any]:
        w = self.get(feed_id)
        return w.status_dict() if w else {"feed_id": feed_id, "status": "stopped"}

    def start(self, cfg: FeedConfig) -> FeedWorker:
        with self._lock:
            existing = self._workers.get(cfg.feed_id)
            if existing and existing.is_alive():
                return existing
            active = sum(1 for w in self._workers.values() if w.is_alive())
            if active >= get_settings().feed_max_active:
                raise RuntimeError(
                    f"At most {get_settings().feed_max_active} feeds can run at once"
                )
            worker = FeedWorker(cfg)
            self._workers[cfg.feed_id] = worker
            worker.start()
            return worker

    def stop(self, feed_id: str) -> None:
        with self._lock:
            w = self._workers.pop(feed_id, None)
        if w:
            w.stop()

    def shutdown(self) -> None:
        with self._lock:
            workers = list(self._workers.values())
            self._workers.clear()
        for w in workers:
            w.stop()

    def active_count(self) -> int:
        with self._lock:
            return sum(1 for w in self._workers.values() if w.is_alive())


manager = FeedManager()
