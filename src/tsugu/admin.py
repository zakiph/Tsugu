from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Any

from flask import Blueprint, current_app, g, render_template, request, session

from tsugu.config import (
    _parse_expiration_options,
    _parse_extensions,
    format_duration_setting,
    format_size_setting,
    normalize_expiration_cap,
    parse_duration_seconds,
    parse_positive_int,
    parse_size,
    save_config_to_toml,
    validate_config,
)
from tsugu.db import get_db
from tsugu.notifications import is_email_configured, send_email
from tsugu.storage import build_file_url, delete_file_record, run_doctor


bp = Blueprint("admin", __name__)


def _acting_user_id() -> int | None:
    api_uid = getattr(g, "api_user_id", None)
    if api_uid is not None:
        return int(api_uid)
    sess_uid = session.get("user_id")
    return int(sess_uid) if sess_uid is not None else None


@bp.route("/admin")
def admin_page():
    return render_template("admin.html")


@bp.route("/api/admin/overview", methods=("GET",))
def admin_overview():
    db = get_db()
    now = int(time.time())
    upload_folder = Path(current_app.config["UPLOAD_FOLDER"])

    users = db.execute(
        "SELECT u.id, u.username, u.is_admin, u.created, COUNT(f.id) AS file_count "
        "FROM users u LEFT JOIN files f ON f.owner = u.id "
        "GROUP BY u.id ORDER BY u.id ASC"
    ).fetchall()

    files = db.execute(
        "SELECT f.id, f.owner, f.name, f.original_name, f.type, f.size, f.created, f.expires, f.downloads, f.burn_after_read, "
        "u.username AS owner_name "
        "FROM files f LEFT JOIN users u ON f.owner = u.id "
        "ORDER BY f.created DESC"
    ).fetchall()

    invites = db.execute(
        "SELECT i.id, i.code, i.max_uses, i.uses, i.created, i.expires, u.username AS creator "
        "FROM invites i LEFT JOIN users u ON i.created_by = u.id "
        "ORDER BY i.id DESC"
    ).fetchall()

    token_count = int(db.execute("SELECT COUNT(*) AS cnt FROM api_tokens").fetchone()["cnt"])

    total_size = 0
    symlink_size = 0
    symlink_count = 0
    broken_symlinks = 0
    total_downloads = 0
    expiring_files = 0
    burn_files = 0
    user_storage: dict[int, int] = {}
    type_totals: dict[str, dict[str, int]] = {}
    for f in files:
        target = upload_folder / f["name"]
        sz = int(f["size"])
        total_downloads += int(f["downloads"])
        if f["expires"] is not None:
            expiring_files += 1
        if f["burn_after_read"]:
            burn_files += 1
        ftype = (f["type"] or "bin").lower()
        t_entry = type_totals.setdefault(ftype, {"count": 0, "size": 0})
        t_entry["count"] += 1
        t_entry["size"] += sz

        if target.is_symlink():
            symlink_count += 1
            symlink_size += sz
            if not target.exists():
                broken_symlinks += 1
        else:
            total_size += sz
            if f["owner"] is not None:
                uid = int(f["owner"])
                user_storage[uid] = user_storage.get(uid, 0) + sz

    type_breakdown = [
        {"type": k, "count": v["count"], "size": v["size"]}
        for k, v in sorted(type_totals.items(), key=lambda kv: (kv[1]["size"], kv[1]["count"]), reverse=True)[:6]
    ]
    active_invites = sum(
        1
        for i in invites
        if (i["expires"] is None or i["expires"] > now)
        and (i["max_uses"] <= 0 or i["uses"] < i["max_uses"])
    )
    disk = shutil.disk_usage(upload_folder)

    import tsugu

    started_at = current_app.extensions.get("started_at", time.time())
    uptime_seconds = max(0, int(time.time() - float(started_at)))
    cleanup_thread = current_app.extensions.get("cleanup_thread")
    cleanup_running = bool(cleanup_thread and cleanup_thread.is_alive())
    warnings = validate_config(current_app, log=False)

    c = current_app.config
    config_payload = {
        "editable": {
            "title": c.get("TITLE", "TSUGU"),
            "subtitle": c.get("SUBTITLE", ""),
            "description": c.get("DESCRIPTION", ""),
            "scheme": c.get("SCHEME", "http"),
            "domain": c.get("DOMAIN", "localhost:5000"),
            "max_file_size": format_size_setting(c.get("MAX_CONTENT_LENGTH")),
            "max_total_storage": format_size_setting(c.get("MAX_TOTAL_STORAGE")),
            "max_user_storage": format_size_setting(c.get("MAX_USER_STORAGE")),
            "max_user_files": int(c.get("MAX_USER_FILES") or 0),
            "anonymous_max_file_size": format_size_setting(c.get("ANONYMOUS_MAX_FILE_SIZE")),
            "anonymous_max_expiration": c.get("ANONYMOUS_MAX_EXPIRATION") or "0",
            "allow_custom_slug": c.get("ALLOW_CUSTOM_SLUG", "all"),
            "stale_chunk_age": format_duration_setting(c.get("STALE_CHUNK_AGE")),
            "file_cache_max_age": format_duration_setting(c.get("FILE_CACHE_MAX_AGE")),
            "min_free_space": format_size_setting(c.get("MIN_FREE_SPACE")),
            "chunk_size": format_size_setting(c.get("CHUNK_SIZE")),
            "keep_original_name": bool(c.get("KEEP_ORIGINAL_NAME", False)),
            "collision_policy": c.get("COLLISION_POLICY", "reject"),
            "filename_length": int(c.get("FILENAME_LENGTH", 8)),
            "expiration_options": ", ".join(c.get("EXPIRATION_OPTIONS", [])),
            "default_expiration": c.get("DEFAULT_EXPIRATION", "0"),
            "allow_anonymous_upload": bool(c.get("ALLOW_ANONYMOUS_UPLOAD", True)),
            "file_extensions": ", ".join(sorted(c["FILE_EXTENSIONS"])) if c.get("FILE_EXTENSIONS") else "",
            "is_blacklist": bool(c.get("IS_BLACKLIST", False)),
            "inline_extensions": ", ".join(sorted(c.get("INLINE_EXTENSIONS") or [])),
            "disable_login": bool(c.get("DISABLE_LOGIN", False)),
            "registration_mode": c.get("REGISTRATION_MODE", "open"),
            "default_owner": c.get("DEFAULT_OWNER") or "",
            "corner_image": c.get("CORNER_IMAGE", ""),
            "favicon": c.get("FAVICON", "default"),
            "default_theme": c.get("DEFAULT_THEME", "system"),
            "show_max_upload_size": bool(c.get("SHOW_MAX_UPLOAD_SIZE", True)),
            "login_rate_limit": int(c.get("LOGIN_RATE_LIMIT", 10)),
            "login_rate_window": int(c.get("LOGIN_RATE_WINDOW", 60)),
            "upload_rate_limit": int(c.get("UPLOAD_RATE_LIMIT", 0)),
            "upload_rate_window": int(c.get("UPLOAD_RATE_WINDOW", 60)),
            "robots_disallow": bool(c.get("ROBOTS_DISALLOW", True)),
            "low_disk_threshold": format_size_setting(c.get("LOW_DISK_THRESHOLD")),
            "low_disk_cooldown": format_duration_setting(c.get("LOW_DISK_COOLDOWN")),
            "smtp_host": c.get("SMTP_HOST", ""),
            "smtp_port": int(c.get("SMTP_PORT", 587)),
            "smtp_use_tls": bool(c.get("SMTP_USE_TLS", True)),
            "smtp_username": c.get("SMTP_USERNAME", ""),
            "smtp_password": "",
            "smtp_password_set": bool(c.get("SMTP_PASSWORD")),
            "email_from": c.get("EMAIL_FROM", ""),
            "email_to": c.get("EMAIL_TO", ""),
        },
        "readonly": {
            "version": tsugu.__version__,
            "uptime_seconds": uptime_seconds,
            "cleanup_running": cleanup_running,
            "deletion_interval": int(c.get("DELETION_INTERVAL", 60)),
            "email_configured": is_email_configured(c),
            "low_disk_threshold": format_size_setting(c.get("LOW_DISK_THRESHOLD")),
            "registration_mode": c.get("REGISTRATION_MODE", "open"),
            "allow_anonymous_upload": bool(c.get("ALLOW_ANONYMOUS_UPLOAD", True)),
            "config_path": c.get("CONFIG_PATH") or "(not saved yet)",
            "server_host": c.get("SERVER_HOST", "0.0.0.0"),
            "server_port": int(c.get("SERVER_PORT", 5000)),
            "server_threads": int(c.get("SERVER_THREADS", 8)),
            "database": c.get("DATABASE"),
            "upload_folder": c.get("UPLOAD_FOLDER"),
            "url_prefix": c.get("URL_PREFIX", "/f"),
            "trusted_proxies": int(c.get("TRUSTED_PROXIES", 0)),
        },
    }

    return {
        "acting_user_id": _acting_user_id(),
        "warnings": warnings,
        "type_breakdown": type_breakdown,
        "stats": {
            "users": len(users),
            "files": len(files),
            "total_size": total_size,
            "symlink_size": symlink_size,
            "symlink_count": symlink_count,
            "max_total_storage": c.get("MAX_TOTAL_STORAGE"),
            "low_disk_threshold": c.get("LOW_DISK_THRESHOLD"),
            "min_free_space": c.get("MIN_FREE_SPACE"),
            "total_downloads": total_downloads,
            "expiring_files": expiring_files,
            "burn_files": burn_files,
            "active_invites": active_invites,
            "api_tokens": token_count,
            "disk_free": disk.free,
            "disk_total": disk.total,
            "broken_symlinks": broken_symlinks,
        },
        "config": config_payload,
        "users": [
            {
                "id": u["id"],
                "username": u["username"],
                "is_admin": bool(u["is_admin"]),
                "created": u["created"],
                "file_count": u["file_count"],
                "storage_used": user_storage.get(u["id"], 0),
            }
            for u in users
        ],
        "invites": [
            {
                "id": i["id"],
                "code": i["code"],
                "max_uses": i["max_uses"],
                "uses": i["uses"],
                "created": i["created"],
                "expires": i["expires"],
                "creator": i["creator"],
                "expired": bool(i["expires"] is not None and i["expires"] <= now),
                "url": f"{c['SCHEME']}://{c['DOMAIN']}/login?invite={i['code']}",
            }
            for i in invites
        ],
        "files": [
            {
                "id": f["id"],
                "name": f["name"],
                "original_name": f["original_name"],
                "size": f["size"],
                "created": f["created"],
                "expires": f["expires"],
                "downloads": f["downloads"],
                "burn_after_read": bool(f["burn_after_read"]),
                "owner_name": f["owner_name"],
                "url": build_file_url(c, f["name"]),
            }
            for f in files
        ],
    }, 200


@bp.route("/api/admin/config", methods=("POST",))
def admin_update_config():
    data = request.get_json(silent=True) or {}
    import tsugu

    started_at = current_app.extensions.get("started_at", time.time())
    uptime_seconds = max(0, int(time.time() - float(started_at)))
    cleanup_thread = current_app.extensions.get("cleanup_thread")
    cleanup_running = bool(cleanup_thread and cleanup_thread.is_alive())
    warnings = validate_config(current_app, log=False)

    c = current_app.config

    try:
        max_file_size = parse_size(data.get("max_file_size")) if "max_file_size" in data else c.get("MAX_CONTENT_LENGTH")
        max_total = parse_size(data.get("max_total_storage")) if "max_total_storage" in data else c.get("MAX_TOTAL_STORAGE")
        max_user = parse_size(data.get("max_user_storage")) if "max_user_storage" in data else c.get("MAX_USER_STORAGE")
        max_user_files = parse_positive_int(data.get("max_user_files")) if "max_user_files" in data else c.get("MAX_USER_FILES")
        anon_max_size = parse_size(data.get("anonymous_max_file_size")) if "anonymous_max_file_size" in data else c.get("ANONYMOUS_MAX_FILE_SIZE")
        anon_max_exp = normalize_expiration_cap(data.get("anonymous_max_expiration")) if "anonymous_max_expiration" in data else c.get("ANONYMOUS_MAX_EXPIRATION")
        stale_chunk_age = parse_duration_seconds(data.get("stale_chunk_age")) if "stale_chunk_age" in data else c.get("STALE_CHUNK_AGE")
        file_cache_max_age = parse_duration_seconds(data.get("file_cache_max_age")) if "file_cache_max_age" in data else c.get("FILE_CACHE_MAX_AGE")
        min_free = parse_size(data.get("min_free_space")) if "min_free_space" in data else c.get("MIN_FREE_SPACE")
        chunk_size = parse_size(data.get("chunk_size")) if "chunk_size" in data else c.get("CHUNK_SIZE")
        if chunk_size is not None and chunk_size < 1024 * 1024:
            chunk_size = 1024 * 1024
        filename_length = int(data.get("filename_length", c.get("FILENAME_LENGTH", 8)))
        rate_limit = int(data.get("login_rate_limit", c.get("LOGIN_RATE_LIMIT", 10)))
        rate_window = int(data.get("login_rate_window", c.get("LOGIN_RATE_WINDOW", 60)))
        upload_rate_limit = int(data.get("upload_rate_limit", c.get("UPLOAD_RATE_LIMIT", 0)))
        upload_rate_window = int(data.get("upload_rate_window", c.get("UPLOAD_RATE_WINDOW", 60)))
        low_disk_threshold = parse_size(data.get("low_disk_threshold")) if "low_disk_threshold" in data else c.get("LOW_DISK_THRESHOLD")
        low_disk_cooldown = (
            parse_duration_seconds(data.get("low_disk_cooldown")) or 21600
            if "low_disk_cooldown" in data
            else c.get("LOW_DISK_COOLDOWN", 21600)
        )
        smtp_port = int(data.get("smtp_port", c.get("SMTP_PORT", 587)))
    except ValueError as exc:
        return {"message": str(exc)}, 400

    smtp_password = c.get("SMTP_PASSWORD", "")
    if "smtp_password" in data and str(data.get("smtp_password") or ""):
        smtp_password = str(data["smtp_password"])

    scheme = str(data.get("scheme", c.get("SCHEME", "http"))).strip().lower()
    if scheme not in {"http", "https"}:
        return {"message": "scheme must be 'http' or 'https'."}, 400

    updates: dict[str, Any] = {
        "TITLE": str(data.get("title", c.get("TITLE", "TSUGU"))).strip() or "TSUGU",
        "SUBTITLE": str(data.get("subtitle", c.get("SUBTITLE", ""))).strip(),
        "DESCRIPTION": str(data.get("description", c.get("DESCRIPTION", ""))).strip(),
        "SCHEME": scheme,
        "DOMAIN": str(data.get("domain", c.get("DOMAIN", "localhost:5000"))).strip() or "localhost:5000",
        "MAX_CONTENT_LENGTH": max_file_size,
        "MAX_TOTAL_STORAGE": max_total,
        "MAX_USER_STORAGE": max_user,
        "MAX_USER_FILES": max_user_files,
        "ANONYMOUS_MAX_FILE_SIZE": anon_max_size,
        "ANONYMOUS_MAX_EXPIRATION": anon_max_exp,
        "ALLOW_CUSTOM_SLUG": str(data.get("allow_custom_slug", c.get("ALLOW_CUSTOM_SLUG", "all"))).strip().lower(),
        "STALE_CHUNK_AGE": stale_chunk_age,
        "FILE_CACHE_MAX_AGE": file_cache_max_age,
        "MIN_FREE_SPACE": min_free,
        "CHUNK_SIZE": chunk_size,
        "KEEP_ORIGINAL_NAME": bool(data.get("keep_original_name", c.get("KEEP_ORIGINAL_NAME", False))),
        "COLLISION_POLICY": str(data.get("collision_policy", c.get("COLLISION_POLICY", "reject"))).strip().lower(),
        "FILENAME_LENGTH": filename_length,
        "EXPIRATION_OPTIONS": _parse_expiration_options(data.get("expiration_options")) if "expiration_options" in data else c.get("EXPIRATION_OPTIONS"),
        "DEFAULT_EXPIRATION": str(data.get("default_expiration", c.get("DEFAULT_EXPIRATION", "0"))).strip() or "0",
        "ALLOW_ANONYMOUS_UPLOAD": bool(data.get("allow_anonymous_upload", c.get("ALLOW_ANONYMOUS_UPLOAD", True))),
        "FILE_EXTENSIONS": _parse_extensions(data.get("file_extensions")) if "file_extensions" in data else c.get("FILE_EXTENSIONS"),
        "IS_BLACKLIST": bool(data.get("is_blacklist", c.get("IS_BLACKLIST", False))),
        "INLINE_EXTENSIONS": (_parse_extensions(data.get("inline_extensions")) or set()) if "inline_extensions" in data else c.get("INLINE_EXTENSIONS"),
        "DISABLE_LOGIN": bool(data.get("disable_login", c.get("DISABLE_LOGIN", False))),
        "REGISTRATION_MODE": str(data.get("registration_mode", c.get("REGISTRATION_MODE", "open"))).strip().lower(),
        "DEFAULT_OWNER": str(data.get("default_owner", c.get("DEFAULT_OWNER") or "")).strip() or None,
        "CORNER_IMAGE": str(data.get("corner_image", c.get("CORNER_IMAGE", ""))).strip(),
        "FAVICON": str(data.get("favicon", c.get("FAVICON", "default"))).strip(),
        "DEFAULT_THEME": str(data.get("default_theme", c.get("DEFAULT_THEME", "system"))).strip().lower(),
        "SHOW_MAX_UPLOAD_SIZE": bool(data.get("show_max_upload_size", c.get("SHOW_MAX_UPLOAD_SIZE", True))),
        "LOGIN_RATE_LIMIT": max(0, rate_limit),
        "LOGIN_RATE_WINDOW": max(1, rate_window),
        "UPLOAD_RATE_LIMIT": max(0, upload_rate_limit),
        "UPLOAD_RATE_WINDOW": max(1, upload_rate_window),
        "ROBOTS_DISALLOW": bool(data.get("robots_disallow", c.get("ROBOTS_DISALLOW", True))),
        "LOW_DISK_THRESHOLD": low_disk_threshold,
        "LOW_DISK_COOLDOWN": low_disk_cooldown,
        "SMTP_HOST": str(data.get("smtp_host", c.get("SMTP_HOST", ""))).strip(),
        "SMTP_PORT": max(1, min(65535, smtp_port)),
        "SMTP_USE_TLS": bool(data.get("smtp_use_tls", c.get("SMTP_USE_TLS", True))),
        "SMTP_USERNAME": str(data.get("smtp_username", c.get("SMTP_USERNAME", ""))).strip(),
        "SMTP_PASSWORD": smtp_password,
        "EMAIL_FROM": str(data.get("email_from", c.get("EMAIL_FROM", ""))).strip(),
        "EMAIL_TO": str(data.get("email_to", c.get("EMAIL_TO", ""))).strip(),
    }

    c.update(updates)
    warnings = validate_config(current_app)
    saved_path = save_config_to_toml(current_app)
    return {
        "message": "Configuration saved and applied.",
        "config_path": str(saved_path),
        "warnings": warnings,
    }, 200


@bp.route("/api/admin/invites", methods=("POST",))
def admin_create_invite():
    from tsugu.storage import generate_random_string, parse_expiration

    data = request.get_json(silent=True) or {}
    try:
        max_uses = max(0, int(data.get("max_uses", 1)))
        exp_raw = str(data.get("expires") or "").strip()
        now = int(time.time())
        exp_ts = parse_expiration(exp_raw, now=now) if exp_raw and exp_raw != "0" else None
    except (ValueError, TypeError) as exc:
        return {"message": str(exc)}, 400

    code = generate_random_string(12)
    db = get_db()
    cur = db.execute(
        "INSERT INTO invites (code, created_by, max_uses, uses, created, expires) VALUES (?, ?, ?, 0, ?, ?)",
        (code, _acting_user_id(), max_uses, now, exp_ts),
    )
    db.commit()
    import tsugu

    started_at = current_app.extensions.get("started_at", time.time())
    uptime_seconds = max(0, int(time.time() - float(started_at)))
    cleanup_thread = current_app.extensions.get("cleanup_thread")
    cleanup_running = bool(cleanup_thread and cleanup_thread.is_alive())
    warnings = validate_config(current_app, log=False)

    c = current_app.config
    return {
        "id": cur.lastrowid,
        "code": code,
        "max_uses": max_uses,
        "uses": 0,
        "created": now,
        "expires": exp_ts,
        "url": f"{c['SCHEME']}://{c['DOMAIN']}/login?invite={code}",
    }, 201


@bp.route("/api/admin/invites/<int:invite_id>", methods=("DELETE",))
def admin_delete_invite(invite_id: int):
    db = get_db()
    cur = db.execute("DELETE FROM invites WHERE id = ?", (invite_id,))
    db.commit()
    if cur.rowcount == 0:
        return {"message": "Invite not found."}, 404
    return {"message": "Invite revoked."}, 200


@bp.route("/api/admin/users/<int:user_id>", methods=("PATCH", "DELETE"))
def admin_manage_user(user_id: int):
    acting_id = _acting_user_id()
    db = get_db()
    row = db.execute("SELECT id, username, is_admin FROM users WHERE id = ?", (user_id,)).fetchone()
    if row is None:
        return {"message": "User not found."}, 404

    if request.method == "DELETE":
        if user_id == acting_id:
            return {"message": "Cannot delete your own account."}, 400
        db.execute("DELETE FROM users WHERE id = ?", (user_id,))
        db.commit()
        return {"message": f"User '{row['username']}' deleted."}, 200

    data = request.get_json(silent=True) or {}
    if "is_admin" not in data:
        return {"message": "is_admin is required."}, 400
    new_admin = bool(data["is_admin"])
    if user_id == acting_id and not new_admin:
        return {"message": "Cannot demote your own account."}, 400

    db.execute("UPDATE users SET is_admin = ? WHERE id = ?", (1 if new_admin else 0, user_id))
    db.commit()
    return {"id": user_id, "is_admin": new_admin}, 200


@bp.route("/api/admin/files/<filename>", methods=("DELETE",))
def admin_delete_file(filename: str):
    db = get_db()
    row = db.execute("SELECT * FROM files WHERE name = ?", (filename,)).fetchone()
    if row is None:
        return {"message": "File not found."}, 404
    delete_file_record(db, row, current_app.config["UPLOAD_FOLDER"])
    return {"message": "File deleted."}, 200


@bp.route("/api/admin/doctor", methods=("POST",))
def admin_doctor():
    data = request.get_json(silent=True) or {}
    fix = bool(data.get("fix", False))
    db = get_db()
    report = run_doctor(db, current_app.config["UPLOAD_FOLDER"], fix=fix)
    return {
        "broken_symlinks": len(report["broken_symlinks"]),
        "missing_files": len(report["missing_files"]),
        "expired_files": len(report["expired_files"]),
        "orphaned_files": len(report["orphaned_files"]),
        "fixed": fix,
    }, 200


@bp.route("/api/admin/test-email", methods=("POST",))
def admin_test_email():
    import tsugu

    started_at = current_app.extensions.get("started_at", time.time())
    uptime_seconds = max(0, int(time.time() - float(started_at)))
    cleanup_thread = current_app.extensions.get("cleanup_thread")
    cleanup_running = bool(cleanup_thread and cleanup_thread.is_alive())
    warnings = validate_config(current_app, log=False)

    c = current_app.config
    title = c.get("TITLE", "TSUGU")
    domain = c.get("DOMAIN", "localhost")
    try:
        send_email(
            c,
            f"[{title}] Test email",
            f"This is a test notification from Tsugu ({domain}).",
        )
    except Exception as exc:
        return {"message": f"Email failed: {exc}"}, 400
    return {"message": f"Test email sent to {c.get('EMAIL_TO')}."}, 200
