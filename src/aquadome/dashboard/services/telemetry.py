"""DJI-style SRT sidecar parsing for per-frame platform position.

This is deliberately small: it extracts platform lat/lon/altitude over time so the
dashboard can attach the *sensor position* to each detection. It does not project
pixels to ground coordinates; reports label geolocation as platform position.
The raw sidecar's SHA-256 is the chain-of-custody hash for the telemetry.
"""

from __future__ import annotations

import bisect
import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

_TIMECODE = re.compile(
    r"(\d+):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d+):(\d{2}):(\d{2})[,.](\d{1,3})"
)
_LAT = re.compile(r"\blat(?:itude)?\s*:\s*(-?\d+(?:\.\d+)?)", re.IGNORECASE)
_LON = re.compile(r"\blon(?:gitude)?\s*:\s*(-?\d+(?:\.\d+)?)", re.IGNORECASE)
_ALT = re.compile(r"\b(?:rel_alt|altitude|abs_alt)\s*:\s*(-?\d+(?:\.\d+)?)", re.IGNORECASE)
_WALL = re.compile(r"(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2}(?:\.\d+)?)")


@dataclass
class TelemetryTrack:
    times_s: list[float] = field(default_factory=list)
    lat: list[float] = field(default_factory=list)
    lon: list[float] = field(default_factory=list)
    alt_m: list[float | None] = field(default_factory=list)
    # Wall-clock text from the SRT. DJI writes the drone's *local* clock with no timezone,
    # so it is kept verbatim and never presented as UTC.
    device_clock_start: str | None = None
    sha256: str = ""

    def __len__(self) -> int:
        return len(self.times_s)

    @property
    def median_altitude_m(self) -> float | None:
        vals = sorted(a for a in self.alt_m if a is not None)
        return vals[len(vals) // 2] if vals else None

    def at(self, t_s: float) -> tuple[float, float, float | None] | None:
        """Nearest-sample platform position for video time ``t_s``."""
        if not self.times_s:
            return None
        i = bisect.bisect_left(self.times_s, t_s)
        if i == 0:
            j = 0
        elif i == len(self.times_s):
            j = i - 1
        else:
            j = i if abs(self.times_s[i] - t_s) < abs(self.times_s[i - 1] - t_s) else i - 1
        return self.lat[j], self.lon[j], self.alt_m[j]


class TelemetryError(ValueError):
    pass


def _seconds(h: str, m: str, s: str, ms: str) -> float:
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000.0


def parse_srt(path: Path) -> TelemetryTrack:
    raw_bytes = path.read_bytes()
    text = raw_bytes.decode("utf-8", errors="replace")
    track = TelemetryTrack(sha256=hashlib.sha256(raw_bytes).hexdigest())

    for block in re.split(r"\r?\n\r?\n", text):
        tc = _TIMECODE.search(block)
        lat, lon = _LAT.search(block), _LON.search(block)
        if not (tc and lat and lon):
            continue
        la, lo = float(lat.group(1)), float(lon.group(1))
        if not (-90 <= la <= 90 and -180 <= lo <= 180) or (la == 0 and lo == 0):
            continue
        alt = _ALT.search(block)
        track.times_s.append(_seconds(*tc.groups()[:4]))
        track.lat.append(la)
        track.lon.append(lo)
        track.alt_m.append(float(alt.group(1)) if alt else None)
        if track.device_clock_start is None and (wall := _WALL.search(block)):
            track.device_clock_start = f"{wall.group(1)} {wall.group(2)}"

    if not track.times_s:
        raise TelemetryError(
            "No parseable GPS samples found in the SRT file (expected DJI-style "
            "'latitude: ... longitude: ...' entries with timecodes)."
        )
    return track
