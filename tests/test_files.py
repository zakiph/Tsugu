from __future__ import annotations

import io
import time
from pathlib import Path

from tests.conftest import get_csrf_token
from tsugu.db import get_db
from tsugu.storage import cleanup_expired_files
from tsugu.web import format_bytes, format_expiration_option


def test_format_helpers():
    assert format_bytes(0) == "0 B"
    assert format_bytes(512) == "512 B"
    assert format_bytes(1024) == "1 KB"
    assert format_bytes(1536) == "1.5 KB"
    assert format_expiration_option("0") == "Never"
    assert format_expiration_option("1d") == "1 Day"
    assert format_expiration_option("30m") == "30 Minutes"


def test_upload_download_delete_and_extensionless(client, app):
    token = get_csrf_token(client)

    # Extensionless file works
    up = client.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"plain data"), "README"), "expiration": "30m"},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": token},
    )
    assert up.status_code == 200
    data = up.get_json()
    assert data["original_name"] == "README"
    assert data["expiration"] is not None

    # Download works and has security headers
    dl = client.get(f"/f/{data['filename']}")
    assert dl.status_code == 200
    assert dl.data == b"plain data"
    assert dl.headers["X-Content-Type-Options"] == "nosniff"
    assert "default-src 'none'" in dl.headers["Content-Security-Policy"]
    assert "style-src 'unsafe-inline'" in dl.headers["Content-Security-Policy"]

    # Wrong delete password fails
    bad_del = client.post(
        "/api/delete",
        json={"filename": data["filename"], "password": "wrong"},
        headers={"X-CSRF-Token": token},
    )
    assert bad_del.status_code == 403

    # Correct delete password succeeds
    ok_del = client.post(
        "/api/delete",
        json={"filename": data["filename"], "password": data["password"]},
        headers={"X-CSRF-Token": token},
    )
    assert ok_del.status_code == 200
    assert client.get(f"/f/{data['filename']}").status_code == 404


def test_invalid_expiration_rejected(client):
    token = get_csrf_token(client)
    up = client.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"x"), "a.txt"), "expiration": "999w"},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": token},
    )
    assert up.status_code == 400


def test_expired_file_returns_404_and_cleans_up(client, app):
    token = get_csrf_token(client)
    up = client.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"temp"), "temp.txt"), "expiration": "30m"},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": token},
    )
    assert up.status_code == 200
    filename = up.get_json()["filename"]

    # Force expiration in DB
    with app.app_context():
        db = get_db()
        db.execute("UPDATE files SET expires = ? WHERE name = ?", (int(time.time()) - 10, filename))
        db.commit()

    # Serving /f/<filename> immediately rejects and removes expired file
    assert client.get(f"/f/{filename}").status_code == 404
    assert not (Path(app.config["UPLOAD_FOLDER"]) / filename).exists()


def test_cleanup_expired_files_batch(client, app):
    token = get_csrf_token(client)
    up = client.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"temp2"), "temp2.txt"), "expiration": "30m"},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": token},
    )
    filename = up.get_json()["filename"]

    with app.app_context():
        db = get_db()
        db.execute("UPDATE files SET expires = ? WHERE name = ?", (1000, filename))
        db.commit()
        removed = cleanup_expired_files(db, app.config["UPLOAD_FOLDER"], now=2000)
        assert removed == 1
        assert db.execute("SELECT * FROM files WHERE name = ?", (filename,)).fetchone() is None


def test_owned_file_delete_without_client_password(client):
    token = get_csrf_token(client)
    client.post(
        "/api/register",
        json={"username": "alice", "password": "password123"},
        headers={"X-CSRF-Token": token},
    )
    token = get_csrf_token(client)
    up = client.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"owned"), "owned.txt")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": token},
    )
    filename = up.get_json()["filename"]

    # Logged-in owner can delete without passing file password
    r = client.post(
        "/api/delete",
        json={"filename": filename},
        headers={"X-CSRF-Token": token},
    )
    assert r.status_code == 200


def test_parse_size_and_storage_quota_and_suffix_policy(make_app):
    from tsugu.config import parse_size

    assert parse_size("100MB") == 100 * 1024 * 1024
    assert parse_size("1.5KB") == 1536
    assert parse_size("0") is None

    app = make_app(
        config_toml="""
[uploads]
max_total_storage = "20B"
keep_original_name = true
collision_policy = "suffix"
url_prefix = "/s"
filename_length = 10
"""
    )
    c = app.test_client()
    token = get_csrf_token(c)

    # First upload (10 bytes) -> ok, served at /s/...
    r1 = c.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"0123456789"), "dup.txt")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": token},
    )
    assert r1.status_code == 200
    assert r1.get_json()["filename"] == "dup.txt"
    assert "/s/dup.txt" in r1.get_json()["url"]
    assert c.get("/s/dup.txt").status_code == 200

    # Second upload (10 bytes, same name) -> suffix policy produces dup-1.txt
    r2 = c.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"0123456789"), "dup.txt")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": token},
    )
    assert r2.status_code == 200
    assert r2.get_json()["filename"] == "dup-1.txt"

    # Third upload (1 byte) exceeds 20B max_total_storage -> 507
    r3 = c.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"x"), "over.txt")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": token},
    )
    assert r3.status_code == 507


def test_ui_renders_new_controls_and_ui_config(make_app):
    app = make_app(
        config_toml="""
[ui]
corner_image = ""
default_theme = "soft-dark"
show_max_upload_size = false
"""
    )
    c = app.test_client()
    resp = c.get("/")
    assert resp.status_code == 200
    html = resp.data.decode("utf-8")
    assert 'data-default-theme="soft-dark"' in html
    assert 'id="file-search"' in html
    assert 'id="toast-container"' in html
    assert 'id="corner-img"' not in html
    assert "Maximum upload size:" not in html
    assert 'id="login-dialog"' in html
    assert 'id="login-form"' in html

    # Standalone /login route still renders the shared form
    login_resp = c.get("/login")
    assert login_resp.status_code == 200
    assert 'id="login-form"' in login_resp.data.decode("utf-8")


def test_burn_after_download_and_download_counter(client, app):
    token = get_csrf_token(client)

    # Normal file increments download counter on GET (not HEAD)
    up = client.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"counter-data"), "count.txt")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": token},
    )
    assert up.status_code == 200
    fname = up.get_json()["filename"]

    assert client.head(f"/f/{fname}").status_code == 200
    with app.app_context():
        row = get_db().execute("SELECT downloads FROM files WHERE name = ?", (fname,)).fetchone()
        assert row["downloads"] == 0

    dl = client.get(f"/f/{fname}")
    assert dl.status_code == 200
    assert dl.data == b"counter-data"
    with app.app_context():
        row = get_db().execute("SELECT downloads, last_accessed FROM files WHERE name = ?", (fname,)).fetchone()
        assert row["downloads"] == 1
        assert row["last_accessed"] is not None

    # Burn-after-read file: HEAD does not burn; 1st GET returns data & deletes; 2nd GET -> 404
    up_burn = client.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"secret-once"), "secret.txt"), "burn_after_read": "true"},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": token},
    )
    assert up_burn.status_code == 200
    bname = up_burn.get_json()["filename"]
    assert up_burn.get_json()["burn_after_read"] is True

    assert client.head(f"/f/{bname}").status_code == 200
    first_get = client.get(f"/f/{bname}")
    assert first_get.status_code == 200
    assert first_get.data == b"secret-once"
    first_get.close()

    assert client.get(f"/f/{bname}").status_code == 404
    assert not (Path(app.config["UPLOAD_FOLDER"]) / bname).exists()


def test_custom_slug_and_edit_metadata(client):
    token = get_csrf_token(client)

    # Invalid slug -> 400
    bad = client.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"x"), "a.txt"), "slug": "../bad"},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": token},
    )
    assert bad.status_code == 400

    # Valid slug auto-appends extension
    ok = client.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"hello"), "orig.txt"), "slug": "my-note"},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": token},
    )
    assert ok.status_code == 200
    info = ok.get_json()
    assert info["filename"] == "my-note.txt"

    # Duplicate slug -> 409
    dup = client.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"hello2"), "orig2.txt"), "slug": "my-note"},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": token},
    )
    assert dup.status_code == 409

    # Wrong password on PATCH -> 403
    bad_edit = client.patch(
        "/api/files/my-note.txt",
        json={"original_name": "renamed.txt", "password": "wrong"},
        headers={"X-CSRF-Token": token},
    )
    assert bad_edit.status_code == 403

    # Valid password on PATCH updates name, expiration, burn
    good_edit = client.patch(
        "/api/files/my-note.txt",
        json={
            "original_name": "renamed.txt",
            "expiration": "1d",
            "burn_after_read": True,
            "password": info["password"],
        },
        headers={"X-CSRF-Token": token},
    )
    assert good_edit.status_code == 200
    edited = good_edit.get_json()
    assert edited["original_name"] == "renamed.txt"
    assert edited["expires"] is not None
    assert edited["burn_after_read"] is True


def test_chunked_upload_complete_and_abort(client, app):
    token = get_csrf_token(client)
    payload = b"ABCD1234EFGH5678"

    init_r = client.post(
        "/api/upload/init",
        json={"filename": "chunked.bin", "total_size": len(payload), "slug": "chunked-file"},
        headers={"X-CSRF-Token": token},
    )
    assert init_r.status_code == 200
    upload_id = init_r.get_json()["upload_id"]

    c1 = client.post(
        f"/api/upload/chunk/{upload_id}",
        data=payload[:8],
        content_type="application/octet-stream",
        headers={"X-CSRF-Token": token},
    )
    assert c1.status_code == 200
    assert c1.get_json()["received"] == 8

    c2 = client.post(
        f"/api/upload/chunk/{upload_id}",
        data=payload[8:],
        content_type="application/octet-stream",
        headers={"X-CSRF-Token": token},
    )
    assert c2.status_code == 200
    assert c2.get_json()["received"] == len(payload)

    comp = client.post(
        f"/api/upload/complete/{upload_id}",
        headers={"X-CSRF-Token": token},
    )
    assert comp.status_code == 200
    assert comp.get_json()["filename"] == "chunked-file.bin"
    assert client.get("/f/chunked-file.bin").data == payload

    # Abort flow cleans up chunk dir
    init2 = client.post(
        "/api/upload/init",
        json={"filename": "aborted.bin", "total_size": 100},
        headers={"X-CSRF-Token": token},
    )
    uid2 = init2.get_json()["upload_id"]
    ab = client.post(f"/api/upload/abort/{uid2}", headers={"X-CSRF-Token": token})
    assert ab.status_code == 200
    assert not (Path(app.config["DATA_DIR"]) / "chunks" / uid2).exists()


def test_x_accel_rfc5987_and_schema_v1_migration(make_app, tmp_path):
    import sqlite3
    from tsugu.db import ensure_schema

    app = make_app(config_toml='[app]\nx_accel_prefix = "/_protected"\n')
    c = app.test_client()
    token = get_csrf_token(c)
    up = c.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"hi"), "café.txt")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": token},
    )
    fname = up.get_json()["filename"]
    dl = c.get(f"/f/{fname}")
    assert dl.status_code == 200
    assert dl.headers["X-Accel-Redirect"] == f"/_protected/{fname}"
    assert "filename*=UTF-8''" in dl.headers["Content-Disposition"]

    # Simulate v1 database migration
    v1_db = tmp_path / "v1.sqlite"
    conn = sqlite3.connect(v1_db)
    conn.executescript(
        "CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL, password TEXT NOT NULL, created INTEGER NOT NULL);"
        "CREATE TABLE files (id INTEGER PRIMARY KEY AUTOINCREMENT, owner INTEGER, name TEXT UNIQUE NOT NULL, original_name TEXT NOT NULL, type TEXT NOT NULL, size INTEGER NOT NULL, created INTEGER NOT NULL, expires INTEGER, password TEXT NOT NULL);"
        "PRAGMA user_version = 1;"
    )
    conn.close()

    mig_app = make_app(overrides={"DATABASE": str(v1_db)})
    with mig_app.app_context():
        ensure_schema()
        db = get_db()
        assert db.execute("PRAGMA user_version").fetchone()[0] == 4
        file_cols = {r["name"] for r in db.execute("PRAGMA table_info(files)").fetchall()}
        assert {"downloads", "last_accessed", "burn_after_read"} <= file_cols
        user_cols = {r["name"] for r in db.execute("PRAGMA table_info(users)").fetchall()}
        assert "is_admin" in user_cols


def test_login_dialog_hidden_when_disabled_or_logged_in(make_app):
    disabled_app = make_app(
        config_toml="""
[auth]
disable_login = true
"""
    )
    dc = disabled_app.test_client()
    html = dc.get("/").data.decode("utf-8")
    assert 'id="login-dialog"' not in html

    normal_app = make_app()
    nc = normal_app.test_client()
    token = get_csrf_token(nc)
    nc.post(
        "/api/register",
        json={"username": "alice", "password": "password123"},
        headers={"X-CSRF-Token": token},
    )
    logged_in_html = nc.get("/").data.decode("utf-8")
    assert 'id="login-dialog"' not in logged_in_html


def test_per_user_quota_and_symlinks_excluded(make_app, tmp_path):
    from tsugu.storage import add_local_file

    app = make_app(
        config_toml="""
[uploads]
max_total_storage = "25B"
max_user_storage = "15B"
"""
    )

    # Register Alice
    c_alice = app.test_client()
    csrf_a = get_csrf_token(c_alice)
    r_reg_a = c_alice.post(
        "/api/register",
        json={"username": "alice", "password": "password123"},
        headers={"X-CSRF-Token": csrf_a},
    )
    assert r_reg_a.status_code == 200
    csrf_a = get_csrf_token(c_alice)

    # Add a 100-byte symlink owned by Alice; it must NOT count toward quotas
    local_file = tmp_path / "big_symlinked.bin"
    local_file.write_bytes(b"X" * 100)
    with app.app_context():
        db = get_db()
        alice_id = db.execute("SELECT id FROM users WHERE username = 'alice'").fetchone()["id"]
        added = add_local_file(db, local_file, app.config, owner_id=alice_id, copy=False)
        assert added["is_symlink"] is True

    # Alice uploads 10 bytes -> 200 (10B <= 15B user, 10B <= 25B total)
    u1 = c_alice.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"0123456789"), "a1.bin")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": csrf_a},
    )
    assert u1.status_code == 200

    # Alice uploads 6 more bytes -> 507 User storage quota exceeded (10 + 6 = 16 > 15)
    u2 = c_alice.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"123456"), "a2.bin")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": csrf_a},
    )
    assert u2.status_code == 507
    assert "User storage quota exceeded." in u2.get_json()["message"]

    # Chunked upload init for Alice also enforces per-user quota
    u_init = c_alice.post(
        "/api/upload/init",
        json={"filename": "chunk.bin", "total_size": 6},
        headers={"X-CSRF-Token": csrf_a},
    )
    assert u_init.status_code == 507
    assert "User storage quota exceeded." in u_init.get_json()["message"]

    # Bob registers and uploads 10 bytes -> 200 (Bob 10B <= 15B, total 20B <= 25B)
    c_bob = app.test_client()
    csrf_b = get_csrf_token(c_bob)
    assert c_bob.post(
        "/api/register",
        json={"username": "bobby", "password": "password123"},
        headers={"X-CSRF-Token": csrf_b},
    ).status_code == 200
    csrf_b = get_csrf_token(c_bob)

    b1 = c_bob.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"abcdefghij"), "b1.bin")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": csrf_b},
    )
    assert b1.status_code == 200

    # Bob uploads 6 bytes -> 507 Server storage quota exceeded (total 26B > 25B, even though Bob 16B > 15B;
    # test 5B -> 200 then 1B -> 507, or check total limit before user limit: 20+6=26 > 25)
    b_over_total = c_bob.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"123456"), "b2.bin")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": csrf_b},
    )
    assert b_over_total.status_code == 507
    assert "Server storage quota exceeded." in b_over_total.get_json()["message"]

    # Anonymous upload is only bounded by max_total_storage (5 bytes fits: 20 + 5 = 25)
    c_anon = app.test_client()
    csrf_anon = get_csrf_token(c_anon)
    anon_ok = c_anon.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"12345"), "anon.bin")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": csrf_anon},
    )
    assert anon_ok.status_code == 200


def test_max_user_files_and_anonymous_caps_and_slug_policy(make_app):
    app = make_app(
        config_toml="""
[uploads]
max_file_size = "1KB"
max_user_files = 2
anonymous_max_file_size = "10B"
anonymous_max_expiration = "1d"
allow_custom_slug = "users"
file_cache_max_age = "1h"
"""
    )

    # Guest sees 10B max upload size & no "0"/"2w" options on /
    c_anon = app.test_client()
    home_anon = c_anon.get("/").data.decode("utf-8")
    assert "Maximum upload size: 10 B" in home_anon
    assert 'value="2w"' not in home_anon
    assert 'value="0"' not in home_anon

    csrf_anon = get_csrf_token(c_anon)

    # Guest exceeding anonymous_max_file_size -> 413
    too_big = c_anon.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"X" * 11), "big.txt")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": csrf_anon},
    )
    assert too_big.status_code == 413

    # Guest using custom slug when allow_custom_slug = "users" -> 403
    slug_denied = c_anon.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"ok"), "a.txt"), "slug": "guestslug"},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": csrf_anon},
    )
    assert slug_denied.status_code == 403

    # Guest requesting expiration > anonymous_max_expiration ("2w" or "0") -> 400
    bad_exp = c_anon.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"ok"), "a.txt"), "expiration": "2w"},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": csrf_anon},
    )
    assert bad_exp.status_code == 400

    # Guest omitting expiration is automatically capped to 1d (expires is not None)
    anon_ok = c_anon.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"ok"), "a.txt")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": csrf_anon},
    )
    assert anon_ok.status_code == 200
    anon_data = anon_ok.get_json()
    assert anon_data["expiration"] is not None

    # Normal download includes Cache-Control: public, max-age=3600
    dl = c_anon.get(f"/f/{anon_data['filename']}")
    assert dl.status_code == 200
    assert dl.headers.get("Cache-Control") == "public, max-age=3600"

    # Registered user gets full 100B limit, can use custom slugs, and is capped at max_user_files=2
    c_user = app.test_client()
    csrf_u = get_csrf_token(c_user)
    c_user.post(
        "/api/register",
        json={"username": "alice", "password": "password123"},
        headers={"X-CSRF-Token": csrf_u},
    )
    csrf_u = get_csrf_token(c_user)

    u1 = c_user.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"X" * 20), "u1.txt"), "slug": "alice-one"},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": csrf_u},
    )
    assert u1.status_code == 200

    # Burn-after-read file keeps Cache-Control: no-store even when file_cache_max_age is set
    u2 = c_user.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"burn"), "u2.txt"), "burn_after_read": "true"},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": csrf_u},
    )
    assert u2.status_code == 200
    burn_dl = c_user.get(f"/f/{u2.get_json()['filename']}")
    assert burn_dl.headers.get("Cache-Control") == "no-store"
    burn_dl.close()

    # Re-add second file, then third file hits max_user_files = 2 -> 507
    assert c_user.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"two"), "u2b.txt")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": csrf_u},
    ).status_code == 200
    u3 = c_user.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"three"), "u3.txt")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": csrf_u},
    )
    assert u3.status_code == 507
    assert "User file count limit exceeded." in u3.get_json()["message"]


def test_custom_favicon_route(make_app, tmp_path):
    icon_file = tmp_path / "custom.ico"
    icon_file.write_bytes(b"ICO-DATA")
    app = make_app(
        config_toml=f"""
[ui]
favicon = "{icon_file}"
"""
    )
    c = app.test_client()
    assert b'href="/favicon.ico"' in c.get("/").data
    fav_r = c.get("/favicon.ico")
    assert fav_r.status_code == 200
    assert fav_r.data == b"ICO-DATA"
