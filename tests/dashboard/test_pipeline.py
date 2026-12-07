"""Upload -> detect -> track -> export, model gating, retention."""

from __future__ import annotations

import csv
import io
import json

import pytest

from .conftest import jpeg_bytes, mp4_bytes, upload, wait_done


def test_image_record_end_to_end(admin):
    r = upload(admin, jpeg_bytes(), name="dinner-key.jpg", notes="calm water")
    assert r.status_code == 201, r.text
    rec = r.json()["record"]
    assert (
        rec["code"].startswith("DET-")
        and rec["is_demo"] is True
        and rec["media"]["kind"] == "image"
    )
    done = wait_done(admin, rec["id"])
    assert done["status"] == "completed", done
    assert done["summary"]["objects"] >= 1
    d = admin.get(f"/api/records/{rec['id']}/detections").json()
    assert d["is_demo"] is True and d["frames"] and d["frames"][0]["frame_index"] == 0
    box = d["frames"][0]["detections"][0]
    assert 0 <= box["x1"] < box["x2"] <= d["width"]
    assert (
        admin.get(f"/api/records/{rec['id']}/frame/0.jpg").headers["content-type"] == "image/jpeg"
    )
    assert admin.get(f"/api/records/{rec['id']}/media").status_code == 200


def test_video_record_tracks_and_exports(admin, tmp_path):
    r = upload(admin, mp4_bytes(tmp_path), name="flight.mp4", video_stride="2")
    assert r.status_code == 201, r.text
    rec = wait_done(admin, r.json()["record"]["id"])
    assert rec["status"] == "completed", rec
    s = rec["summary"]
    assert s["kind"] == "video" and s["frames_processed"] >= 15 and s["tracks"] >= 1
    tracks = admin.get(f"/api/records/{rec['id']}/tracks").json()
    assert tracks["confirmed"] >= 1 and all(
        t["hits"] >= 2 for t in tracks["tracks"] if t["confirmed"]
    )
    # exports
    csv_text = admin.get(f"/api/records/{rec['id']}/export?format=csv").text
    rows = list(csv.DictReader(io.StringIO(csv_text)))
    assert rows and rows[0]["record_code"] == rec["code"] and rows[0]["is_demo"] == "True"
    js = admin.get(f"/api/records/{rec['id']}/export?format=json").json()
    assert js["record"]["code"] == rec["code"] and len(js["detections"]) == len(rows)
    gj = json.loads(admin.get(f"/api/records/{rec['id']}/export?format=geojson").text)
    assert gj["type"] == "FeatureCollection" and gj["properties"]["synthetic_demo"] is True
    fr = admin.get(f"/api/records/{rec['id']}/frame/4.jpg")
    assert fr.status_code == 200
    assert admin.get(f"/api/records/{rec['id']}/frame/99999.jpg").status_code == 404


def test_telemetry_sidecar_adds_sensor_positions_and_hash(admin, tmp_path):
    srt = (
        b"1\n00:00:00,000 --> 00:00:00,100\n[latitude: 25.7617] [longitude: -80.1918] [rel_alt: 50.0]\n\n"
        b"2\n00:00:02,000 --> 00:00:02,100\n[latitude: 25.7620] [longitude: -80.1921] [rel_alt: 51.0]\n\n"
    )
    r = admin.post(
        "/api/records",
        files={
            "file": ("f.mp4", io.BytesIO(mp4_bytes(tmp_path)), "video/mp4"),
            "telemetry": ("f.SRT", io.BytesIO(srt), "text/plain"),
        },
        data={"hardware_tier": "blue_uas", "pilot_cert_id": "FAA-1234567"},
    )
    assert r.status_code == 201, r.text
    media = r.json()["record"]["media"]
    assert (
        media["telemetry_sha256"]
        and media["telemetry_frames"] == 2
        and media["hardware_tier"] == "blue_uas"
    )
    rec = wait_done(admin, r.json()["record"]["id"])
    assert rec["summary"]["telemetry"] is True
    gj = json.loads(admin.get(f"/api/records/{rec['id']}/export?format=geojson").text)
    assert gj["features"] and gj["features"][0]["geometry"]["coordinates"][0] == pytest.approx(
        -80.1918, abs=1e-3
    )


def test_rejects_disguised_and_oversized_files(admin, tmp_path):
    r = upload(admin, b"MZ\x90\x00 this is an exe", name="evil.jpg")
    assert r.status_code == 415
    r = upload(admin, b"hello", name="notes.txt")
    assert r.status_code == 415
    r = upload(admin, b"\xff\xd8\xff\xe0" + b"\x00" * 64, name="corrupt.jpg")
    assert r.status_code == 422
    assert not list((tmp_path / "data" / "media").glob(".incoming-*")), (
        "temp files must be cleaned up"
    )


def test_rerun_cancel_delete(admin):
    rec = upload(admin, jpeg_bytes()).json()["record"]
    wait_done(admin, rec["id"])
    rr = admin.post(f"/api/records/{rec['id']}/rerun", json={"confidence": 0.8})
    assert rr.status_code == 201 and rr.json()["record"]["params"]["confidence"] == 0.8
    wait_done(admin, rr.json()["record"]["id"])
    assert (
        admin.delete(f"/api/records/{rr.json()['record']['id']}").json()["media_removed"] is False
    )  # media shared
    assert admin.delete(f"/api/records/{rec['id']}").json()["media_removed"] is True
    assert admin.get(f"/api/records/{rec['id']}").status_code == 404


def test_list_filters_and_counts(admin):
    for n in ("alpha.jpg", "bravo.jpg"):
        wait_done(
            admin,
            upload(admin, jpeg_bytes(color=(10 + len(n), 90, 90)), name=n).json()["record"]["id"],
        )
    r = admin.get("/api/records?q=alpha").json()
    assert r["total"] == 1 and r["counts"]["completed"] == 1
    assert admin.get("/api/records?kind=video").json()["total"] == 0
    assert admin.get("/api/records?status=completed&limit=1").json()["items"].__len__() == 1


def test_blocked_models_cannot_be_used(admin):
    r = upload(admin, jpeg_bytes(), model_id="ultralytics-yolo26n")
    assert r.status_code == 403 and "AGPL" in r.text
    r = upload(admin, jpeg_bytes(), model_id="rfdetr-2xlarge")
    assert r.status_code == 403 and "PML" in r.text
    assert admin.patch("/api/models/ultralytics-yolov8n", json={"enabled": True}).status_code == 403
    assert admin.patch("/api/models/rfdetr-xlarge", json={"role": "default"}).status_code == 403
    assert (
        admin.put(
            "/api/models/defaults", json={"default_model_id": "ultralytics-yolo11n"}
        ).status_code
        == 403
    )
    models = {m["id"]: m for m in admin.get("/api/models").json()["items"]}
    assert (
        models["ultralytics-yolo26n"]["license_status"] == "blocked"
        and models["ultralytics-yolo26n"]["usable"] is False
    )
    assert "weights_path" not in json.dumps(models)


def test_rfdetr_models_report_missing_dependency_clearly(admin):
    r = upload(admin, jpeg_bytes(), model_id="rfdetr-small-coco")
    assert r.status_code == 503 and "rfdetr" in r.text


def test_model_compare_runs_demo_and_reports_errors(admin):
    r = admin.post(
        "/api/models/compare",
        files={"image": ("x.jpg", io.BytesIO(jpeg_bytes()), "image/jpeg")},
        data={
            "model_ids": "demo-synthetic,rfdetr-small-coco,ultralytics-yolo26n",
            "confidence": "0.3",
        },
    )
    assert r.status_code == 200, r.text
    res = {x["model_id"]: x for x in r.json()["results"]}
    assert res["demo-synthetic"]["objects"] >= 1 and res["demo-synthetic"]["is_demo"]
    assert "rfdetr" in res["rfdetr-small-coco"]["error"]
    assert "AGPL" in res["ultralytics-yolo26n"]["error"]


def test_inference_defaults_roundtrip_and_audit(admin):
    r = admin.put("/api/models/defaults", json={"confidence": 0.55, "iou": 0.6})
    assert r.status_code == 200 and r.json()["confidence"] == 0.55
    rec = upload(admin, jpeg_bytes()).json()["record"]
    assert rec["params"]["confidence"] == 0.55
    audit = admin.get("/api/admin/audit?action=models.").json()
    assert any(e["action"] == "models.defaults_updated" for e in audit["items"])


def test_retention_purge_and_legal_hold(admin):
    from datetime import timedelta

    from aquadome.dashboard.core.db import session_scope
    from aquadome.dashboard.core.orm import MediaAsset, utcnow

    a = upload(admin, jpeg_bytes(color=(1, 2, 3))).json()["record"]
    b = upload(admin, jpeg_bytes(color=(9, 8, 7))).json()["record"]
    wait_done(admin, a["id"])
    wait_done(admin, b["id"])
    assert (
        admin.patch(
            f"/api/admin/media/{b['media']['id']}/legal-hold", json={"legal_hold": True}
        ).status_code
        == 200
    )
    with session_scope() as db:
        for m in db.query(MediaAsset).all():
            m.expires_at = utcnow() - timedelta(days=1)
    assert admin.post("/api/admin/retention/purge").json()["purged"] == 1
    assert admin.get(f"/api/records/{a['id']}/media").status_code == 410  # purged
    assert admin.get(f"/api/records/{b['id']}/media").status_code == 200  # legal hold kept it
    assert admin.get(f"/api/records/{a['id']}").json()["record"]["media"]["purged"] is True
