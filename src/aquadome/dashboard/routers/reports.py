"""Reports: per-record evidence summary, tenant detection summary, optional AI narrative."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from ..core.audit import audit
from ..core.orm import User
from ..core.security import DbSession, Perm, has_perm, require
from ..schemas import NarrativeRequest
from ..services import narrative, reports
from .records import get_job

router = APIRouter(prefix="/reports", tags=["reports"])
Reader = Depends(require(Perm.REPORTS))
AiReader = Depends(require(Perm.REPORTS, Perm.REPORTS_AI))

_HTML_CSP = "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"


def _dt(value: str | None, end: bool = False) -> datetime | None:
    if not value:
        return None
    try:
        d = datetime.fromisoformat(value).replace(tzinfo=UTC)
    except ValueError as exc:
        raise HTTPException(422, "Dates must be ISO-8601 (YYYY-MM-DD)") from exc
    return d.replace(hour=23, minute=59, second=59) if end and len(value) <= 10 else d


@router.get("/summary")
def summary(
    request: Request,
    db: DbSession,
    user: User = Reader,
    date_from: str | None = None,
    date_to: str | None = None,
    tenant_id: str | None = None,
) -> dict[str, Any]:
    report = reports.summary_report(db, user, _dt(date_from), _dt(date_to, end=True), tenant_id)
    audit(db, user, "report.summary", "report", "", {"from": date_from, "to": date_to}, request)
    db.commit()
    return {"report": report}


@router.post("/summary/narrative")
def summary_narrative(
    body: NarrativeRequest,
    request: Request,
    db: DbSession,
    user: User = AiReader,
    date_from: str | None = None,
    date_to: str | None = None,
    tenant_id: str | None = None,
) -> dict[str, Any]:
    report = reports.summary_report(db, user, _dt(date_from), _dt(date_to, end=True), tenant_id)
    result = narrative.generate(report, body.audience)
    audit(db, user, "report.narrative", "report", "", {"source": result["source"]}, request)
    db.commit()
    return {"narrative": result, "report": report}


@router.get("/records/{job_id}")
def record_report(
    job_id: str, request: Request, db: DbSession, user: User = Reader
) -> dict[str, Any]:
    job = get_job(db, user, job_id)
    report = reports.record_report(db, job, user)
    audit(
        db,
        user,
        "report.record",
        "record",
        job.code,
        {"sha256": report["generated"]["content_sha256"]},
        request,
    )
    db.commit()
    return {"report": report}


@router.get("/records/{job_id}/html", response_class=HTMLResponse)
def record_report_html(
    job_id: str,
    request: Request,
    db: DbSession,
    user: User = Reader,
    with_narrative: bool = Query(default=False),
) -> HTMLResponse:
    job = get_job(db, user, job_id)
    report = reports.record_report(db, job, user)
    narr: dict[str, Any] | None = None
    if with_narrative:
        if not has_perm(user, Perm.REPORTS_AI):
            raise HTTPException(403, "Your role does not allow AI summaries")
        narr = narrative.generate(report, "agency")
    audit(db, user, "report.record_html", "record", job.code, {"narrative": bool(narr)}, request)
    db.commit()
    return HTMLResponse(
        reports.render_html(report, narr), headers={"Content-Security-Policy": _HTML_CSP}
    )


@router.post("/records/{job_id}/narrative")
def record_narrative(
    job_id: str, body: NarrativeRequest, request: Request, db: DbSession, user: User = AiReader
) -> dict[str, Any]:
    job = get_job(db, user, job_id)
    report = reports.record_report(db, job, user)
    result = narrative.generate(report, body.audience)
    audit(
        db,
        user,
        "report.narrative",
        "record",
        job.code,
        {"source": result["source"], "model": result["model"]},
        request,
    )
    db.commit()
    return {"narrative": result, "report": report}
