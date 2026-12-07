"""Detection job execution (images and videos) and job bookkeeping."""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import cv2
import numpy as np
from sqlalchemy import delete, func, insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..core.orm import (
    Detection,
    DetectionJob,
    MediaAsset,
    ModelVersion,
    User,
    new_id,
    utcnow,
)
from ..settings import get_settings
from . import registry
from .detectors import FrameContext, RawDetections
from .storage import media_abspath
from .telemetry import TelemetryError, TelemetryTrack, parse_srt
from .tiling import predict_tiled
from .tracker import IoUTracker

log = logging.getLogger("aquadome.dashboard.inference")

TILING_AUTO_THRESHOLD_PX = 1600
MAX_VIDEO_FRAMES = 200_000


class JobCancelledError(Exception):
    pass


# ----------------------------------------------------------------------- parameters
def normalize_params(raw: dict[str, Any], defaults: dict[str, Any]) -> dict[str, Any]:
    def num(key: str, lo: float, hi: float, cast: type = float) -> Any:
        v = raw.get(key)
        v = defaults.get(key) if v is None else v
        try:
            v = cast(v)
        except (TypeError, ValueError):
            v = cast(defaults.get(key))
        return cast(min(max(v, lo), hi))

    tiling = str(raw.get("tiling", "auto")).lower()
    return {
        "confidence": num("confidence", 0.05, 0.95),
        "iou": num("iou", 0.1, 0.95),
        "imgsz": num("imgsz", 320, 1920, int),
        "video_stride": num("video_stride", 1, 60, int),
        "tiling": tiling if tiling in ("auto", "on", "off") else "auto",
    }


def next_job_code(db: Session) -> str:
    day = utcnow().strftime("%Y%m%d")
    prefix = f"DET-{day}-"
    n = (
        db.scalar(
            select(func.count())
            .select_from(DetectionJob)
            .where(DetectionJob.code.like(f"{prefix}%"))
        )
        or 0
    )
    return f"{prefix}{n + 1:04d}"


def create_job(
    db: Session,
    media: MediaAsset,
    user: User,
    model: ModelVersion,
    params: dict[str, Any],
    source: str = "upload",
) -> DetectionJob:
    registry.assert_usable(model)
    for _ in range(5):
        job = DetectionJob(
            id=new_id(),
            code=next_job_code(db),
            media_id=media.id,
            tenant_id=media.tenant_id,
            owner_id=user.id,
            model_id=model.id,
            params=params,
            status="queued",
            is_demo=model.is_demo,
            source=source,
        )
        try:
            with (
                db.begin_nested()
            ):  # savepoint: a code collision must not discard the caller's work
                db.add(job)
                db.flush()
            return job
        except IntegrityError:
            continue
    raise RuntimeError("Could not allocate a unique record code")


# ----------------------------------------------------------------------- core pipeline
class _Runtime:
    """Everything a job needs, loaded once in the worker thread."""

    def __init__(self, job: DetectionJob, media: MediaAsset, model: ModelVersion) -> None:
        self.job = job
        self.media = media
        self.model = model
        self.params = job.params
        self.loaded = registry.pool.get(model)

    def detect(self, frame: np.ndarray, ctx: FrameContext) -> tuple[RawDetections, np.ndarray]:
        """Run the detector, map labels to the ontology, drop unmapped classes."""
        conf, iou = self.params["confidence"], self.params["iou"]
        h, w = frame.shape[:2]
        tiling = self.params.get("tiling", "auto")
        use_tiles = tiling == "on" or (tiling == "auto" and max(h, w) > TILING_AUTO_THRESHOLD_PX)
        if use_tiles:
            raw = predict_tiled(lambda crop: self.loaded.predict(crop, ctx, conf, iou), frame)
        else:
            raw = self.loaded.predict(frame, ctx, conf, iou)
        keep = [i for i, lab in enumerate(raw.labels) if registry.map_label(self.model, lab)]
        if not keep:
            return RawDetections.empty(), np.zeros((0,), dtype=object)
        mapped = np.array(
            [registry.map_label(self.model, raw.labels[i]) for i in keep], dtype=object
        )
        return (
            RawDetections(raw.boxes[keep], raw.scores[keep], [raw.labels[i] for i in keep]),
            mapped,
        )


class JobRunner:
    def __init__(self) -> None:
        self._executor: ThreadPoolExecutor | None = None
        self._cancel: dict[str, threading.Event] = {}
        self._lock = threading.Lock()

    def _pool(self) -> ThreadPoolExecutor:
        if self._executor is None:
            self._executor = ThreadPoolExecutor(
                max_workers=get_settings().job_workers, thread_name_prefix="aq-job"
            )
        return self._executor

    def submit(self, job_id: str) -> None:
        with self._lock:
            self._cancel[job_id] = threading.Event()
        self._pool().submit(self._run, job_id)

    def cancel(self, job_id: str) -> bool:
        with self._lock:
            ev = self._cancel.get(job_id)
        if ev:
            ev.set()
            return True
        return False

    def shutdown(self) -> None:
        if self._executor:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None

    # ------------------------------------------------------------------ worker
    def _run(self, job_id: str) -> None:
        from ..core.db import session_scope

        cancel = self._cancel.get(job_id) or threading.Event()
        try:
            with session_scope() as db:
                job = db.get(DetectionJob, job_id)
                if job is None or job.status != "queued":
                    return
                job.status = "processing"
                job.started_at = utcnow()
                media, model = job.media, job.model
                rt = _Runtime(job, media, model)
                telemetry = self._load_telemetry(media)
            summary = (
                self._process_image(rt, job_id, cancel)
                if media.kind == "image"
                else self._process_video(rt, job_id, cancel, telemetry)
            )
            self._finish(job_id, "completed", summary=summary)
        except JobCancelledError:
            self._finish(job_id, "canceled")
        except (registry.ModelUnavailableError, registry.ModelBlockedError) as exc:
            self._finish(job_id, "failed", error=str(exc))
        except Exception as exc:  # noqa: BLE001 - job boundary: record, never crash the worker
            log.exception("job %s failed", job_id)
            self._finish(job_id, "failed", error=f"{type(exc).__name__}: {exc}"[:500])
        finally:
            with self._lock:
                self._cancel.pop(job_id, None)

    @staticmethod
    def _load_telemetry(media: MediaAsset) -> TelemetryTrack | None:
        if not media.telemetry_path:
            return None
        try:
            return parse_srt(get_settings().media_dir / media.telemetry_path)
        except (TelemetryError, OSError):
            return None

    @staticmethod
    def _finish(
        job_id: str, status: str, summary: dict[str, Any] | None = None, error: str | None = None
    ) -> None:
        from ..core.db import session_scope

        with session_scope() as db:
            job = db.get(DetectionJob, job_id)
            if job is None:
                return
            job.status = status
            job.finished_at = utcnow()
            job.error = error
            if summary is not None:
                job.summary = summary
                job.progress = 1.0
            if status == "canceled":
                db.execute(delete(Detection).where(Detection.job_id == job_id))

    # ------------------------------------------------------------------ images
    def _process_image(self, rt: _Runtime, job_id: str, cancel: threading.Event) -> dict[str, Any]:
        from ..core.db import session_scope

        path = media_abspath(rt.media)
        frame = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if frame is None:
            raise ValueError("Image could not be decoded")
        t0 = time.perf_counter()
        raw, mapped = rt.detect(frame, FrameContext(0, 0.0, rt.media.sha256))
        elapsed = time.perf_counter() - t0
        if cancel.is_set():
            raise JobCancelledError
        rows = [
            _row(job_id, 0, 0.0, None, str(mapped[i]), float(raw.scores[i]), raw.boxes[i], None)
            for i in range(len(raw))
        ]
        with session_scope() as db:
            if rows:
                db.execute(insert(Detection), rows)
        counts = Counter(r["class_name"] for r in rows)
        return {
            "kind": "image",
            "frames_processed": 1,
            "frames_total": 1,
            "objects": len(rows),
            "by_class": dict(counts),
            "detections": len(rows),
            "mean_confidence": _mean([r["confidence"] for r in rows]),
            "inference_ms": round(elapsed * 1000, 1),
            "width": frame.shape[1],
            "height": frame.shape[0],
        }

    # ------------------------------------------------------------------ videos
    def _process_video(
        self, rt: _Runtime, job_id: str, cancel: threading.Event, telemetry: TelemetryTrack | None
    ) -> dict[str, Any]:
        from ..core.db import session_scope

        path = media_abspath(rt.media)
        cap = cv2.VideoCapture(str(path))
        if not cap.isOpened():
            raise ValueError("Video could not be opened")
        fps = float(cap.get(cv2.CAP_PROP_FPS)) or rt.media.fps or 30.0
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or rt.media.frame_count or 0
        stride = max(1, int(rt.params["video_stride"]))
        tracker = IoUTracker(high_thresh=max(rt.params["confidence"], 0.35))

        buffered: list[dict[str, Any]] = []
        per_track_class: dict[int, Counter[str]] = defaultdict(Counter)
        per_track_hits: Counter[int] = Counter()
        all_conf: list[float] = []
        peak = processed = idx = 0
        t0 = time.perf_counter()
        last_progress = 0.0

        def flush() -> None:
            if buffered:
                with session_scope() as db:
                    db.execute(insert(Detection), buffered)
                buffered.clear()

        try:
            while True:
                ok = cap.grab()
                if not ok:
                    break
                if idx % stride == 0:
                    ok, frame = cap.retrieve()
                    if not ok:
                        break
                    if cancel.is_set():
                        raise JobCancelledError
                    t_s = idx / fps
                    raw, mapped = rt.detect(frame, FrameContext(idx, t_s, rt.media.sha256))
                    ids = tracker.update(raw.boxes, raw.scores, list(mapped))
                    sensor = telemetry.at(t_s) if telemetry else None
                    for i in range(len(raw)):
                        tid = ids[i] if ids[i] > 0 else None
                        cls = str(mapped[i])
                        buffered.append(
                            _row(
                                job_id,
                                idx,
                                t_s,
                                tid,
                                cls,
                                float(raw.scores[i]),
                                raw.boxes[i],
                                sensor,
                            )
                        )
                        all_conf.append(float(raw.scores[i]))
                        if tid is not None:
                            per_track_class[tid][cls] += 1
                            per_track_hits[tid] += 1
                    peak = max(peak, len(raw))
                    processed += 1
                    if len(buffered) >= 500:
                        flush()
                    now = time.monotonic()
                    if now - last_progress > 1.0 and total:
                        last_progress = now
                        with session_scope() as db:
                            j = db.get(DetectionJob, job_id)
                            if j:
                                j.progress = min(0.99, idx / total)
                idx += 1
                if idx > MAX_VIDEO_FRAMES:
                    break
        finally:
            cap.release()
            flush()

        elapsed = max(time.perf_counter() - t0, 1e-6)
        min_hits = tracker.min_hits
        confirmed = {t for t, n in per_track_hits.items() if n >= min_hits}
        tracks_by_class = Counter(per_track_class[t].most_common(1)[0][0] for t in confirmed)
        return {
            "kind": "video",
            "frames_processed": processed,
            "frames_total": total or idx,
            "stride": stride,
            "fps": round(fps, 3),
            "objects": len(confirmed),
            "tracks": len(confirmed),
            "by_class": dict(tracks_by_class),
            "peak_objects_per_frame": peak,
            "detections": len(all_conf),
            "mean_confidence": _mean(all_conf),
            "processing_fps": round(processed / elapsed, 2),
            "telemetry": bool(telemetry),
        }


def _row(
    job_id: str,
    frame_index: int,
    t_s: float,
    track_id: int | None,
    cls: str,
    conf: float,
    box: np.ndarray,
    sensor: tuple[float, float, float | None] | None,
) -> dict[str, Any]:
    return {
        "job_id": job_id,
        "frame_index": frame_index,
        "t_s": round(t_s, 4),
        "track_id": track_id,
        "class_name": cls,
        "confidence": round(conf, 4),
        "x1": float(box[0]),
        "y1": float(box[1]),
        "x2": float(box[2]),
        "y2": float(box[3]),
        "sensor_lat": sensor[0] if sensor else None,
        "sensor_lon": sensor[1] if sensor else None,
        "sensor_alt_m": sensor[2] if sensor else None,
    }


def _mean(vals: list[float]) -> float | None:
    return round(sum(vals) / len(vals), 4) if vals else None


runner = JobRunner()


def recover_interrupted_jobs(db: Session) -> int:
    """On startup: jobs left 'processing'/'queued' by a previous process cannot resume."""
    rows = db.scalars(
        select(DetectionJob).where(DetectionJob.status.in_(("processing", "queued")))
    ).all()
    for job in rows:
        job.status = "failed"
        job.error = "Interrupted by server restart; re-run the detection."
        job.finished_at = utcnow()
    if rows:
        db.commit()
    return len(rows)
