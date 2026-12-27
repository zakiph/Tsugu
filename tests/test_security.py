from __future__ import annotations

import io
from tests.conftest import get_csrf_token


def test_csrf_required_on_api_posts(client):
    # Missing CSRF token -> 403
    r = client.post("/api/logout")
    assert r.status_code == 403

    r = client.post("/api/register", json={"username": "alice", "password": "password123"})
    assert r.status_code == 403


def test_html_and_svg_forced_attachment_and_csp(client):
    token = get_csrf_token(client)
    for name, body in [("xss.html", b"<script>alert(1)</script>"), ("pic.svg", b"<svg/>")]:
        up = client.post(
            "/api/upload",
            data={"file": (io.BytesIO(body), name)},
            content_type="multipart/form-data",
            headers={"X-CSRF-Token": token},
        )
        assert up.status_code == 200
        fname = up.get_json()["filename"]
        dl = client.get(f"/f/{fname}")
        assert dl.status_code == 200
        assert "attachment" in dl.headers.get("Content-Disposition", "")
        assert dl.headers.get("X-Content-Type-Options") == "nosniff"
        assert "default-src 'none'" in dl.headers.get("Content-Security-Policy", "")
        assert "style-src 'unsafe-inline'" in dl.headers.get("Content-Security-Policy", "")


def test_login_network_restriction_ignores_spoofed_xff(make_app):
    app = make_app(
        config_toml="""
[security]
login_allowed_networks = ["10.0.0.0/8"]
trusted_proxies = 0
"""
    )
    c = app.test_client()

    # Default remote_addr in Flask test client is 127.0.0.1, which is NOT in 10.0.0.0/8.
    # Spoofing X-Forwarded-For must NOT bypass this when trusted_proxies = 0.
    r = c.get("/login", headers={"X-Forwarded-For": "10.0.0.5"})
    assert r.status_code == 403

    r = c.post("/api/login", json={"username": "a", "password": "b"}, headers={"X-Forwarded-For": "10.0.0.5"})
    assert r.status_code == 403

    # Direct remote_addr inside 10.0.0.0/8 is allowed
    r = c.get("/login", environ_base={"REMOTE_ADDR": "10.1.2.3"})
    assert r.status_code == 200


def test_extension_whitelist_and_keep_original_name_collision(make_app):
    app = make_app(
        config_toml="""
[uploads]
file_extensions = ["txt"]
keep_original_name = true
"""
    )
    c = app.test_client()
    token = get_csrf_token(c)

    # Disallowed extension
    r = c.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"exe"), "bad.exe")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 400

    # Allowed extension
    r = c.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"ok"), "notes.txt")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 200
    assert r.get_json()["filename"] == "notes.txt"

    # Collision -> 409
    r = c.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"ok2"), "notes.txt")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 409


def test_login_rate_limiting(make_app):
    app = make_app(
        config_toml="""
[security]
login_rate_limit = 2
login_rate_window = 60
"""
    )
    c = app.test_client()
    token = get_csrf_token(c)

    for _ in range(2):
        r = c.post(
            "/api/login",
            json={"username": "nobody", "password": "wrongpassword"},
            headers={"X-CSRF-Token": token},
        )
        assert r.status_code == 401

    r = c.post(
        "/api/login",
        json={"username": "nobody", "password": "wrongpassword"},
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 429
    assert "Retry-After" in r.headers


def test_api_token_auth_bypasses_csrf(app):
    from tsugu.db import get_db
    from tsugu.security import generate_api_token
    from werkzeug.security import generate_password_hash
    import time

    with app.app_context():
        db = get_db()
        cur = db.execute(
            "INSERT INTO users (username, password, created) VALUES (?, ?, ?)",
            ("tokuser", generate_password_hash("password123"), int(time.time())),
        )
        uid = cur.lastrowid
        raw_token, prefix, token_hash = generate_api_token()
        db.execute(
            "INSERT INTO api_tokens (user_id, name, token_hash, prefix, created) VALUES (?, ?, ?, ?, ?)",
            (uid, "cli", token_hash, prefix, int(time.time())),
        )
        db.commit()

    c = app.test_client()

    # Invalid token -> 401
    bad = c.get("/api/list", headers={"Authorization": "Bearer tsu_invalid"})
    assert bad.status_code == 401

    # Valid Bearer token uploads and deletes without CSRF token
    up = c.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"via-token"), "token.txt")},
        content_type="multipart/form-data",
        headers={"Authorization": f"Bearer {raw_token}"},
    )
    assert up.status_code == 200
    fname = up.get_json()["filename"]

    listed = c.get("/api/list", headers={"Authorization": f"Bearer {raw_token}"})
    assert listed.status_code == 200
    assert len(listed.get_json()["files"]) == 1

    deleted = c.post(
        "/api/delete",
        json={"filename": fname},
        headers={"Authorization": f"Bearer {raw_token}"},
    )
    assert deleted.status_code == 200


def test_browser_token_management_endpoints(client):
    token = get_csrf_token(client)
    assert client.get("/api/tokens").status_code == 401

    client.post(
        "/api/register",
        json={"username": "tokowner", "password": "password123"},
        headers={"X-CSRF-Token": token},
    )
    token = get_csrf_token(client)

    created = client.post(
        "/api/tokens",
        json={"name": "my-laptop"},
        headers={"X-CSRF-Token": token},
    )
    assert created.status_code == 201
    tok_data = created.get_json()
    assert tok_data["token"].startswith("tsu_")

    listed = client.get("/api/tokens")
    assert listed.status_code == 200
    assert len(listed.get_json()["tokens"]) == 1
    assert listed.get_json()["tokens"][0]["name"] == "my-laptop"

    revoked = client.delete(
        f"/api/tokens/{tok_data['id']}",
        headers={"X-CSRF-Token": token},
    )
    assert revoked.status_code == 200
    assert client.get("/api/tokens").get_json()["tokens"] == []


def test_upload_rate_limiting(make_app):
    app = make_app(
        config_toml="""
[security]
upload_rate_limit = 2
upload_rate_window = 60
"""
    )
    c = app.test_client()
    token = get_csrf_token(c)

    for idx in range(2):
        r = c.post(
            "/api/upload",
            data={"file": (io.BytesIO(b"ok"), f"f{idx}.txt")},
            content_type="multipart/form-data",
            headers={"X-CSRF-Token": token},
        )
        assert r.status_code == 200

    blocked = c.post(
        "/api/upload/init",
        json={"filename": "f3.txt", "total_size": 2},
        headers={"X-CSRF-Token": token},
    )
    assert blocked.status_code == 429
    assert "Retry-After" in blocked.headers


def test_robots_disallow_and_allow(make_app):
    app_block = make_app()
    cb = app_block.test_client()
    rb = cb.get("/robots.txt")
    assert rb.status_code == 200
    assert b"Disallow: /" in rb.data

    tok = get_csrf_token(cb)
    up = cb.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"hi"), "hi.txt")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": tok},
    )
    dl = cb.get(f"/f/{up.get_json()['filename']}")
    assert dl.headers.get("X-Robots-Tag") == "noindex, nofollow"

    app_allow = make_app(config_toml="[security]\nrobots_disallow = false\n")
    ca = app_allow.test_client()
    ra = ca.get("/robots.txt")
    assert ra.status_code == 200
    assert b"Allow: /" in ra.data
    tok_a = get_csrf_token(ca)
    up_a = ca.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"hi"), "hi.txt")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": tok_a},
    )
    dl_a = ca.get(f"/f/{up_a.get_json()['filename']}")
    assert "X-Robots-Tag" not in dl_a.headers
