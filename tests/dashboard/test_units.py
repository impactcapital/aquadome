"""Pure-logic units: tracker, tiling, telemetry, guards, license gate, scrypt."""

from __future__ import annotations

import numpy as np
import pytest
from fastapi import HTTPException

from aquadome.dashboard.core import guards
from aquadome.dashboard.core.security import hash_password, verify_password
from aquadome.dashboard.services import registry
from aquadome.dashboard.services.detectors import RawDetections
from aquadome.dashboard.services.telemetry import TelemetryError, parse_srt
from aquadome.dashboard.services.tiling import class_aware_nms, predict_tiled, tile_origins
from aquadome.dashboard.services.tracker import IoUTracker, iou_matrix


def test_iou_matrix_basics():
    a = np.array([[0, 0, 10, 10]], np.float32)
    b = np.array([[0, 0, 10, 10], [5, 0, 15, 10], [20, 20, 30, 30]], np.float32)
    iou = iou_matrix(a, b)[0]
    assert iou[0] == pytest.approx(1.0)
    assert iou[1] == pytest.approx(1 / 3, abs=1e-3)
    assert iou[2] == 0.0


def test_tracker_keeps_identity_for_moving_box_and_new_id_for_new_object():
    tr = IoUTracker(high_thresh=0.5, min_hits=2)
    ids_seen = []
    for step in range(12):
        x = 10 + step * 4
        boxes = np.array([[x, 50, x + 40, 80]], np.float32)
        ids_seen.append(tr.update(boxes, np.array([0.9]), ["Vessel"])[0])
    assert len(set(ids_seen)) == 1 and ids_seen[0] > 0
    # a second, far-away object gets a different id while the first continues
    boxes = np.array([[10 + 12 * 4, 50, 10 + 12 * 4 + 40, 80], [300, 200, 340, 230]], np.float32)
    ids = tr.update(boxes, np.array([0.9, 0.9]), ["Vessel", "Vessel"])
    assert ids[0] == ids_seen[0] and ids[1] != ids[0]


def test_tracker_survives_short_gap_and_low_confidence_rescue():
    tr = IoUTracker(high_thresh=0.5, max_misses=5)
    box = np.array([[10, 10, 50, 40]], np.float32)
    first = tr.update(box, np.array([0.9]), ["Vessel"])[0]
    for _ in range(3):  # three empty frames
        tr.update(np.zeros((0, 4)), np.zeros((0,)), [])
    again = tr.update(box, np.array([0.9]), ["Vessel"])[0]
    assert again == first
    rescued = tr.update(box, np.array([0.2]), ["Vessel"])[
        0
    ]  # low-confidence detection rescues the track
    assert rescued == first


def test_tracker_drops_low_confidence_orphans():
    tr = IoUTracker(high_thresh=0.5)
    ids = tr.update(np.array([[0, 0, 10, 10]], np.float32), np.array([0.2]), ["Vessel"])
    assert ids == [-1]


def test_tile_origins_cover_the_whole_length():
    starts = tile_origins(3840, 1024, 0.2)
    assert starts[0] == 0 and starts[-1] == 3840 - 1024
    assert tile_origins(800, 1024, 0.2) == [0]


def test_predict_tiled_offsets_boxes_and_merges_duplicates():
    img = np.zeros((2048, 2048, 3), np.uint8)

    def fake(crop):  # detects a 20px box at the top-left of every tile
        return RawDetections(
            np.array([[5, 5, 25, 25]], np.float32), np.array([0.9], np.float32), ["boat"]
        )

    det = predict_tiled(fake, img, tile=1024, overlap=0.2)
    assert len(det) >= 4
    assert (det.boxes[:, 0] >= 0).all() and det.boxes[:, 2].max() <= 2048
    dup = RawDetections(
        np.array([[0, 0, 10, 10], [1, 1, 11, 11]], np.float32),
        np.array([0.9, 0.8], np.float32),
        ["boat", "boat"],
    )
    assert len(class_aware_nms(dup, 0.5)) == 1


def test_parse_srt_new_and_old_dji_formats(tmp_path):
    new = tmp_path / "a.SRT"
    new.write_text(
        '1\n00:00:00,000 --> 00:00:00,033\n<font size="28">SrtCnt : 1, DiffTime : 33ms\n2026-11-02 14:03:22.123\n'
        "[iso : 100] [latitude: 25.7617] [longitude: -80.1918] [rel_alt: 42.5 abs_alt: 44.1]</font>\n\n"
        "2\n00:00:01,000 --> 00:00:01,033\n[latitude: 25.7619] [longitude: -80.1920] [rel_alt: 43.0 abs_alt: 44.6]\n\n"
    )
    t = parse_srt(new)
    assert len(t) == 2 and t.device_clock_start == "2026-11-02 14:03:22.123"
    lat, lon, alt = t.at(0.9)
    assert (lat, lon) == (25.7619, -80.1920) and alt == 43.0
    assert len(t.sha256) == 64
    bad = tmp_path / "b.srt"
    bad.write_text("1\n00:00:00,000 --> 00:00:00,033\nno gps here\n\n")
    with pytest.raises(TelemetryError):
        parse_srt(bad)


def test_cji_guard_blocks_keys_and_values():
    with pytest.raises(HTTPException):
        guards.assert_no_cji(ssn="x")
    with pytest.raises(HTTPException):
        guards.assert_no_cji(notes="see 123-45-6789")
    guards.assert_no_cji(notes="Anchored vessel near Dinner Key, sunny")


def test_sniffing_and_names():
    assert guards.sniff_kind(b"\xff\xd8\xff\xe0" + b"0" * 12) == "image"
    assert guards.sniff_kind(b"\x00\x00\x00\x18ftypmp42" + b"0" * 4) == "video"
    assert guards.sniff_kind(b"MZ\x90\x00") is None
    assert guards.safe_display_name("../../etc/passwd") == "passwd"
    assert guards.safe_display_name("a\x00b<c>.jpg") == "abc.jpg"


def test_license_gate():
    for lic in ("AGPL-3.0", "GPL-3.0-only", "PML-1.0", "CC-BY-NC-4.0", "SSPL-1.0", "Surya Rail-M"):
        assert not registry.license_allowed(lic), lic
    for lic in ("Apache-2.0", "MIT", "BSD-3-Clause", "n/a"):
        assert registry.license_allowed(lic), lic


def test_scrypt_roundtrip_and_salt():
    h1, h2 = hash_password("Sup3r-secret-pass!"), hash_password("Sup3r-secret-pass!")
    assert (
        h1 != h2 and verify_password("Sup3r-secret-pass!", h1) and not verify_password("wrong", h1)
    )
    assert not verify_password("x", "not-a-hash")
