"""Input guards: CJIS scope tripwire, upload sniffing, name sanitization.

The CJIS guard is a best-effort *tripwire*, not a compliance control. It exists to
stop CJI (criminal-justice information) from being typed into free-text fields of
the analytics tier by accident. The architectural boundary (flags and evidence
packages cross to law enforcement; CJI never comes back) is what keeps this tier
out of CJIS scope.
"""

from __future__ import annotations

import re
import unicodedata

from fastapi import HTTPException

from ..settings import get_settings

_CJI_KEY_PATTERN = re.compile(
    r"(ncic|fcic|criminal[_ -]?history|rap[_ -]?sheet|ssn|social[_ -]?security|"
    r"driver'?s?[_ -]?licen[sc]e|dl[_ -]?number|date[_ -]?of[_ -]?birth|\bdob\b|"
    r"fingerprint|biometric|arrest|warrant|booking)",
    re.IGNORECASE,
)
_SSN_VALUE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_NCIC_VALUE = re.compile(r"\b(?:NCIC|FCIC)\b", re.IGNORECASE)


def assert_no_cji(**fields: str | None) -> None:
    """Reject requests whose field names or values look like CJI."""
    if not get_settings().cjis_scope_guard:
        return
    for key, value in fields.items():
        if _CJI_KEY_PATTERN.search(key):
            raise HTTPException(
                422,
                f"Field '{key}' looks like criminal-justice information. The analytics tier "
                "must not ingest CJI; deliver flags across the CJIS boundary instead.",
            )
        if value and (_SSN_VALUE.search(value) or _NCIC_VALUE.search(value)):
            raise HTTPException(
                422,
                f"Field '{key}' appears to contain CJI or personal identifiers and was refused "
                "(CJIS scope guard).",
            )


# ---------------------------------------------------------------------------- uploads
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi"}
TELEMETRY_EXTS = {".srt"}


def sniff_kind(head: bytes) -> str | None:
    """Identify image/video from magic bytes (never trust the filename or Content-Type)."""
    if head.startswith(b"\xff\xd8\xff"):
        return "image"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image"
    if head[4:8] == b"ftyp":
        return "video"
    if head.startswith(b"\x1aE\xdf\xa3"):  # Matroska / WebM
        return "video"
    if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return "video"
    return None


_MIME_BY_EXT = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".mkv": "video/x-matroska",
    ".webm": "video/webm",
    ".avi": "video/x-msvideo",
}


def mime_for_ext(ext: str) -> str:
    return _MIME_BY_EXT.get(ext.lower(), "application/octet-stream")


def safe_display_name(name: str | None, fallback: str = "upload") -> str:
    """Strip path components and control characters; keep it short and readable."""
    base = (name or fallback).replace("\\", "/").split("/")[-1]
    base = unicodedata.normalize("NFKC", base)
    base = "".join(ch for ch in base if ch.isprintable() and ch not in '<>:"|?*')
    base = base.strip(". ") or fallback
    return base[:200]


_SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")


def validate_tenant_slug(tenant_id: str) -> str:
    tenant_id = tenant_id.strip().lower()
    if not _SLUG.match(tenant_id):
        raise HTTPException(
            422, "tenant_id must be 2-63 chars: lowercase letters, digits, '-' or '_'"
        )
    return tenant_id
