from __future__ import annotations

import hashlib
import ipaddress
import secrets
import time
from collections import defaultdict, deque
from threading import Lock
from flask import Response, abort, current_app, g, redirect, request, session, url_for

from tsugu.db import get_db


CSRF_SESSION_KEY = "_csrf_token"
PROTECTED_LOGIN_PATHS = {"/login", "/register", "/api/login", "/api/register"}
RATE_LIMITED_PATHS = {"/api/login", "/api/register"}
UPLOAD_RATE_LIMITED_PATHS = {"/api/upload", "/api/upload/init"}
STATE_CHANGING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


class SlidingWindowRateLimiter:
    """In-memory per-IP sliding-window rate limiter."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def check(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        """Record an attempt and return (allowed, retry_after_seconds)."""
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            bucket = self._hits[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                retry_after = max(1, int(bucket[0] + window_seconds - now) + 1)
                return False, retry_after
            bucket.append(now)
            return True, 0


def hash_api_token(raw_token: str) -> str:
    """Return SHA-256 hex digest of an API token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_api_token() -> tuple[str, str, str]:
    """Generate (raw_token, prefix, token_hash) for a new user API token."""
    raw_token = f"tsu_{secrets.token_urlsafe(32)}"
    prefix = raw_token[:12]
    return raw_token, prefix, hash_api_token(raw_token)


def get_csrf_token() -> str:
    """Return the per-session CSRF token, creating one if needed."""
    token = session.get(CSRF_SESSION_KEY)
    if not token:
        token = secrets.token_urlsafe(32)
        session[CSRF_SESSION_KEY] = token
    return token


def authenticate_api_token() -> Response | None:
    """Authenticate Bearer / X-API-Key requests on /api/* endpoints."""
    g.api_user_id = None
    if not request.path.startswith("/api/"):
        return None

    raw_token = None
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        raw_token = auth_header[7:].strip()
    elif api_key := request.headers.get("X-API-Key"):
        raw_token = api_key.strip()

    if not raw_token:
        return None

    token_hash = hash_api_token(raw_token)
    db = get_db()
    row = db.execute(
        "SELECT id, user_id FROM api_tokens WHERE token_hash = ?",
        (token_hash,),
    ).fetchone()
    if row is None:
        return Response(
            '{"message": "Invalid API token."}',
            status=401,
            mimetype="application/json",
        )

    g.api_user_id = row["user_id"]
    db.execute(
        "UPDATE api_tokens SET last_used = ? WHERE id = ?",
        (int(time.time()), row["id"]),
    )
    db.commit()
    return None


def validate_csrf() -> Response | None:
    """Enforce X-CSRF-Token on state-changing /api/* session requests."""
    if getattr(g, "api_user_id", None) is not None:
        return None
    if not current_app.config.get("CSRF_ENABLED", True):
        return None
    if current_app.config.get("WTF_CSRF_ENABLED") is False:
        return None
    if request.method not in STATE_CHANGING_METHODS:
        return None
    if not request.path.startswith("/api/"):
        return None

    expected = session.get(CSRF_SESSION_KEY)
    provided = request.headers.get("X-CSRF-Token", "")
    if not expected or not provided or not secrets.compare_digest(expected, provided):
        return Response(
            '{"message": "Invalid or missing CSRF token."}',
            status=403,
            mimetype="application/json",
        )
    return None


def client_in_networks(networks) -> bool:
    """Return True if request.remote_addr belongs to any network in networks."""
    if not networks:
        return False
    remote = request.remote_addr or ""
    try:
        client_ip = ipaddress.ip_address(remote)
    except ValueError:
        return False
    return any(client_ip in network for network in networks)


def is_admin_network() -> bool:
    """Return True when ADMIN_ALLOWED_NETWORKS is non-empty and client IP matches."""
    return client_in_networks(current_app.config.get("ADMIN_ALLOWED_NETWORKS"))


def enforce_login_networks() -> None:
    """Restrict login/registration endpoints to configured IP networks when non-empty."""
    allowed = current_app.config.get("LOGIN_ALLOWED_NETWORKS")
    if not allowed:
        return
    if request.path not in PROTECTED_LOGIN_PATHS:
        return
    if not client_in_networks(allowed):
        abort(403)


def enforce_admin_access() -> Response | None:
    """Two-layer guard for /admin and /api/admin/*: network allowlist + is_admin user."""
    is_admin_api = request.path.startswith("/api/admin/") or request.path == "/api/admin"
    is_admin_web = request.path == "/admin" or request.path.startswith("/admin/")
    if not is_admin_api and not is_admin_web:
        return None

    if not is_admin_network():
        if is_admin_api:
            return Response('{"message": "Not found."}', status=404, mimetype="application/json")
        abort(404)

    user_id = getattr(g, "api_user_id", None) if is_admin_api else None
    if user_id is None:
        user_id = session.get("user_id")

    if not user_id:
        if is_admin_api:
            return Response('{"message": "Not logged in."}', status=401, mimetype="application/json")
        return redirect(url_for("web.login"))

    row = get_db().execute("SELECT is_admin FROM users WHERE id = ?", (user_id,)).fetchone()
    if row is None or not row["is_admin"]:
        if is_admin_api:
            return Response('{"message": "Admin access required."}', status=403, mimetype="application/json")
        abort(403)
    return None


def check_login_rate_limit() -> Response | None:
    """Rate-limit /api/login and /api/register attempts per client IP."""
    if request.method != "POST" or request.path not in RATE_LIMITED_PATHS:
        return None
    limit = int(current_app.config.get("LOGIN_RATE_LIMIT", 0))
    window = int(current_app.config.get("LOGIN_RATE_WINDOW", 60))
    if limit <= 0 or window <= 0:
        return None

    limiter: SlidingWindowRateLimiter = current_app.extensions["rate_limiter"]
    key = f"{request.path}:{request.remote_addr or 'unknown'}"
    allowed, retry_after = limiter.check(key, limit, window)
    if not allowed:
        resp = Response(
            '{"message": "Too many attempts. Please try again later."}',
            status=429,
            mimetype="application/json",
        )
        resp.headers["Retry-After"] = str(retry_after)
        return resp
    return None


def check_upload_rate_limit() -> Response | None:
    """Rate-limit /api/upload and /api/upload/init attempts per client IP."""
    if request.method != "POST" or request.path not in UPLOAD_RATE_LIMITED_PATHS:
        return None
    limit = int(current_app.config.get("UPLOAD_RATE_LIMIT", 0))
    window = int(current_app.config.get("UPLOAD_RATE_WINDOW", 60))
    if limit <= 0 or window <= 0:
        return None

    limiter: SlidingWindowRateLimiter = current_app.extensions["rate_limiter"]
    key = f"upload:{request.remote_addr or 'unknown'}"
    allowed, retry_after = limiter.check(key, limit, window)
    if not allowed:
        resp = Response(
            '{"message": "Upload rate limit exceeded. Please try again later."}',
            status=429,
            mimetype="application/json",
        )
        resp.headers["Retry-After"] = str(retry_after)
        return resp
    return None


def apply_file_response_headers(response: Response, *, is_burn: bool = False) -> Response:
    """Set defensive headers on uploaded file responses while allowing browser viewers."""
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; img-src 'self' data:; media-src 'self'; "
        "style-src 'unsafe-inline'; object-src 'self'"
    )
    if current_app.config.get("ROBOTS_DISALLOW", True):
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
    if is_burn:
        response.headers["Cache-Control"] = "no-store"
    elif cache_max_age := current_app.config.get("FILE_CACHE_MAX_AGE"):
        response.headers["Cache-Control"] = f"public, max-age={int(cache_max_age)}"
    return response


def init_app(app) -> None:
    """Register security hooks and Jinja CSRF helper on the Flask app."""
    app.extensions["rate_limiter"] = SlidingWindowRateLimiter()
    app.jinja_env.globals["csrf_token"] = get_csrf_token
    app.before_request(enforce_login_networks)
    app.before_request(check_login_rate_limit)
    app.before_request(check_upload_rate_limit)
    app.before_request(authenticate_api_token)
    app.before_request(enforce_admin_access)
    app.before_request(validate_csrf)
