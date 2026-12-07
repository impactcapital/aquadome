"""Deterministic reports: per-record evidence summary and tenant-level detection summary.

Nothing here makes a legal or enforcement determination. Statute-aligned verdicts (HB 481
dwell time, FWC at-risk, DERM trap compliance) need entity resolution across flights and
belong to the rule engines; this layer reports what the sensors and models produced, with
provenance, review status and limitations.
"""

from __future__ import annotations

import hashlib
import html
import json
from collections import Counter, defaultdict
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import __version__
from ..core.orm import Detection, DetectionJob, FrameReview, User, utcnow
from ..core.security import scope_for, scoped

LIMITATIONS = [
    "Detections are model output. Only frames marked 'reviewed' were verified by a person.",
    "Model validation metrics describe a fixed validation split, not live accuracy in the field.",
    "Where telemetry is present, positions are the drone's own position when the frame was captured, "
    "not the ground position of the detected object.",
    "Track counts depend on the tracker (no camera-motion compensation); fast pans can split one vessel "
    "into several tracks.",
    "This report contains no legal determination. Statute-aligned verdicts require cross-flight entity "
    "resolution and rule-engine evaluation.",
]


def _canonical_hash(payload: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def record_report(db: Session, job: DetectionJob, generated_by: User) -> dict[str, Any]:
    media, model = job.media, job.model
    summary = job.summary or {}
    rows = db.scalars(
        select(Detection)
        .where(Detection.job_id == job.id, Detection.track_id.is_not(None))
        .order_by(Detection.frame_index)
    ).all()
    tracks: dict[int, dict[str, Any]] = {}
    for d in rows:
        assert d.track_id is not None
        t = tracks.setdefault(
            d.track_id,
            {
                "track_id": d.track_id,
                "hits": 0,
                "first_t_s": d.t_s,
                "classes": Counter[str](),
                "conf": 0.0,
            },
        )
        t["hits"] += 1
        t["conf"] += d.confidence
        t["last_t_s"] = d.t_s
        t["classes"][d.class_name] += 1
    track_rows = [
        {
            "track_id": t["track_id"],
            "class_name": t["classes"].most_common(1)[0][0],
            "observations": t["hits"],
            "first_seen_s": round(t["first_t_s"], 2),
            "last_seen_s": round(t["last_t_s"], 2),
            "mean_confidence": round(t["conf"] / t["hits"], 3),
        }
        for t in tracks.values()
        if t["hits"] >= 2
    ]
    track_rows.sort(key=lambda r: -r["observations"])

    reviewers = db.execute(
        select(User.username, func.count(FrameReview.id))
        .join(FrameReview, FrameReview.reviewer_id == User.id)
        .where(FrameReview.job_id == job.id)
        .group_by(User.username)
    ).all()
    reviewed = sum(n for _, n in reviewers)

    reasons: list[str] = []
    if job.is_demo:
        reasons.append("Output came from the synthetic demo model.")
    if job.status != "completed":
        reasons.append(f"Record status is '{job.status}'.")
    if media.purged_at:
        reasons.append("Source imagery has been purged under the retention policy.")
    if not media.telemetry_sha256:
        reasons.append("No telemetry sidecar: capture position and time are unverified.")

    payload: dict[str, Any] = {
        "report_type": "detection_record",
        "schema_version": 1,
        "record": {
            "code": job.code,
            "tenant_id": job.tenant_id,
            "status": job.status,
            "created_at": job.created_at.isoformat(),
            "submitted_by": job.owner.username,
            "params": job.params,
            "source": job.source,
        },
        "media": {
            "kind": media.kind,
            "name": media.original_name,
            "width": media.width,
            "height": media.height,
            "duration_s": media.duration_s,
            "fps": media.fps,
            "size_bytes": media.size_bytes,
            "sha256": media.sha256,
            "telemetry_sha256": media.telemetry_sha256,
            "telemetry_samples": media.telemetry_frames,
            "capture_device_id": media.capture_device_id,
            "pilot_cert_id": media.pilot_cert_id,
            "hardware_tier": media.hardware_tier,
            "captured_at_asserted": media.captured_at.isoformat() if media.captured_at else None,
            "device_clock_start": media.device_clock_start,
            "legal_hold": media.legal_hold,
        },
        "model": {
            "id": model.id,
            "name": model.display_name,
            "family": model.family,
            "license": model.license_spdx,
            "version_hash": model.version_hash or None,
            "is_demo": model.is_demo,
            "validation": model.metrics or None,
        },
        "results": {
            "objects": summary.get("objects"),
            "by_class": summary.get("by_class", {}),
            "detections": summary.get("detections"),
            "mean_confidence": summary.get("mean_confidence"),
            "frames_processed": summary.get("frames_processed"),
            "tracks": track_rows[:50],
            "track_count": len(track_rows),
            "peak_objects_per_frame": summary.get("peak_objects_per_frame"),
        },
        "review": {"reviewed_frames": reviewed, "reviewers": {u: n for u, n in reviewers}},
        "evidence_eligible": (not job.is_demo)
        and job.status == "completed"
        and media.purged_at is None,
        "evidence_notes": reasons,
        "limitations": LIMITATIONS,
        "generated": {
            "at": utcnow().isoformat(),
            "by": generated_by.username,
            "software": f"aquadome-dashboard {__version__}",
        },
    }
    payload["generated"]["content_sha256"] = _canonical_hash(
        {k: v for k, v in payload.items() if k != "generated"}
    )
    return payload


def summary_report(
    db: Session,
    user: User,
    date_from: datetime | None,
    date_to: datetime | None,
    tenant_id: str | None,
) -> dict[str, Any]:
    stmt = scoped(select(DetectionJob), DetectionJob, user).where(
        DetectionJob.status == "completed"
    )
    if tenant_id and scope_for(user).all_tenants:
        stmt = stmt.where(DetectionJob.tenant_id == tenant_id)
    if date_from:
        stmt = stmt.where(DetectionJob.created_at >= date_from)
    if date_to:
        stmt = stmt.where(DetectionJob.created_at <= date_to)
    jobs = db.scalars(stmt.order_by(DetectionJob.created_at)).unique().all()
    by_class: Counter[str] = Counter()
    per_day: dict[str, int] = defaultdict(int)
    kinds: Counter[str] = Counter()
    models: Counter[str] = Counter()
    demo = 0
    for j in jobs:
        s = j.summary or {}
        by_class.update(s.get("by_class", {}))
        per_day[j.created_at.date().isoformat()] += int(s.get("objects") or 0)
        kinds[j.media.kind] += 1
        models[j.model.display_name] += 1
        demo += 1 if j.is_demo else 0
    job_ids = [j.id for j in jobs]
    reviewed = (
        db.scalar(
            select(func.count()).select_from(FrameReview).where(FrameReview.job_id.in_(job_ids))
        )
        if job_ids
        else 0
    )
    return {
        "report_type": "detection_summary",
        "schema_version": 1,
        "scope": {
            "tenant": tenant_id or ("all" if scope_for(user).all_tenants else user.tenant_id),
            "from": date_from.isoformat() if date_from else None,
            "to": date_to.isoformat() if date_to else None,
        },
        "totals": {
            "records": len(jobs),
            "objects": sum(by_class.values()),
            "reviewed_frames": reviewed or 0,
            "synthetic_demo_records": demo,
        },
        "by_class": dict(by_class),
        "by_media_kind": dict(kinds),
        "by_model": dict(models),
        "objects_per_day": [{"date": d, "objects": n} for d, n in sorted(per_day.items())],
        "limitations": LIMITATIONS,
        "generated": {
            "at": utcnow().isoformat(),
            "by": user.username,
            "software": f"aquadome-dashboard {__version__}",
        },
    }


# ----------------------------------------------------------------------- printable HTML
_E = html.escape


def render_html(report: dict[str, Any], narrative: dict[str, Any] | None = None) -> str:
    """Self-contained, print-friendly page (use the browser's Print > Save as PDF). All values escaped."""
    r, m, md, res, rev = (
        report["record"],
        report["media"],
        report["model"],
        report["results"],
        report["review"],
    )

    def row(k: str, v: Any) -> str:
        return f"<tr><th>{_E(k)}</th><td>{_E('—' if v in (None, '') else str(v))}</td></tr>"

    classes = (
        "".join(f"<tr><td>{_E(c)}</td><td>{n}</td></tr>" for c, n in res["by_class"].items())
        or "<tr><td colspan=2>No objects detected</td></tr>"
    )
    tracks = "".join(
        f"<tr><td>#{t['track_id']}</td><td>{_E(t['class_name'])}</td><td>{t['observations']}</td>"
        f"<td>{t['first_seen_s']}s – {t['last_seen_s']}s</td><td>{t['mean_confidence']}</td></tr>"
        for t in res["tracks"][:25]
    )
    banner = ""
    if md["is_demo"]:
        banner = '<div class="warn">SYNTHETIC DEMO OUTPUT — not a real detection result and not usable as evidence.</div>'
    elif not report["evidence_eligible"]:
        banner = (
            '<div class="warn">Not evidence-eligible: '
            + _E(" ".join(report["evidence_notes"]))
            + "</div>"
        )
    narr = ""
    if narrative:
        narr = (
            f"<h2>Summary ({_E(narrative['source'])})</h2><p>{_E(narrative['text'])}</p>"
            f'<p class="note">{_E(narrative["disclaimer"])}</p>'
        )
    lim = "".join(f"<li>{_E(x)}</li>" for x in report["limitations"])
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>{_E(r["code"])} detection report</title>
<style>
body{{font:14px/1.5 system-ui,sans-serif;color:#10202e;max-width:860px;margin:2rem auto;padding:0 1rem}}
h1{{font-size:1.5rem;margin:0}} h2{{font-size:1.05rem;margin:1.6rem 0 .4rem;border-bottom:1px solid #cfd8e0}}
table{{border-collapse:collapse;width:100%}} th,td{{text-align:left;padding:.3rem .5rem;border-bottom:1px solid #e3e9ee;vertical-align:top}}
th{{width:34%;color:#47606f;font-weight:600}} .warn{{background:#fff1e0;border:1px solid #e8a04b;padding:.6rem .8rem;margin:1rem 0;font-weight:600}}
.note,.small{{color:#47606f;font-size:12px}} code{{font-size:12px;word-break:break-all}}
@media print{{body{{margin:0}}}}
</style></head><body>
<h1>AquaDome detection report</h1><div class="small">Record {_E(r["code"])} · tenant {_E(r["tenant_id"])} · generated {_E(report["generated"]["at"])} by {_E(report["generated"]["by"])}</div>
{banner}{narr}
<h2>Results</h2><table>{row("Objects", res["objects"])}{row("Detections", res["detections"])}{row("Mean confidence", res["mean_confidence"])}
{row("Frames processed", res["frames_processed"])}{row("Confirmed tracks", res["track_count"])}{row("Peak objects per frame", res["peak_objects_per_frame"])}
{row("Frames reviewed by a person", rev["reviewed_frames"])}</table>
<h2>By class</h2><table><tr><th>Class</th><th>Count</th></tr>{classes}</table>
{"<h2>Tracks</h2><table><tr><th>Track</th><th>Class</th><th>Obs.</th><th>Visible</th><th>Conf.</th></tr>" + tracks + "</table>" if tracks else ""}
<h2>Chain of custody</h2><table>{row("Source file", m["name"])}{row("Media SHA-256", m["sha256"])}{row("Telemetry SHA-256", m["telemetry_sha256"])}
{row("Capture device", m["capture_device_id"])}{row("Pilot certificate", m["pilot_cert_id"])}{row("Hardware tier", m["hardware_tier"])}
{row("Capture time (asserted)", m["captured_at_asserted"])}{row("Drone clock at start (local, unverified tz)", m["device_clock_start"])}
{row("Legal hold", m["legal_hold"])}</table>
<h2>Model</h2><table>{row("Model", md["name"])}{row("License", md["license"])}{row("Version hash", md["version_hash"])}
{row("Parameters", json.dumps(r["params"]))}</table>
<h2>Limitations</h2><ul>{lim}</ul>
<p class="small">Content hash (SHA-256 of the structured report): <code>{_E(report["generated"]["content_sha256"])}</code><br>{_E(report["generated"]["software"])}</p>
</body></html>"""
