from __future__ import annotations

import io
import time
import tomllib
from pathlib import Path

from werkzeug.security import generate_password_hash

from tests.conftest import get_csrf_token
from tsugu.db import get_db


def _create_user(app, username: str, password: str, is_admin: bool) -> int:
    with app.app_context():
        db = get_db()
        cur = db.execute(
            "INSERT INTO users (username, password, created, is_admin) VALUES (?, ?, ?, ?)",
            (username, generate_password_hash(password), int(time.time()), 1 if is_admin else 0),
        )
        db.commit()
        return int(cur.lastrowid)


def _login(client, username: str, password: str) -> str:
    token = get_csrf_token(client)
    r = client.post(
        "/api/login",
        json={"username": username, "password": password},
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 200
    return get_csrf_token(client)


def test_admin_access_layers(make_app):
    app = make_app()
    _create_user(app, "adminuser", "password123", is_admin=True)
    _create_user(app, "normaluser", "password123", is_admin=False)

    c = app.test_client()

    # 1. Public IP -> 404 (even if not logged in)
    assert c.get("/admin", environ_base={"REMOTE_ADDR": "203.0.113.5"}).status_code == 404
    assert c.get("/api/admin/overview", environ_base={"REMOTE_ADDR": "203.0.113.5"}).status_code == 404

    # 2. Local IP + unauthenticated -> 302 to /login on /admin, 401 on API
    r_web = c.get("/admin")
    assert r_web.status_code == 302
    assert r_web.headers["Location"].endswith("/login")
    assert c.get("/api/admin/overview").status_code == 401

    # 3. Local IP + non-admin -> 403
    _login(c, "normaluser", "password123")
    assert b'id="to-admin"' not in c.get("/").data
    assert c.get("/admin").status_code == 403
    assert c.get("/api/admin/overview").status_code == 403

    # 4. Local IP + admin -> 200 and Admin link visible on /
    c.post("/api/logout", headers={"X-CSRF-Token": get_csrf_token(c)})
    _login(c, "adminuser", "password123")
    assert b'id="to-admin"' in c.get("/").data
    assert c.get("/admin").status_code == 200
    ov = c.get("/api/admin/overview")
    assert ov.status_code == 200
    assert ov.get_json()["stats"]["users"] == 2

    # 5. Public IP blocked even with valid admin session
    assert c.get("/admin", environ_base={"REMOTE_ADDR": "203.0.113.5"}).status_code == 404


def test_admin_disabled_when_networks_empty(make_app):
    app = make_app(
        config_toml="""
[security]
admin_allowed_networks = []
"""
    )
    _create_user(app, "adminuser", "password123", is_admin=True)
    c = app.test_client()
    _login(c, "adminuser", "password123")
    assert c.get("/admin").status_code == 404
    assert c.get("/api/admin/overview").status_code == 404


def test_admin_config_invites_users_files_and_doctor(make_app):
    app = make_app()
    admin_id = _create_user(app, "adminuser", "password123", is_admin=True)
    normal_id = _create_user(app, "normaluser", "password123", is_admin=False)

    # Normal user uploads a file
    c_norm = app.test_client()
    norm_csrf = _login(c_norm, "normaluser", "password123")
    up = c_norm.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"owned-by-normal"), "norm.txt")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": norm_csrf},
    )
    assert up.status_code == 200
    norm_fname = up.get_json()["filename"]

    # Admin logs in
    c = app.test_client()
    csrf = _login(c, "adminuser", "password123")

    # Live config update + TOML persistence
    cfg_resp = c.post(
        "/api/admin/config",
        json={
            "title": "TSUGU-CUSTOM",
            "registration_mode": "invite",
            "max_file_size": "50MB",
            "max_user_storage": "5MB",
            "max_user_files": "25",
            "anonymous_max_file_size": "10MB",
            "anonymous_max_expiration": "6h",
            "allow_custom_slug": "users",
            "stale_chunk_age": "12h",
            "file_cache_max_age": "1d",
            "upload_rate_limit": "15",
            "upload_rate_window": "30",
            "robots_disallow": False,
            "low_disk_threshold": "2GB",
            "low_disk_cooldown": "12h",
            "smtp_host": "smtp.example.test",
            "smtp_port": 587,
            "smtp_use_tls": True,
            "smtp_username": "bot@example.test",
            "smtp_password": "super-secret-pass",
            "email_from": "bot@example.test",
            "email_to": "admin@example.test",
            "default_theme": "soft-dark",
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert cfg_resp.status_code == 200
    saved_path = Path(cfg_resp.get_json()["config_path"])
    assert saved_path.is_file()
    parsed = tomllib.loads(saved_path.read_text(encoding="utf-8"))
    assert parsed["app"]["title"] == "TSUGU-CUSTOM"
    assert parsed["auth"]["registration_mode"] == "invite"
    assert parsed["uploads"]["max_file_size"] == "50MB"
    assert parsed["uploads"]["max_user_storage"] == "5MB"
    assert parsed["uploads"]["max_user_files"] == 25
    assert parsed["uploads"]["anonymous_max_file_size"] == "10MB"
    assert parsed["uploads"]["anonymous_max_expiration"] == "6h"
    assert parsed["uploads"]["allow_custom_slug"] == "users"
    assert parsed["uploads"]["stale_chunk_age"] == "12h"
    assert parsed["uploads"]["file_cache_max_age"] == "1d"
    assert parsed["security"]["upload_rate_limit"] == 15
    assert parsed["security"]["robots_disallow"] is False
    assert parsed["notifications"]["low_disk_threshold"] == "2GB"
    assert parsed["notifications"]["smtp_password"] == "super-secret-pass"
    assert b"TSUGU-CUSTOM" in c.get("/").data

    ov_after = c.get("/api/admin/overview").get_json()
    assert ov_after["config"]["editable"]["max_user_storage"] == "5MB"
    assert ov_after["config"]["editable"]["max_user_files"] == 25
    assert ov_after["config"]["editable"]["allow_custom_slug"] == "users"
    assert ov_after["config"]["editable"]["robots_disallow"] is False
    assert ov_after["config"]["editable"]["smtp_password"] == ""
    assert ov_after["config"]["editable"]["smtp_password_set"] is True
    assert ov_after["config"]["readonly"]["version"] == "2.0.0"
    assert ov_after["config"]["readonly"]["email_configured"] is True
    assert isinstance(ov_after["config"]["readonly"]["uptime_seconds"], int)
    assert "total_downloads" in ov_after["stats"]
    assert "active_invites" in ov_after["stats"]
    assert "api_tokens" in ov_after["stats"]
    assert len(ov_after["type_breakdown"]) == 1
    assert ov_after["warnings"] == []
    normal_entry = next(u for u in ov_after["users"] if u["id"] == normal_id)
    assert normal_entry["storage_used"] == len(b"owned-by-normal")

    # Saving again with blank smtp_password preserves the existing secret
    assert c.post(
        "/api/admin/config",
        json={"smtp_password": ""},
        headers={"X-CSRF-Token": csrf},
    ).status_code == 200
    assert app.config["SMTP_PASSWORD"] == "super-secret-pass"

    # Invites create & delete
    inv_r = c.post(
        "/api/admin/invites",
        json={"max_uses": 3, "expires": "1d"},
        headers={"X-CSRF-Token": csrf},
    )
    assert inv_r.status_code == 201
    inv_id = inv_r.get_json()["id"]
    assert c.delete(f"/api/admin/invites/{inv_id}", headers={"X-CSRF-Token": csrf}).status_code == 200

    # Admin cannot demote or delete self -> 400
    assert c.patch(
        f"/api/admin/users/{admin_id}",
        json={"is_admin": False},
        headers={"X-CSRF-Token": csrf},
    ).status_code == 400
    assert c.delete(f"/api/admin/users/{admin_id}", headers={"X-CSRF-Token": csrf}).status_code == 400

    # Admin can delete another user's file and delete/promote user
    assert c.delete(f"/api/admin/files/{norm_fname}", headers={"X-CSRF-Token": csrf}).status_code == 200
    assert c.patch(
        f"/api/admin/users/{normal_id}",
        json={"is_admin": True},
        headers={"X-CSRF-Token": csrf},
    ).status_code == 200
    assert c.delete(f"/api/admin/users/{normal_id}", headers={"X-CSRF-Token": csrf}).status_code == 200

    # Doctor endpoint
    orphan = Path(app.config["UPLOAD_FOLDER"]) / "stray.bin"
    orphan.write_bytes(b"x")
    doc = c.post("/api/admin/doctor", json={"fix": True}, headers={"X-CSRF-Token": csrf})
    assert doc.status_code == 200
    assert doc.get_json()["orphaned_files"] == 1
    assert not orphan.exists()
