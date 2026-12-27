from __future__ import annotations

import io
from tests.conftest import get_csrf_token


def test_register_login_logout_flow(client):
    token = get_csrf_token(client)

    # Validation checks
    r = client.post(
        "/api/register",
        json={"username": "ab", "password": "password123"},
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 400

    r = client.post(
        "/api/register",
        json={"username": "alice", "password": "short"},
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 400

    # Register
    r = client.post(
        "/api/register",
        json={"username": "alice", "password": "password123"},
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 200

    # Duplicate username -> 409 (refresh CSRF token after session rotation)
    token = get_csrf_token(client)
    r = client.post(
        "/api/register",
        json={"username": "alice", "password": "password123"},
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 409

    # Logout (need fresh CSRF token after session rotation on register)
    token = get_csrf_token(client)
    r = client.post("/api/logout", headers={"X-CSRF-Token": token})
    assert r.status_code == 200

    # Wrong password -> 401
    token = get_csrf_token(client)
    r = client.post(
        "/api/login",
        json={"username": "alice", "password": "wrongpassword"},
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 401

    # Valid login -> 200
    r = client.post(
        "/api/login",
        json={"username": "alice", "password": "password123"},
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 200

    # /api/list works when logged in
    r = client.get("/api/list")
    assert r.status_code == 200
    assert r.get_json()["files"] == []


def test_claim_anonymous_files_requires_matching_password(client):
    token = get_csrf_token(client)

    # Upload anonymous file
    up = client.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"hello world"), "hello.txt")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": token},
    )
    assert up.status_code == 200
    file_info = up.get_json()

    # Register attacker with wrong password for the anonymous file -> should NOT claim
    r = client.post(
        "/api/register",
        json={
            "username": "attacker",
            "password": "password123",
            "files": [{"name": file_info["filename"], "password": "wrong"}],
        },
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 200
    assert client.get("/api/list").get_json()["files"] == []

    # Logout and register real owner with matching password -> SHOULD claim
    token = get_csrf_token(client)
    client.post("/api/logout", headers={"X-CSRF-Token": token})
    token = get_csrf_token(client)
    r = client.post(
        "/api/register",
        json={
            "username": "realowner",
            "password": "password123",
            "files": [{"name": file_info["filename"], "password": file_info["password"]}],
        },
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 200
    owned = client.get("/api/list").get_json()["files"]
    assert len(owned) == 1
    assert owned[0]["name"] == file_info["filename"]


def test_disable_registration_and_anonymous_redirect(make_app):
    app = make_app(
        config_toml="""
[uploads]
allow_anonymous_upload = false

[auth]
registration_mode = "closed"
"""
    )
    c = app.test_client()

    # Index redirects to /login when anonymous upload disabled
    r = c.get("/")
    assert r.status_code == 302
    assert r.headers["Location"].endswith("/login")

    token = get_csrf_token(c)
    r = c.post(
        "/api/register",
        json={"username": "alice", "password": "password123"},
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 403

    r = c.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"nope"), "nope.txt")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 401


def test_invite_only_registration(make_app):
    import time
    from tsugu.db import get_db

    app = make_app(
        config_toml="""
[auth]
registration_mode = "invite"
"""
    )
    c = app.test_client()

    # ?invite= pre-fills #invite-code
    page = c.get("/login?invite=TESTCODE")
    assert page.status_code == 200
    assert b'id="invite-code"' in page.data
    assert b'value="TESTCODE"' in page.data

    token = get_csrf_token(c)

    # Missing invite code -> 400
    r = c.post(
        "/api/register",
        json={"username": "alice", "password": "password123"},
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 400

    # Invalid invite code -> 403
    r = c.post(
        "/api/register",
        json={"username": "alice", "password": "password123", "invite_code": "NOPE"},
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 403

    now = int(time.time())
    with app.app_context():
        db = get_db()
        db.execute(
            "INSERT INTO invites (code, max_uses, uses, created, expires) VALUES (?, ?, 0, ?, NULL)",
            ("SINGLEUSE1", 1, now),
        )
        db.execute(
            "INSERT INTO invites (code, max_uses, uses, created, expires) VALUES (?, ?, 0, ?, ?)",
            ("EXPIRED1", 1, now - 100, now - 10),
        )
        db.commit()

    # Validation error (short username) must NOT consume the invite
    r = c.post(
        "/api/register",
        json={"username": "ab", "password": "password123", "invite_code": "SINGLEUSE1"},
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 400

    # Valid registration consumes single-use invite
    r = c.post(
        "/api/register",
        json={"username": "alice", "password": "password123", "invite_code": "SINGLEUSE1"},
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 200

    # Reusing exhausted invite -> 403
    token = get_csrf_token(c)
    r = c.post(
        "/api/register",
        json={"username": "bobuser", "password": "password123", "invite_code": "SINGLEUSE1"},
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 403

    # Expired invite -> 403
    r = c.post(
        "/api/register",
        json={"username": "bobuser", "password": "password123", "invite_code": "EXPIRED1"},
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 403
