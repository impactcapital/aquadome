"""Live feeds: validation, simulated feed lifecycle, MJPEG, WebSocket, snapshot -> record."""

from __future__ import annotations

import time

from .conftest import as_user, make_user, mp4_bytes, upload, wait_done


def test_feed_source_validation(admin):
    base = {"name": "cam", "model_id": "demo-synthetic"}
    assert (
        admin.post(
            "/api/feeds", json={**base, "kind": "rtsp", "source": "rtsp://169.254.169.254/latest"}
        ).status_code
        == 422
    )
    assert (
        admin.post(
            "/api/feeds", json={**base, "kind": "rtsp", "source": "http://example.com/x"}
        ).status_code
        == 422
    )
    assert (
        admin.post("/api/feeds", json={**base, "kind": "device", "source": "0"}).status_code == 403
    )
    assert (
        admin.post(
            "/api/feeds", json={**base, "kind": "media", "source": "does-not-exist"}
        ).status_code
        == 404
    )
    r = admin.post(
        "/api/feeds",
        json={**base, "kind": "rtsp", "source": "rtsp://user:secret@10.0.0.5:8554/drone"},
    )
    assert r.status_code == 201
    assert (
        "secret" not in r.text and "***@" in r.json()["feed"]["source"]
    )  # credentials never echoed


def test_feed_permissions(admin):
    make_user(admin, "agency", "client", "a1")
    make_user(admin, "pilot", "partner", "p1")
    c = as_user(None, admin, "agency")
    assert (
        c.get("/api/feeds").status_code == 200 and c.get("/api/feeds").json()["can_manage"] is False
    )
    assert (
        c.post(
            "/api/feeds", json={"name": "x", "kind": "rtsp", "source": "rtsp://10.0.0.1/x"}
        ).status_code
        == 403
    )
    assert as_user(None, admin, "pilot").get("/api/feeds").status_code == 403


def test_simulated_feed_lifecycle(admin, tmp_path):
    rec = wait_done(
        admin, upload(admin, mp4_bytes(tmp_path, frames=60), name="loop.mp4").json()["record"]["id"]
    )
    feed = admin.post(
        "/api/feeds",
        json={
            "name": "Sim drone",
            "kind": "media",
            "source": rec["media"]["id"],
            "model_id": "demo-synthetic",
            "target_fps": 10,
        },
    ).json()["feed"]
    assert admin.get(f"/api/feeds/{feed['id']}/mjpeg").status_code == 409  # not running yet
    assert admin.post(f"/api/feeds/{feed['id']}/start").status_code == 200
    try:
        for _ in range(60):
            rt = admin.get(f"/api/feeds/{feed['id']}/status").json()["runtime"]
            if rt.get("frames_processed", 0) >= 3:
                break
            time.sleep(0.2)
        assert rt["status"] == "running" and rt["frames_processed"] >= 3 and rt["is_demo"] is True
        assert (
            admin.get(f"/api/feeds/{feed['id']}/frame.jpg").headers["content-type"] == "image/jpeg"
        )

        with admin.stream("GET", f"/api/feeds/{feed['id']}/mjpeg") as resp:
            assert resp.headers["content-type"].startswith("multipart/x-mixed-replace")
            chunk = next(resp.iter_bytes())
            assert b"--frame" in chunk and b"image/jpeg" in chunk

        with admin.websocket_connect(f"/api/feeds/{feed['id']}/ws") as ws:
            msg = ws.receive_json()
            for _ in range(10):
                if "counts" in msg:
                    break
                msg = ws.receive_json()
            assert "counts" in msg and msg["tracks"] is not None and msg["is_demo"] is True

        snap = admin.post(f"/api/feeds/{feed['id']}/snapshot")
        assert snap.status_code == 201, snap.text
        rec2 = wait_done(admin, snap.json()["record"]["id"])
        assert rec2["source"] == "feed" and rec2["status"] == "completed"
    finally:
        assert admin.post(f"/api/feeds/{feed['id']}/stop").status_code == 200
    assert admin.get(f"/api/feeds/{feed['id']}/status").json()["runtime"]["status"] == "stopped"


def test_websocket_rejects_unauthenticated_and_cross_origin(admin, client):
    import pytest
    from starlette.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    feed = admin.post(
        "/api/feeds",
        json={
            "name": "c",
            "kind": "rtsp",
            "source": "rtsp://10.0.0.5/x",
            "model_id": "demo-synthetic",
        },
    ).json()["feed"]
    anon = TestClient(client.app, base_url="http://testserver")
    with pytest.raises(WebSocketDisconnect), anon.websocket_connect(f"/api/feeds/{feed['id']}/ws"):
        pass
    with (
        pytest.raises(WebSocketDisconnect),
        admin.websocket_connect(
            f"/api/feeds/{feed['id']}/ws", headers={"origin": "http://evil.example"}
        ),
    ):
        pass


def test_unreachable_network_feed_reports_error_and_stops_cleanly(admin):
    feed = admin.post(
        "/api/feeds",
        json={
            "name": "dead",
            "kind": "rtsp",
            "source": "rtsp://127.0.0.1:9/none",
            "model_id": "demo-synthetic",
        },
    ).json()["feed"]
    assert admin.post(f"/api/feeds/{feed['id']}/start").status_code == 200
    for _ in range(40):
        rt = admin.get(f"/api/feeds/{feed['id']}/status").json()["runtime"]
        if rt["status"] == "reconnecting":
            break
        time.sleep(0.25)
    assert rt["status"] == "reconnecting" and "Cannot open" in rt["error"]
    admin.post(f"/api/feeds/{feed['id']}/stop")
    assert admin.delete(f"/api/feeds/{feed['id']}").status_code == 200
