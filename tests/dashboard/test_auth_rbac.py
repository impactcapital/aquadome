"""Authentication, CSRF, RBAC and tenant isolation."""

from __future__ import annotations

from fastapi.testclient import TestClient

from .conftest import ADMIN_PW, as_user, jpeg_bytes, login, make_user, upload, wait_done


def test_login_flow_and_me(client):
    assert client.get("/api/auth/me").status_code == 401
    r = client.post("/api/auth/login", json={"username": "admin", "password": "wrong-password-123"})
    assert r.status_code == 401
    body = login(client, "admin", ADMIN_PW)
    assert body["user"]["role"] == "admin"
    me = client.get("/api/auth/me").json()["user"]
    assert "users:manage" in me["permissions"]
    assert "aq_session" in client.cookies


def test_login_throttle_locks_out(client):
    for _ in range(5):
        assert (
            client.post(
                "/api/auth/login", json={"username": "admin", "password": "nope-nope-nope"}
            ).status_code
            == 401
        )
    r = client.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW})
    assert r.status_code == 429


def test_csrf_required_for_cookie_auth(admin):
    token = admin.headers.pop("X-CSRF-Token")
    r = admin.post("/api/users", json={"username": "x1", "role": "client", "tenant_id": "t1"})
    assert r.status_code == 403 and "CSRF" in r.text
    admin.headers["X-CSRF-Token"] = token
    r = admin.post("/api/users", json={"username": "x1y", "role": "client", "tenant_id": "t1"})
    assert r.status_code == 201
    assert len(r.json()["temporary_password"]) >= 12


def test_bearer_token_needs_no_csrf(client):
    token = client.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW}).json()[
        "access_token"
    ]
    fresh = TestClient(client.app, base_url="http://testserver")
    r = fresh.post(
        "/api/users",
        headers={"Authorization": f"Bearer {token}"},
        json={"username": "api-user", "role": "analyst", "tenant_id": "aquadome"},
    )
    assert r.status_code == 201


def test_must_change_password_blocks_api(admin):
    r = admin.post(
        "/api/users", json={"username": "newbie", "role": "analyst", "tenant_id": "aquadome"}
    )
    temp = r.json()["temporary_password"]
    c = TestClient(admin.app, base_url="http://testserver")
    lr = c.post("/api/auth/login", json={"username": "newbie", "password": temp}).json()
    c.headers["X-CSRF-Token"] = lr["csrf_token"]
    assert c.get("/api/records").status_code == 403
    assert c.get("/api/auth/me").status_code == 200
    r = c.post("/api/auth/password", json={"current_password": temp, "new_password": "short"})
    assert r.status_code == 422
    r = c.post(
        "/api/auth/password",
        json={"current_password": temp, "new_password": "A-brand-new-passphrase-1"},
    )
    assert r.status_code == 200
    c.headers["X-CSRF-Token"] = r.json()["csrf_token"]
    assert c.get("/api/records").status_code == 200


def test_role_permissions(admin):
    make_user(admin, "carlos", "analyst")
    make_user(admin, "agency", "client", "miami-marine-patrol")
    make_user(admin, "pilot", "partner", "spexi-pilots")
    client_user = as_user(None, admin, "agency")
    assert client_user.get("/api/users").status_code == 403
    assert client_user.get("/api/admin/audit").status_code == 403
    assert upload(client_user, jpeg_bytes()).status_code == 403  # clients are read-only
    assert client_user.get("/api/records").status_code == 200
    assert client_user.put("/api/models/defaults", json={"confidence": 0.5}).status_code == 403
    partner = as_user(None, admin, "pilot")
    assert partner.get("/api/users").status_code == 403
    assert partner.get("/api/feeds").status_code == 403


def test_tenant_isolation_between_clients_and_partners(admin):
    make_user(admin, "agency-a", "client", "agency-a")
    make_user(admin, "agency-b", "client", "agency-b")
    make_user(admin, "pilot-a", "partner", "agency-a")
    make_user(admin, "pilot-a2", "partner", "agency-a")

    pilot = as_user(None, admin, "pilot-a")
    r = upload(pilot, jpeg_bytes(), tenant_id="agency-b")
    assert r.status_code == 403  # cannot upload into another tenant
    r = upload(pilot, jpeg_bytes())
    assert r.status_code == 201, r.text
    rec = r.json()["record"]
    assert rec["tenant_id"] == "agency-a"
    wait_done(pilot, rec["id"])

    # same tenant client sees it; other tenant client gets 404 (not 403)
    assert as_user(None, admin, "agency-a").get(f"/api/records/{rec['id']}").status_code == 200
    other = as_user(None, admin, "agency-b")
    assert other.get(f"/api/records/{rec['id']}").status_code == 404
    assert other.get("/api/records").json()["total"] == 0
    assert other.get(f"/api/records/{rec['id']}/media").status_code == 404
    # a different partner in the same tenant must not see this partner's record
    assert as_user(None, admin, "pilot-a2").get(f"/api/records/{rec['id']}").status_code == 404
    # staff see everything
    assert admin.get(f"/api/records/{rec['id']}").status_code == 200


def test_cannot_demote_or_disable_self_or_last_admin(admin):
    me = admin.get("/api/auth/me").json()["user"]
    assert admin.patch(f"/api/users/{me['id']}", json={"role": "analyst"}).status_code == 422
    assert admin.patch(f"/api/users/{me['id']}", json={"is_active": False}).status_code == 422


def test_disabling_user_revokes_sessions(admin):
    make_user(admin, "temp-user", "analyst")
    c = as_user(None, admin, "temp-user")
    assert c.get("/api/records").status_code == 200
    uid = next(
        u["id"] for u in admin.get("/api/users").json()["items"] if u["username"] == "temp-user"
    )
    assert admin.patch(f"/api/users/{uid}", json={"is_active": False}).status_code == 200
    assert c.get("/api/records").status_code == 401


def test_cjis_guard_rejects_cji_in_notes(admin):
    r = upload(admin, jpeg_bytes(), notes="subject SSN 123-45-6789 NCIC hit")
    assert r.status_code == 422 and "CJI" in r.text or "CJIS" in r.text
