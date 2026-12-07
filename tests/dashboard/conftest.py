"""Shared fixtures: an isolated dashboard app per test (temp data dir, fresh DB)."""

from __future__ import annotations

import io
import time

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

ADMIN_PW = "Correct-Horse-Battery-9"
USER_PW = "Another-Strong-Passphrase-7"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("AQUADOME_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("AQUADOME_BOOTSTRAP_ADMIN_PASSWORD", ADMIN_PW)
    monkeypatch.setenv("AQUADOME_API_SECRET_KEY", "k" * 48)
    monkeypatch.setenv("AQUADOME_ENVIRONMENT", "dev")
    monkeypatch.setenv("AQUADOME_REPORT_LLM_ENABLED", "false")
    from aquadome.dashboard.core.security import login_throttle
    from aquadome.dashboard.settings import reset_settings_cache

    reset_settings_cache()
    login_throttle.reset()
    from aquadome.dashboard.app import create_app

    with TestClient(create_app(), base_url="http://testserver") as c:
        yield c
    from aquadome.dashboard.services import inference, registry

    inference.runner.shutdown()
    registry.pool.evict()
    reset_settings_cache()


def login(client: TestClient, username: str, password: str) -> dict:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    client.headers["X-CSRF-Token"] = r.json()["csrf_token"]
    return r.json()


@pytest.fixture()
def admin(client):
    login(client, "admin", ADMIN_PW)
    return client


def make_user(admin_client: TestClient, username: str, role: str, tenant: str = "aquadome") -> None:
    r = admin_client.post(
        "/api/users",
        json={
            "username": username,
            "role": role,
            "tenant_id": tenant,
            "password": USER_PW,
            "display_name": username.title(),
        },
    )
    assert r.status_code == 201, r.text


def as_user(app_client: TestClient, base: TestClient, username: str):
    """A second, independent client (own cookie jar) logged in as ``username``."""
    c = TestClient(base.app, base_url="http://testserver")
    r = c.post("/api/auth/login", json={"username": username, "password": USER_PW})
    assert r.status_code == 200, r.text
    body = r.json()
    if body["user"]["must_change_password"]:
        c.headers["X-CSRF-Token"] = body["csrf_token"]
        r2 = c.post(
            "/api/auth/password", json={"current_password": USER_PW, "new_password": USER_PW + "x"}
        )
        assert r2.status_code == 200, r2.text
        c.headers["X-CSRF-Token"] = r2.json()["csrf_token"]
    else:
        c.headers["X-CSRF-Token"] = body["csrf_token"]
    return c


def jpeg_bytes(w: int = 640, h: int = 480, color=(180, 120, 40)) -> bytes:
    img = np.full((h, w, 3), color, np.uint8)
    cv2.rectangle(img, (100, 100), (260, 180), (255, 255, 255), -1)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return buf.tobytes()


def mp4_bytes(tmp_path, frames: int = 40, w: int = 320, h: int = 240, fps: int = 10) -> bytes:
    path = tmp_path / "clip.mp4"
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
    for i in range(frames):
        img = np.full((h, w, 3), (90, 110, 60), np.uint8)
        x = 20 + i * 4
        cv2.rectangle(img, (x, 100), (x + 50, 130), (240, 240, 240), -1)
        vw.write(img)
    vw.release()
    return path.read_bytes()


def wait_done(c: TestClient, record_id: str, timeout: float = 30.0) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        rec = c.get(f"/api/records/{record_id}").json()["record"]
        if rec["status"] in ("completed", "failed", "canceled"):
            return rec
        time.sleep(0.15)
    raise AssertionError("record did not finish in time")


def upload(c: TestClient, data: bytes, name: str = "scene.jpg", **form):
    return c.post(
        "/api/records",
        files={"file": (name, io.BytesIO(data), "application/octet-stream")},
        data=form,
    )
