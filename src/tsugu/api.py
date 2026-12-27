from __future__ import annotations

import secrets
import time
from typing import Any

from flask import Blueprint, current_app, g, request, session
from werkzeug.security import check_password_hash, generate_password_hash

from tsugu.config import parse_duration_seconds
from tsugu.db import get_db
from tsugu.security import generate_api_token
from tsugu.storage import (
    _UNSET,
    FileTooLargeError,
    StorageQuotaError,
    abort_chunked_upload,
    complete_chunked_upload,
    delete_file_record,
    init_chunked_upload,
    save_uploaded_file,
    update_file_metadata,
    write_upload_chunk,
)


bp = Blueprint("api", __name__, url_prefix="/api")


def _current_user_id() -> int | None:
    """Return authenticated user ID from API token or browser session."""
    api_uid = getattr(g, "api_user_id", None)
    if api_uid is not None:
        return int(api_uid)
    sess_uid = session.get("user_id")
    return int(sess_uid) if sess_uid is not None else None


def _parse_bool(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    return str(raw or "").strip().lower() in {"1", "true", "yes", "on"}


def _validate_slug_policy(slug: str | None, user_id: int | None) -> tuple[dict[str, str], int] | None:
    if not slug:
        return None
    policy = str(current_app.config.get("ALLOW_CUSTOM_SLUG", "all")).lower()
    if policy == "none":
        return {"message": "Custom slugs are disabled."}, 403
    if policy == "users" and user_id is None:
        return {"message": "Custom slugs require logging in."}, 403
    return None


def _resolve_upload_expiration(
    raw_spec: str | None,
    user_id: int | None,
) -> tuple[str | None, tuple[dict[str, str], int] | None]:
    allowed_expirations = current_app.config.get("EXPIRATION_OPTIONS", [])
    spec = raw_spec.strip() if raw_spec is not None else ""
    if spec and spec not in allowed_expirations:
        return None, ({"message": "Invalid expiration option."}, 400)

    if user_id is None:
        cap = current_app.config.get("ANONYMOUS_MAX_EXPIRATION")
        if cap:
            cap_secs = parse_duration_seconds(cap)
            if not spec:
                return cap, None
            if spec == "0":
                return None, ({"message": f"Anonymous uploads must expire within {cap}."}, 400)
            spec_secs = parse_duration_seconds(spec)
            if cap_secs is not None and (spec_secs is None or spec_secs > cap_secs):
                return None, ({"message": f"Anonymous uploads must expire within {cap}."}, 400)

    return (spec or None), None


def _claim_anonymous_files(db, user_id: int, files: Any) -> None:
    """Claim unowned files only when both name and matching delete password are supplied."""
    if not isinstance(files, list):
        return

    for item in files:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        password = item.get("password")
        if not name or not password:
            continue

        row = db.execute(
            "SELECT id, owner, password FROM files WHERE name = ?",
            (name,),
        ).fetchone()
        if row is None or row["owner"] is not None:
            continue
        if secrets.compare_digest(str(row["password"]), str(password)):
            db.execute(
                "UPDATE files SET owner = ? WHERE id = ? AND owner IS NULL",
                (user_id, row["id"]),
            )
    db.commit()


@bp.route("/register", methods=("POST",))
def register():
    reg_mode = current_app.config.get("REGISTRATION_MODE", "open")
    if reg_mode == "closed":
        return {"message": "Registration is disabled."}, 403

    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""
    files = data.get("files")

    if not username:
        return {"message": "Username is required."}, 400
    if not password:
        return {"message": "Password is required."}, 400
    if len(username) < 4:
        return {"message": "Username must be at least 4 characters."}, 400
    if len(username) > 20:
        return {"message": "Username must be at most 20 characters."}, 400
    if len(password) < 8:
        return {"message": "Password must be at least 8 characters."}, 400

    db = get_db()
    if db.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone() is not None:
        return {"message": f"User {username} is already registered."}, 409

    now = int(time.time())
    if reg_mode == "invite":
        invite_code = (data.get("invite_code") or "").strip()
        if not invite_code:
            return {"message": "Invite code is required."}, 400
        inv_cur = db.execute(
            "UPDATE invites SET uses = uses + 1 "
            "WHERE code = ? AND (max_uses <= 0 OR uses < max_uses) AND (expires IS NULL OR expires > ?)",
            (invite_code, now),
        )
        if inv_cur.rowcount == 0:
            db.rollback()
            return {"message": "Invalid, expired, or exhausted invite code."}, 403

    cursor = db.execute(
        "INSERT INTO users (username, password, created) VALUES (?, ?, ?)",
        (username, generate_password_hash(password), now),
    )
    db.commit()
    user_id = cursor.lastrowid

    _claim_anonymous_files(db, user_id, files)

    session.clear()
    session.permanent = True
    session["user_id"] = user_id
    return {"message": f"User {username} created."}, 200


@bp.route("/login", methods=("POST",))
def login():
    if current_app.config.get("DISABLE_LOGIN", False):
        return {"message": "Login is disabled."}, 403

    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""
    files = data.get("files")

    if not username:
        return {"message": "Username is required."}, 400
    if not password:
        return {"message": "Password is required."}, 400

    db = get_db()
    user = db.execute(
        "SELECT id, username, password FROM users WHERE username = ?",
        (username,),
    ).fetchone()

    if user is None or not check_password_hash(user["password"], password):
        return {"message": "User not found or password is incorrect."}, 401

    _claim_anonymous_files(db, user["id"], files)

    session.clear()
    session.permanent = True
    session["user_id"] = user["id"]
    return {"message": "Logged in."}, 200


@bp.route("/logout", methods=("POST",))
def logout():
    session.clear()
    return {"message": "Logged out."}, 200


@bp.route("/upload", methods=("POST",))
def upload():
    user_id = _current_user_id()
    if not user_id and not current_app.config.get("ALLOW_ANONYMOUS_UPLOAD", True):
        return {"message": "Not logged in."}, 401

    if "file" not in request.files:
        return {"message": "No file part."}, 400

    file_storage = request.files["file"]
    if not file_storage or not file_storage.filename:
        return {"message": "No selected file."}, 400

    expiration_spec, exp_err = _resolve_upload_expiration(request.form.get("expiration"), user_id)
    if exp_err is not None:
        return exp_err

    slug = (request.form.get("slug") or "").strip() or None
    if slug_err := _validate_slug_policy(slug, user_id):
        return slug_err
    burn_after_read = _parse_bool(request.form.get("burn_after_read"))

    db = get_db()
    try:
        result = save_uploaded_file(
            db=db,
            file_storage=file_storage,
            config=current_app.config,
            owner_id=user_id,
            expiration_spec=expiration_spec,
            slug=slug,
            burn_after_read=burn_after_read,
        )
    except FileTooLargeError as exc:
        return {"message": str(exc)}, 413
    except StorageQuotaError as exc:
        return {"message": str(exc)}, 507
    except FileExistsError as exc:
        return {"message": str(exc)}, 409
    except PermissionError as exc:
        return {"message": str(exc)}, 400
    except ValueError as exc:
        return {"message": str(exc)}, 400

    return result, 200


@bp.route("/upload/init", methods=("POST",))
def upload_init():
    user_id = _current_user_id()
    if not user_id and not current_app.config.get("ALLOW_ANONYMOUS_UPLOAD", True):
        return {"message": "Not logged in."}, 401

    data = request.get_json(silent=True) or {}
    filename = data.get("filename") or ""
    total_size = data.get("total_size")
    if not filename or total_size is None:
        return {"message": "filename and total_size are required."}, 400

    raw_exp = data.get("expiration")
    expiration_spec, exp_err = _resolve_upload_expiration(
        str(raw_exp) if raw_exp is not None else None,
        user_id,
    )
    if exp_err is not None:
        return exp_err

    slug = (data.get("slug") or "").strip() or None
    if slug_err := _validate_slug_policy(slug, user_id):
        return slug_err
    burn_after_read = _parse_bool(data.get("burn_after_read"))

    db = get_db()
    try:
        info = init_chunked_upload(
            db=db,
            config=current_app.config,
            filename=filename,
            total_size=int(total_size),
            owner_id=user_id,
            expiration_spec=expiration_spec,
            slug=slug,
            burn_after_read=burn_after_read,
        )
    except FileTooLargeError as exc:
        return {"message": str(exc)}, 413
    except StorageQuotaError as exc:
        return {"message": str(exc)}, 507
    except FileExistsError as exc:
        return {"message": str(exc)}, 409
    except (ValueError, TypeError) as exc:
        return {"message": str(exc)}, 400

    return info, 200


@bp.route("/upload/chunk/<upload_id>", methods=("POST",))
def upload_chunk(upload_id: str):
    user_id = _current_user_id()
    if not user_id and not current_app.config.get("ALLOW_ANONYMOUS_UPLOAD", True):
        return {"message": "Not logged in."}, 401

    if "chunk" in request.files:
        chunk_bytes = request.files["chunk"].read()
    else:
        chunk_bytes = request.get_data()

    try:
        progress = write_upload_chunk(current_app.config, upload_id, chunk_bytes)
    except FileNotFoundError as exc:
        return {"message": str(exc)}, 404
    except ValueError as exc:
        return {"message": str(exc)}, 400

    return progress, 200


@bp.route("/upload/complete/<upload_id>", methods=("POST",))
def upload_complete(upload_id: str):
    user_id = _current_user_id()
    if not user_id and not current_app.config.get("ALLOW_ANONYMOUS_UPLOAD", True):
        return {"message": "Not logged in."}, 401

    db = get_db()
    try:
        result = complete_chunked_upload(db, current_app.config, upload_id)
    except FileNotFoundError as exc:
        return {"message": str(exc)}, 404
    except StorageQuotaError as exc:
        return {"message": str(exc)}, 507
    except FileExistsError as exc:
        return {"message": str(exc)}, 409
    except (PermissionError, ValueError) as exc:
        return {"message": str(exc)}, 400

    return result, 200


@bp.route("/upload/abort/<upload_id>", methods=("POST", "DELETE"))
def upload_abort(upload_id: str):
    try:
        abort_chunked_upload(current_app.config, upload_id)
    except ValueError as exc:
        return {"message": str(exc)}, 400
    return {"message": "Upload aborted."}, 200


def _authorize_file_mutation(file_row, password: str) -> tuple[bool, str]:
    user_id = _current_user_id()
    if file_row["owner"] is not None:
        if user_id != file_row["owner"]:
            return False, "You do not own this file."
        return True, ""
    if not password or not secrets.compare_digest(str(file_row["password"]), str(password)):
        return False, "Incorrect password."
    return True, ""


@bp.route("/files/<filename>", methods=("PATCH",))
def edit_file(filename: str):
    data = request.get_json(silent=True) or {}
    password = data.get("password") or ""

    db = get_db()
    file_row = db.execute("SELECT * FROM files WHERE name = ?", (filename,)).fetchone()
    if file_row is None:
        return {"message": "File not found."}, 404

    ok, err_msg = _authorize_file_mutation(file_row, password)
    if not ok:
        return {"message": err_msg}, 403

    original_name = data.get("original_name")
    expiration_spec = _UNSET
    if "expiration" in data:
        raw_exp = str(data.get("expiration") or "0").strip()
        allowed_expirations = current_app.config.get("EXPIRATION_OPTIONS", [])
        if raw_exp and raw_exp != "0" and raw_exp not in allowed_expirations:
            return {"message": "Invalid expiration option."}, 400
        if file_row["owner"] is None:
            cap = current_app.config.get("ANONYMOUS_MAX_EXPIRATION")
            if cap:
                cap_secs = parse_duration_seconds(cap)
                if raw_exp == "0":
                    return {"message": f"Anonymous uploads must expire within {cap}."}, 400
                spec_secs = parse_duration_seconds(raw_exp)
                if cap_secs is not None and (spec_secs is None or spec_secs > cap_secs):
                    return {"message": f"Anonymous uploads must expire within {cap}."}, 400
        expiration_spec = raw_exp

    burn_after_read = None
    if "burn_after_read" in data:
        burn_after_read = _parse_bool(data.get("burn_after_read"))

    try:
        updated = update_file_metadata(
            db,
            file_row,
            original_name=original_name,
            expiration_spec=expiration_spec,
            burn_after_read=burn_after_read,
        )
    except ValueError as exc:
        return {"message": str(exc)}, 400

    return updated, 200


@bp.route("/delete", methods=("POST",))
def delete():
    data = request.get_json(silent=True) or {}
    filename = data.get("filename")
    password = data.get("password") or ""

    if not filename:
        return {"message": "Filename is required."}, 400

    db = get_db()
    file_row = db.execute(
        "SELECT * FROM files WHERE name = ?",
        (filename,),
    ).fetchone()
    if file_row is None:
        return {"message": "File not found."}, 404

    ok, err_msg = _authorize_file_mutation(file_row, password)
    if not ok:
        return {"message": err_msg}, 403

    delete_file_record(db, file_row, current_app.config["UPLOAD_FOLDER"])
    return {"message": "File deleted."}, 200


@bp.route("/list", methods=("GET",))
def list_files():
    user_id = _current_user_id()
    if not user_id:
        return {"message": "Not logged in."}, 401

    db = get_db()
    now = int(time.time())
    files = db.execute(
        "SELECT name, original_name, size, created, expires, password, downloads, last_accessed, burn_after_read "
        "FROM files WHERE owner = ? AND (expires IS NULL OR expires > ?) "
        "ORDER BY created DESC",
        (user_id, now),
    ).fetchall()
    return {"files": [dict(row) for row in files]}, 200


@bp.route("/tokens", methods=("GET", "POST"))
def tokens():
    user_id = _current_user_id()
    if not user_id:
        return {"message": "Not logged in."}, 401

    db = get_db()
    if request.method == "GET":
        rows = db.execute(
            "SELECT id, name, prefix, created, last_used FROM api_tokens "
            "WHERE user_id = ? ORDER BY id DESC",
            (user_id,),
        ).fetchall()
        return {"tokens": [dict(row) for row in rows]}, 200

    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "default").strip()[:40] or "default"
    raw_token, prefix, token_hash = generate_api_token()
    now = int(time.time())
    cur = db.execute(
        "INSERT INTO api_tokens (user_id, name, token_hash, prefix, created) VALUES (?, ?, ?, ?, ?)",
        (user_id, name, token_hash, prefix, now),
    )
    db.commit()
    return {
        "id": cur.lastrowid,
        "name": name,
        "prefix": prefix,
        "token": raw_token,
        "created": now,
    }, 201


@bp.route("/tokens/<int:token_id>", methods=("DELETE",))
def delete_token(token_id: int):
    user_id = _current_user_id()
    if not user_id:
        return {"message": "Not logged in."}, 401

    db = get_db()
    cur = db.execute(
        "DELETE FROM api_tokens WHERE id = ? AND user_id = ?",
        (token_id, user_id),
    )
    db.commit()
    if cur.rowcount == 0:
        return {"message": "Token not found."}, 404
    return {"message": "Token revoked."}, 200
