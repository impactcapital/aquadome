"""The pre-existing pipeline endpoints are now authenticated and tenant-scoped."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from .conftest import ADMIN_PW, USER_PW


@pytest.fixture()
def legacy(tmp_path, monkeypatch):
    monkeypatch.setenv("AQUADOME_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("AQUADOME_BOOTSTRAP_ADMIN_PASSWORD", ADMIN_PW)
    monkeypatch.setenv("AQUADOME_API_SECRET_KEY", "k" * 48)
    monkeypatch.setenv("AQUADOME_ENVIRONMENT", "dev")
    from aquadome.dashboard.core.security import login_throttle
    from aquadome.dashboard.settings import reset_settings_cache

    reset_settings_cache()
    login_throttle.reset()
    from aquadome.api.main import app

    with TestClient(app, base_url="http://testserver") as c:
        yield c
    from aquadome.dashboard.services import inference

    inference.runner.shutdown()
    reset_settings_cache()


def test_health_is_open_everything_else_needs_login(legacy):
    assert legacy.get("/health/").status_code == 200
    assert legacy.get("/entities/?tenant_id=t1").status_code == 401
    assert legacy.get("/reports/marine_patrol?tenant_id=t1").status_code == 401
    assert (
        legacy.post(
            "/flights/ingest", data={"capture_device_id": "x", "tenant_id": "t1"}
        ).status_code
        == 401
    )
    assert legacy.get("/").status_code == 200  # the dashboard UI is served from the same app


def test_client_cannot_read_other_tenants_via_query_param(legacy):
    r = legacy.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW})
    legacy.headers["X-CSRF-Token"] = r.json()["csrf_token"]
    assert legacy.get("/entities/?tenant_id=anything").status_code == 200  # staff: all tenants
    legacy.post(
        "/api/users",
        json={"username": "agency", "role": "client", "tenant_id": "agency-a", "password": USER_PW},
    )

    c = TestClient(legacy.app, base_url="http://testserver")
    body = c.post("/api/auth/login", json={"username": "agency", "password": USER_PW}).json()
    c.headers["X-CSRF-Token"] = body["csrf_token"]
    c.post("/api/auth/password", json={"current_password": USER_PW, "new_password": USER_PW + "x"})
    assert c.get("/entities/?tenant_id=agency-b").status_code == 403
    assert c.get("/entities/?tenant_id=agency-a").status_code == 200
    assert c.get("/reports/marine_patrol?tenant_id=agency-b").status_code == 403
    assert (
        c.post(
            "/flights/ingest", data={"capture_device_id": "x", "tenant_id": "agency-a"}
        ).status_code
        == 403
    )  # read-only role
