from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    make_response,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
    session,
    url_for,
)

from tsugu.db import get_db
from tsugu.security import apply_file_response_headers, is_admin_network
from tsugu.storage import delete_file_record, effective_expiration_options, effective_max_file_size


bp = Blueprint("web", __name__)

UNIT_LABELS = {
    "m": "Minutes",
    "h": "Hours",
    "d": "Days",
    "w": "Weeks",
}


def format_bytes(size: int | float) -> str:
    """Format a byte count into a human-readable string."""
    value = float(size)
    if value <= 0:
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB", "PB", "EB", "ZB", "YB"]
    idx = 0
    while value >= 1024.0 and idx < len(units) - 1:
        value /= 1024.0
        idx += 1
    if idx == 0 or value >= 10 or value.is_integer():
        return f"{value:.0f} {units[idx]}"
    return f"{value:.1f} {units[idx]}"


def format_expiration_option(option: str) -> str:
    """Format an expiration token like '0', '30m', '1d' for display."""
    option = str(option).strip()
    if not option or option == "0":
        return "Never"
    unit = option[-1].lower()
    label = UNIT_LABELS.get(unit)
    if not label:
        return option
    try:
        amount = int(option[:-1])
    except ValueError:
        return option
    if amount == 1:
        label = label[:-1]
    return f"{amount} {label}"


def format_timestamp(ts: int | float | None) -> str:
    """Format a Unix epoch timestamp in UTC as DD/MM/YYYY HH:MM:SS."""
    if ts is None:
        return ""
    dt = datetime.fromtimestamp(int(ts), tz=timezone.utc)
    return dt.strftime("%d/%m/%Y %H:%M:%S")


def format_content_disposition(disposition: str, filename: str) -> str:
    """Format an RFC 5987 Content-Disposition header safe for ASCII and UTF-8 names."""
    ascii_fallback = filename.encode("ascii", "replace").decode("ascii")
    ascii_fallback = ascii_fallback.replace("\\", "_").replace('"', "'")
    utf8_encoded = quote(filename, safe="")
    return f"{disposition}; filename=\"{ascii_fallback}\"; filename*=UTF-8''{utf8_encoded}"


def resolve_corner_image_url() -> str | None:
    """Return the URL for the corner image, or None if disabled."""
    setting = (current_app.config.get("CORNER_IMAGE") or "").strip()
    if not setting:
        return None
    if setting.lower() == "default":
        return url_for("static", filename="img.png")
    custom_path = Path(setting).expanduser()
    if custom_path.is_file():
        return url_for("web.corner_image")
    return None


def resolve_favicon_url() -> str | None:
    """Return the URL for the favicon, or None if disabled."""
    setting = (current_app.config.get("FAVICON") or "").strip()
    if not setting:
        return None
    if setting.lower() == "default":
        return url_for("static", filename="favicon.ico")
    custom_path = Path(setting).expanduser()
    if custom_path.is_file():
        return url_for("web.favicon")
    return None


def register_template_filters(app) -> None:
    """Register Jinja template filters and context helpers for Tsugu."""
    app.add_template_filter(format_bytes, name="format_bytes")
    app.add_template_filter(format_expiration_option, name="format_expiration_option")
    app.add_template_filter(format_timestamp, name="format_timestamp")
    app.jinja_env.globals["corner_image_url"] = resolve_corner_image_url
    app.jinja_env.globals["favicon_url"] = resolve_favicon_url


@bp.route("/")
def index():
    user_id = session.get("user_id")
    max_upload_size = effective_max_file_size(current_app.config, logged_in=bool(user_id))
    exp_options, default_exp = effective_expiration_options(current_app.config, logged_in=bool(user_id))

    if user_id:
        db = get_db()
        now = int(time.time())
        user_row = db.execute("SELECT username, is_admin FROM users WHERE id = ?", (user_id,)).fetchone()
        is_admin = bool(user_row and user_row["is_admin"]) and is_admin_network()
        username = user_row["username"] if user_row else ""
        files = db.execute(
            "SELECT name, original_name, size, created, expires, password, downloads, burn_after_read "
            "FROM files WHERE owner = ? AND (expires IS NULL OR expires > ?) "
            "ORDER BY created DESC",
            (user_id, now),
        ).fetchall()
        return render_template(
            "index.html",
            files=files,
            logged_in=True,
            is_admin=is_admin,
            username=username,
            max_upload_size=max_upload_size,
            expiration_options=exp_options,
            default_expiration=default_exp,
        )

    if not current_app.config.get("ALLOW_ANONYMOUS_UPLOAD", True):
        return redirect(url_for("web.login"))

    return render_template(
        "index.html",
        files=[],
        logged_in=False,
        is_admin=False,
        username=None,
        max_upload_size=max_upload_size,
        expiration_options=exp_options,
        default_expiration=default_exp,
    )


@bp.route("/login")
def login():
    if current_app.config.get("DISABLE_LOGIN", False):
        abort(404)
    return render_template("login.html")


@bp.route("/corner-image")
def corner_image():
    setting = (current_app.config.get("CORNER_IMAGE") or "").strip()
    if not setting or setting.lower() == "default":
        abort(404)
    custom_path = Path(setting).expanduser()
    if not custom_path.is_file():
        abort(404)
    return send_file(custom_path)


@bp.route("/favicon.ico")
def favicon():
    setting = (current_app.config.get("FAVICON") or "").strip()
    if not setting:
        abort(404)
    if setting.lower() == "default":
        return send_file(Path(current_app.static_folder) / "favicon.ico")
    custom_path = Path(setting).expanduser()
    if not custom_path.is_file():
        abort(404)
    return send_file(custom_path)


@bp.route("/robots.txt")
def robots_txt():
    if current_app.config.get("ROBOTS_DISALLOW", True):
        body = "User-agent: *\nDisallow: /\n"
    else:
        body = "User-agent: *\nAllow: /\n"
    return Response(body, status=200, mimetype="text/plain")


def serve_file(filename: str):
    db = get_db()
    file_row = db.execute(
        "SELECT * FROM files WHERE name = ?",
        (filename,),
    ).fetchone()
    if file_row is None:
        abort(404)

    now = int(time.time())
    if file_row["expires"] is not None and file_row["expires"] <= now:
        delete_file_record(db, file_row, current_app.config["UPLOAD_FOLDER"])
        abort(404)

    _, ext = os.path.splitext(file_row["original_name"])
    ext_lower = ext.lstrip(".").lower()
    inline_exts = current_app.config.get("INLINE_EXTENSIONS") or set()
    as_attachment = ext_lower not in inline_exts

    is_get = request.method == "GET"
    is_burn = bool(file_row["burn_after_read"])

    if is_get and is_burn:
        cur = db.execute("DELETE FROM files WHERE id = ?", (file_row["id"],))
        db.commit()
        if cur.rowcount == 0:
            abort(404)

        upload_folder = current_app.config["UPLOAD_FOLDER"]
        target_path = Path(upload_folder) / filename
        resp = make_response(
            send_from_directory(
                upload_folder,
                filename,
                as_attachment=as_attachment,
                download_name=file_row["original_name"],
            )
        )

        inner = resp.response

        def _stream_and_burn():
            try:
                yield from inner
            finally:
                if hasattr(inner, "close"):
                    inner.close()
                if os.path.lexists(target_path):
                    try:
                        os.unlink(target_path)
                    except OSError:
                        pass

        resp.response = _stream_and_burn()
        return apply_file_response_headers(resp, is_burn=True)

    if is_get:
        range_hdr = request.headers.get("Range", "")
        if not range_hdr or range_hdr.startswith("bytes=0-"):
            db.execute(
                "UPDATE files SET downloads = downloads + 1, last_accessed = ? WHERE id = ?",
                (now, file_row["id"]),
            )
            db.commit()

    x_accel_prefix = current_app.config.get("X_ACCEL_PREFIX")
    if x_accel_prefix:
        resp = Response(status=200)
        resp.headers["X-Accel-Redirect"] = f"{x_accel_prefix.rstrip('/')}/{filename}"
        disposition = "attachment" if as_attachment else "inline"
        resp.headers["Content-Disposition"] = format_content_disposition(
            disposition,
            file_row["original_name"],
        )
        return apply_file_response_headers(resp)

    resp = make_response(
        send_from_directory(
            current_app.config["UPLOAD_FOLDER"],
            filename,
            as_attachment=as_attachment,
            download_name=file_row["original_name"],
        )
    )
    return apply_file_response_headers(resp)


@bp.app_errorhandler(404)
def page_not_found(e):
    if request.path.startswith("/api/"):
        return {"message": "Not found."}, 404
    return render_template("404.html"), 404


@bp.app_errorhandler(413)
def payload_too_large(e):
    if request.path.startswith("/api/"):
        return {"message": "File size too large."}, 413
    return "File size too large.", 413
