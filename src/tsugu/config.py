from __future__ import annotations

import ipaddress
import logging
import os
import re
import secrets
import tempfile
import tomllib
from datetime import timedelta
from pathlib import Path
from typing import Any

from flask import Flask


logger = logging.getLogger(__name__)

DEFAULT_EXPIRATION_OPTIONS = ["0", "30m", "6h", "1d", "2w"]
DEFAULT_ADMIN_NETWORKS = [
    "127.0.0.0/8",
    "::1/128",
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
]
DEFAULT_INLINE_EXTENSIONS = {
    "png",
    "jpg",
    "jpeg",
    "gif",
    "webp",
    "bmp",
    "ico",
    "mp4",
    "webm",
    "ogg",
    "mp3",
    "wav",
    "flac",
    "m4a",
    "pdf",
    "txt",
    "md",
    "json",
    "csv",
}
VALID_THEMES = {"system", "light", "dark", "soft-dark"}
VALID_COLLISION_POLICIES = {"reject", "suffix"}
VALID_REGISTRATION_MODES = {"open", "invite", "closed"}
VALID_CUSTOM_SLUG_POLICIES = {"all", "users", "none"}

_DURATION_RE = re.compile(r"^\s*(\d+)\s*([smhdw]?)\s*$", re.IGNORECASE)
_DURATION_MULTIPLIERS = {
    "": 1,
    "s": 1,
    "m": 60,
    "h": 3600,
    "d": 86400,
    "w": 604800,
}

_SIZE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([kmgtpe]?i?b?)?\s*$", re.IGNORECASE)
_SIZE_MULTIPLIERS = {
    "": 1,
    "b": 1,
    "k": 1024,
    "kb": 1024,
    "kib": 1024,
    "m": 1024**2,
    "mb": 1024**2,
    "mib": 1024**2,
    "g": 1024**3,
    "gb": 1024**3,
    "gib": 1024**3,
    "t": 1024**4,
    "tb": 1024**4,
    "tib": 1024**4,
    "p": 1024**5,
    "pb": 1024**5,
    "pib": 1024**5,
}


def parse_size(raw: str | int | float | None) -> int | None:
    """Parse human-readable byte sizes like '100MB', '1.5GB', '500KB', or '0' -> None."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        val = int(raw)
        return val if val > 0 else None
    text = str(raw).strip()
    if not text or text == "0":
        return None
    match = _SIZE_RE.match(text)
    if not match:
        raise ValueError(f"Invalid byte size specification: {raw!r}")
    number = float(match.group(1))
    unit = (match.group(2) or "").lower()
    if unit not in _SIZE_MULTIPLIERS:
        raise ValueError(f"Unknown size unit in: {raw!r}")
    result = int(number * _SIZE_MULTIPLIERS[unit])
    return result if result > 0 else None


def parse_duration_seconds(raw: str | int | None) -> int | None:
    """Parse durations like '30s', '15m', '6h', '1d', '2w' or integer seconds ('0' -> None)."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ValueError(f"Invalid duration specification: {raw!r}")
    if isinstance(raw, int):
        if raw < 0:
            raise ValueError(f"Duration cannot be negative: {raw!r}")
        return raw if raw > 0 else None
    text = str(raw).strip()
    if not text or text == "0":
        return None
    match = _DURATION_RE.match(text)
    if not match:
        raise ValueError(f"Invalid duration specification: {raw!r}")
    amount = int(match.group(1))
    unit = (match.group(2) or "").lower()
    result = amount * _DURATION_MULTIPLIERS[unit]
    return result if result > 0 else None


def format_duration_setting(seconds: int | None) -> str:
    """Format seconds into a clean TOML-friendly duration string like '1d' or '0'."""
    if not seconds or seconds <= 0:
        return "0"
    for unit, factor in (("w", 604800), ("d", 86400), ("h", 3600), ("m", 60), ("s", 1)):
        if seconds >= factor and seconds % factor == 0:
            return f"{seconds // factor}{unit}"
    return f"{int(seconds)}s"


def parse_positive_int(raw: Any) -> int | None:
    """Parse a non-negative integer where 0 / empty / None maps to None (unlimited)."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ValueError(f"Invalid integer value: {raw!r}")
    text = str(raw).strip()
    if not text or text == "0":
        return None
    val = int(text)
    if val < 0:
        raise ValueError(f"Value cannot be negative: {raw!r}")
    return val if val > 0 else None


def normalize_expiration_cap(raw: Any) -> str | None:
    """Normalize an expiration cap like '1d' or '30m' ('0'/empty -> None)."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text or text == "0":
        return None
    if parse_duration_seconds(text) is None:
        return None
    return text


def normalize_url_prefix(raw: str | None) -> str:
    """Normalize URL prefix to start with '/' and have no trailing '/' (default '/f')."""
    text = (raw or "/f").strip()
    if not text or text == "/":
        return "/f"
    return "/" + text.strip("/")


def default_data_dir() -> Path:
    """Return the default data directory following TSUGU_DATA_DIR / XDG_DATA_HOME."""
    if env_dir := os.environ.get("TSUGU_DATA_DIR"):
        return Path(env_dir).expanduser()
    xdg_data = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg_data).expanduser() if xdg_data else Path.home() / ".local" / "share"
    return base / "tsugu"


def default_config_file_path() -> Path:
    """Return the default XDG config file path for Tsugu."""
    xdg_config = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg_config).expanduser() if xdg_config else Path.home() / ".config"
    return base / "tsugu" / "config.toml"


def find_config_path(explicit_path: str | Path | None = None) -> Path | None:
    """Locate config.toml using explicit path, TSUGU_CONFIG, ./config.toml, or XDG."""
    if explicit_path is not None:
        return Path(explicit_path).expanduser()

    if env_path := os.environ.get("TSUGU_CONFIG"):
        return Path(env_path).expanduser()

    cwd_config = Path.cwd() / "config.toml"
    if cwd_config.is_file():
        return cwd_config

    if env_data := os.environ.get("TSUGU_DATA_DIR"):
        data_config = Path(env_data).expanduser() / "config.toml"
        if data_config.is_file():
            return data_config

    xdg_path = default_config_file_path()
    if xdg_path.is_file():
        return xdg_path

    return None


def _ensure_secret_key(data_dir: Path) -> str:
    """Load or generate a persistent secret key in <data_dir>/secret_key with 0600 perms."""
    key_file = data_dir / "secret_key"
    if key_file.is_file():
        key = key_file.read_text(encoding="utf-8").strip()
        if key:
            return key

    key = secrets.token_hex(32)
    fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(key)
    os.chmod(key_file, 0o600)
    return key


def _parse_extensions(raw: Any) -> set[str] | None:
    """Parse extension list/string into lowercase set without leading dots, or None."""
    if raw is None:
        return None
    if isinstance(raw, str):
        items = [part.strip().lstrip(".").lower() for part in raw.split(",")]
    else:
        items = [str(part).strip().lstrip(".").lower() for part in raw]
    cleaned = {item for item in items if item}
    return cleaned or None


def _parse_expiration_options(raw: Any) -> list[str]:
    """Parse expiration options from TOML list or comma-separated string."""
    if raw is None:
        return list(DEFAULT_EXPIRATION_OPTIONS)
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(",") if part.strip()]
    else:
        items = [str(part).strip() for part in raw if str(part).strip()]
    return items or list(DEFAULT_EXPIRATION_OPTIONS)


def _parse_networks(raw: Any) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    """Parse CIDR strings into ipaddress network objects."""
    if not raw:
        return []
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(",") if part.strip()]
    else:
        items = [str(part).strip() for part in raw if str(part).strip()]
    return [ipaddress.ip_network(item, strict=False) for item in items]


def load_config(
    app: Flask,
    config_path: str | Path | None = None,
    config_overrides: dict[str, Any] | None = None,
) -> None:
    """Load TOML configuration and apply defaults and overrides to Flask app.config."""
    resolved_path = find_config_path(config_path)
    raw: dict[str, Any] = {}
    if resolved_path is not None and resolved_path.is_file():
        with resolved_path.open("rb") as f:
            raw = tomllib.load(f)

    app_sec = raw.get("app", {})
    server_sec = raw.get("server", {})
    uploads_sec = raw.get("uploads", {})
    auth_sec = raw.get("auth", {})
    ui_sec = raw.get("ui", {})
    security_sec = raw.get("security", {})
    logging_sec = raw.get("logging", {})
    notif_sec = raw.get("notifications", {})

    overrides = dict(config_overrides or {})

    data_dir = Path(
        overrides.get("DATA_DIR") or app_sec.get("data_dir") or default_data_dir()
    ).expanduser()
    data_dir.mkdir(parents=True, exist_ok=True)

    database = str(
        Path(
            overrides.get("DATABASE")
            or app_sec.get("database")
            or (data_dir / "tsugu.sqlite")
        ).expanduser()
    )
    upload_folder = str(
        Path(
            overrides.get("UPLOAD_FOLDER")
            or app_sec.get("upload_folder")
            or (data_dir / "files")
        ).expanduser()
    )
    temp_dir = str(
        Path(
            overrides.get("TEMP_DIR")
            or app_sec.get("temp_dir")
            or (data_dir / "tmp")
        ).expanduser()
    )

    os.makedirs(os.path.dirname(database), exist_ok=True)
    os.makedirs(upload_folder, exist_ok=True)
    os.makedirs(temp_dir, exist_ok=True)
    tempfile.tempdir = temp_dir

    scheme = str(overrides.get("SCHEME") or app_sec.get("scheme", "http")).lower()

    max_content_length = parse_size(uploads_sec.get("max_file_size"))
    max_total_storage = parse_size(uploads_sec.get("max_total_storage"))
    max_user_storage = parse_size(uploads_sec.get("max_user_storage"))
    max_user_files = parse_positive_int(uploads_sec.get("max_user_files"))
    anonymous_max_file_size = parse_size(uploads_sec.get("anonymous_max_file_size"))
    anonymous_max_expiration = normalize_expiration_cap(uploads_sec.get("anonymous_max_expiration"))
    allow_custom_slug = str(uploads_sec.get("allow_custom_slug", "all")).strip().lower()
    stale_chunk_age = (
        parse_duration_seconds(uploads_sec.get("stale_chunk_age"))
        if "stale_chunk_age" in uploads_sec
        else 86400
    )
    file_cache_max_age = parse_duration_seconds(uploads_sec.get("file_cache_max_age"))
    min_free_space = parse_size(uploads_sec.get("min_free_space"))

    if "chunk_size" in uploads_sec:
        chunk_size = parse_size(uploads_sec.get("chunk_size"))
    else:
        chunk_size = 20 * 1024 * 1024
    if chunk_size is not None and chunk_size < 1024 * 1024:
        chunk_size = 1024 * 1024

    expiration_options = _parse_expiration_options(uploads_sec.get("expiration_options"))
    default_expiration = str(uploads_sec.get("default_expiration") or expiration_options[0]).strip()

    inline_raw = uploads_sec.get("inline_extensions")
    if inline_raw is not None:
        inline_exts = _parse_extensions(inline_raw) or set()
    else:
        inline_exts = set(DEFAULT_INLINE_EXTENSIONS)

    session_secure_cfg = security_sec.get(
        "session_cookie_secure",
        auth_sec.get("session_cookie_secure", scheme == "https"),
    )

    corner_image_raw = ui_sec.get("corner_image", "default")
    corner_image = str(corner_image_raw).strip() if corner_image_raw is not None else ""
    favicon_raw = ui_sec.get("favicon", "default")
    favicon = str(favicon_raw).strip() if favicon_raw is not None else ""

    default_theme = str(ui_sec.get("default_theme", "system")).strip().lower()
    collision_policy = str(uploads_sec.get("collision_policy", "reject")).strip().lower()
    filename_length = int(uploads_sec.get("filename_length", 8))
    registration_mode = str(auth_sec.get("registration_mode", "open")).strip().lower()

    secret_key = overrides.get("SECRET_KEY") or _ensure_secret_key(data_dir)
    admin_networks_raw = security_sec.get("admin_allowed_networks", DEFAULT_ADMIN_NETWORKS)

    low_disk_threshold = parse_size(notif_sec.get("low_disk_threshold"))
    low_disk_cooldown = (
        parse_duration_seconds(notif_sec.get("low_disk_cooldown"))
        if "low_disk_cooldown" in notif_sec
        else 21600
    ) or 21600
    smtp_password = str(
        os.environ.get("TSUGU_SMTP_PASSWORD") or notif_sec.get("smtp_password") or ""
    )

    app.config.from_mapping(
        CONFIG_PATH=str(resolved_path) if resolved_path else None,
        TITLE=app_sec.get("title", "TSUGU"),
        SUBTITLE=app_sec.get("subtitle", ""),
        DESCRIPTION=app_sec.get("description", "A simple file sharing service."),
        SCHEME=scheme,
        DOMAIN=app_sec.get("domain", "localhost:5000"),
        DATA_DIR=str(data_dir),
        DATABASE=database,
        UPLOAD_FOLDER=upload_folder,
        TEMP_DIR=temp_dir,
        X_ACCEL_PREFIX=app_sec.get("x_accel_prefix") or None,
        SECRET_KEY=secret_key,
        SERVER_HOST=str(server_sec.get("host", "0.0.0.0")),
        SERVER_PORT=int(server_sec.get("port", 5000)),
        SERVER_THREADS=int(server_sec.get("threads", 8)),
        FILE_EXTENSIONS=_parse_extensions(uploads_sec.get("file_extensions")),
        IS_BLACKLIST=bool(uploads_sec.get("is_blacklist", False)),
        MAX_CONTENT_LENGTH=max_content_length,
        MAX_TOTAL_STORAGE=max_total_storage,
        MAX_USER_STORAGE=max_user_storage,
        MAX_USER_FILES=max_user_files,
        ANONYMOUS_MAX_FILE_SIZE=anonymous_max_file_size,
        ANONYMOUS_MAX_EXPIRATION=anonymous_max_expiration,
        ALLOW_CUSTOM_SLUG=allow_custom_slug,
        STALE_CHUNK_AGE=stale_chunk_age,
        FILE_CACHE_MAX_AGE=file_cache_max_age,
        MIN_FREE_SPACE=min_free_space,
        CHUNK_SIZE=chunk_size,
        KEEP_ORIGINAL_NAME=bool(uploads_sec.get("keep_original_name", False)),
        COLLISION_POLICY=collision_policy,
        FILENAME_LENGTH=filename_length,
        URL_PREFIX=normalize_url_prefix(uploads_sec.get("url_prefix")),
        EXPIRATION_OPTIONS=expiration_options,
        DEFAULT_EXPIRATION=default_expiration,
        DELETION_INTERVAL=int(uploads_sec.get("deletion_interval", 60)),
        ALLOW_ANONYMOUS_UPLOAD=bool(uploads_sec.get("allow_anonymous_upload", True)),
        INLINE_EXTENSIONS=inline_exts,
        DISABLE_LOGIN=bool(auth_sec.get("disable_login", False)),
        REGISTRATION_MODE=registration_mode,
        PERMANENT_SESSION_LIFETIME=timedelta(
            days=int(auth_sec.get("session_lifetime_days", 31))
        ),
        DEFAULT_OWNER=auth_sec.get("default_owner") or None,
        CORNER_IMAGE=corner_image,
        FAVICON=favicon,
        DEFAULT_THEME=default_theme,
        SHOW_MAX_UPLOAD_SIZE=bool(ui_sec.get("show_max_upload_size", True)),
        LOGIN_ALLOWED_NETWORKS=_parse_networks(security_sec.get("login_allowed_networks")),
        ADMIN_ALLOWED_NETWORKS=_parse_networks(admin_networks_raw),
        TRUSTED_PROXIES=int(security_sec.get("trusted_proxies", 0)),
        CSRF_ENABLED=bool(security_sec.get("csrf_enabled", True)),
        LOGIN_RATE_LIMIT=int(security_sec.get("login_rate_limit", 10)),
        LOGIN_RATE_WINDOW=int(security_sec.get("login_rate_window", 60)),
        UPLOAD_RATE_LIMIT=max(0, int(security_sec.get("upload_rate_limit", 0))),
        UPLOAD_RATE_WINDOW=max(1, int(security_sec.get("upload_rate_window", 60))),
        ROBOTS_DISALLOW=bool(security_sec.get("robots_disallow", True)),
        LOG_LEVEL=str(logging_sec.get("level", "INFO")).upper(),
        LOG_FILE=logging_sec.get("file") or None,
        LOW_DISK_THRESHOLD=low_disk_threshold,
        LOW_DISK_COOLDOWN=low_disk_cooldown,
        SMTP_HOST=str(notif_sec.get("smtp_host") or "").strip(),
        SMTP_PORT=int(notif_sec.get("smtp_port", 587)),
        SMTP_USE_TLS=bool(notif_sec.get("smtp_use_tls", True)),
        SMTP_USERNAME=str(notif_sec.get("smtp_username") or "").strip(),
        SMTP_PASSWORD=smtp_password,
        EMAIL_FROM=str(notif_sec.get("email_from") or "").strip(),
        EMAIL_TO=str(notif_sec.get("email_to") or "").strip(),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=bool(session_secure_cfg),
    )

    if overrides:
        app.config.update(overrides)

    validate_config(app)


def validate_config(app: Flask, *, log: bool = True) -> list[str]:
    """Check for contradictory or out-of-range settings and log warnings."""
    warnings: list[str] = []

    if not app.config.get("ALLOW_ANONYMOUS_UPLOAD", True) and app.config.get("DISABLE_LOGIN", False):
        warnings.append("allow_anonymous_upload=false with disable_login=true locks out all web uploads.")

    if app.config.get("DEFAULT_EXPIRATION") not in app.config.get("EXPIRATION_OPTIONS", []):
        warnings.append(
            f"default_expiration ({app.config.get('DEFAULT_EXPIRATION')!r}) is not in expiration_options."
        )

    if app.config.get("COLLISION_POLICY") not in VALID_COLLISION_POLICIES:
        warnings.append(
            f"Invalid collision_policy {app.config.get('COLLISION_POLICY')!r}; falling back to 'reject'."
        )
        app.config["COLLISION_POLICY"] = "reject"

    if app.config.get("DEFAULT_THEME") not in VALID_THEMES:
        warnings.append(
            f"Invalid default_theme {app.config.get('DEFAULT_THEME')!r}; falling back to 'system'."
        )
        app.config["DEFAULT_THEME"] = "system"

    if app.config.get("REGISTRATION_MODE") not in VALID_REGISTRATION_MODES:
        warnings.append(
            f"Invalid registration_mode {app.config.get('REGISTRATION_MODE')!r}; falling back to 'open'."
        )
        app.config["REGISTRATION_MODE"] = "open"

    if app.config.get("ALLOW_CUSTOM_SLUG") not in VALID_CUSTOM_SLUG_POLICIES:
        warnings.append(
            f"Invalid allow_custom_slug {app.config.get('ALLOW_CUSTOM_SLUG')!r}; falling back to 'all'."
        )
        app.config["ALLOW_CUSTOM_SLUG"] = "all"

    if int(app.config.get("FILENAME_LENGTH", 8)) < 4:
        warnings.append("filename_length < 4 is unsafe; clamping to 4.")
        app.config["FILENAME_LENGTH"] = 4

    if log:
        for msg in warnings:
            logger.warning("Config warning: %s", msg)
    return warnings


def format_size_setting(num_bytes: int | None) -> str:
    """Format byte count into a clean TOML-friendly size string like '100MB'."""
    if not num_bytes or num_bytes <= 0:
        return "0"
    for unit, factor in (("TB", 1024**4), ("GB", 1024**3), ("MB", 1024**2), ("KB", 1024)):
        if num_bytes >= factor and num_bytes % factor == 0:
            return f"{num_bytes // factor}{unit}"
    return f"{int(num_bytes)}B"


def _toml_str(val: Any) -> str:
    text = str(val if val is not None else "")
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{escaped}"'


def _toml_bool(val: Any) -> str:
    return "true" if val else "false"


def _toml_list(items: list[str] | set[str] | None) -> str:
    if not items:
        return "[]"
    ordered = sorted(items) if isinstance(items, set) else list(items)
    return "[" + ", ".join(_toml_str(x) for x in ordered) + "]"


def save_config_to_toml(app: Flask) -> Path:
    """Persist current app.config atomically to config.toml and return its path."""
    cfg_path_raw = app.config.get("CONFIG_PATH")
    if cfg_path_raw:
        target = Path(cfg_path_raw)
    else:
        target = Path(app.config["DATA_DIR"]) / "config.toml"
        app.config["CONFIG_PATH"] = str(target)

    target.parent.mkdir(parents=True, exist_ok=True)
    c = app.config

    data_dir_path = Path(c.get("DATA_DIR", ""))
    lines = [
        "# Tsugu configuration file",
        "",
        "[app]",
        f"title = {_toml_str(c.get('TITLE', 'TSUGU'))}",
        f"subtitle = {_toml_str(c.get('SUBTITLE', ''))}",
        f"description = {_toml_str(c.get('DESCRIPTION', ''))}",
        f"scheme = {_toml_str(c.get('SCHEME', 'http'))}",
        f"domain = {_toml_str(c.get('DOMAIN', 'localhost:5000'))}",
        f"data_dir = {_toml_str(c.get('DATA_DIR'))}",
    ]
    if c.get("DATABASE") and Path(c["DATABASE"]) != data_dir_path / "tsugu.sqlite":
        lines.append(f"database = {_toml_str(c['DATABASE'])}")
    if c.get("UPLOAD_FOLDER") and Path(c["UPLOAD_FOLDER"]) != data_dir_path / "files":
        lines.append(f"upload_folder = {_toml_str(c['UPLOAD_FOLDER'])}")
    if c.get("TEMP_DIR") and Path(c["TEMP_DIR"]) != data_dir_path / "tmp":
        lines.append(f"temp_dir = {_toml_str(c['TEMP_DIR'])}")
    if c.get("X_ACCEL_PREFIX"):
        lines.append(f"x_accel_prefix = {_toml_str(c['X_ACCEL_PREFIX'])}")

    lines.extend([
        "",
        "[server]",
        f"host = {_toml_str(c.get('SERVER_HOST', '0.0.0.0'))}",
        f"port = {int(c.get('SERVER_PORT', 5000))}",
        f"threads = {int(c.get('SERVER_THREADS', 8))}",
        "",
        "[uploads]",
        f"file_extensions = {_toml_list(c.get('FILE_EXTENSIONS'))}",
        f"is_blacklist = {_toml_bool(c.get('IS_BLACKLIST', False))}",
        f"max_file_size = {_toml_str(format_size_setting(c.get('MAX_CONTENT_LENGTH')))}",
        f"max_total_storage = {_toml_str(format_size_setting(c.get('MAX_TOTAL_STORAGE')))}",
        f"max_user_storage = {_toml_str(format_size_setting(c.get('MAX_USER_STORAGE')))}",
        f"max_user_files = {int(c.get('MAX_USER_FILES') or 0)}",
        f"anonymous_max_file_size = {_toml_str(format_size_setting(c.get('ANONYMOUS_MAX_FILE_SIZE')))}",
        f"anonymous_max_expiration = {_toml_str(c.get('ANONYMOUS_MAX_EXPIRATION') or '0')}",
        f"allow_custom_slug = {_toml_str(c.get('ALLOW_CUSTOM_SLUG', 'all'))}",
        f"stale_chunk_age = {_toml_str(format_duration_setting(c.get('STALE_CHUNK_AGE')))}",
        f"file_cache_max_age = {_toml_str(format_duration_setting(c.get('FILE_CACHE_MAX_AGE')))}",
        f"min_free_space = {_toml_str(format_size_setting(c.get('MIN_FREE_SPACE')))}",
        f"chunk_size = {_toml_str(format_size_setting(c.get('CHUNK_SIZE')))}",
        f"keep_original_name = {_toml_bool(c.get('KEEP_ORIGINAL_NAME', False))}",
        f"collision_policy = {_toml_str(c.get('COLLISION_POLICY', 'reject'))}",
        f"filename_length = {int(c.get('FILENAME_LENGTH', 8))}",
        f"url_prefix = {_toml_str(c.get('URL_PREFIX', '/f'))}",
        f"expiration_options = {_toml_list(c.get('EXPIRATION_OPTIONS'))}",
        f"default_expiration = {_toml_str(c.get('DEFAULT_EXPIRATION', '0'))}",
        f"deletion_interval = {int(c.get('DELETION_INTERVAL', 60))}",
        f"allow_anonymous_upload = {_toml_bool(c.get('ALLOW_ANONYMOUS_UPLOAD', True))}",
        f"inline_extensions = {_toml_list(c.get('INLINE_EXTENSIONS'))}",
        "",
        "[auth]",
        f"disable_login = {_toml_bool(c.get('DISABLE_LOGIN', False))}",
        f"registration_mode = {_toml_str(c.get('REGISTRATION_MODE', 'open'))}",
        f"session_lifetime_days = {int(c['PERMANENT_SESSION_LIFETIME'].days)}",
    ])
    if c.get("DEFAULT_OWNER"):
        lines.append(f"default_owner = {_toml_str(c['DEFAULT_OWNER'])}")

    lines.extend([
        "",
        "[ui]",
        f"corner_image = {_toml_str(c.get('CORNER_IMAGE', ''))}",
        f"favicon = {_toml_str(c.get('FAVICON', 'default'))}",
        f"default_theme = {_toml_str(c.get('DEFAULT_THEME', 'system'))}",
        f"show_max_upload_size = {_toml_bool(c.get('SHOW_MAX_UPLOAD_SIZE', True))}",
        "",
        "[security]",
        f"login_allowed_networks = {_toml_list([str(n) for n in c.get('LOGIN_ALLOWED_NETWORKS', [])])}",
        f"admin_allowed_networks = {_toml_list([str(n) for n in c.get('ADMIN_ALLOWED_NETWORKS', [])])}",
        f"trusted_proxies = {int(c.get('TRUSTED_PROXIES', 0))}",
        f"csrf_enabled = {_toml_bool(c.get('CSRF_ENABLED', True))}",
        f"login_rate_limit = {int(c.get('LOGIN_RATE_LIMIT', 10))}",
        f"login_rate_window = {int(c.get('LOGIN_RATE_WINDOW', 60))}",
        f"upload_rate_limit = {int(c.get('UPLOAD_RATE_LIMIT', 0))}",
        f"upload_rate_window = {int(c.get('UPLOAD_RATE_WINDOW', 60))}",
        f"robots_disallow = {_toml_bool(c.get('ROBOTS_DISALLOW', True))}",
        "",
        "[logging]",
        f"level = {_toml_str(c.get('LOG_LEVEL', 'INFO'))}",
    ])
    if c.get("LOG_FILE"):
        lines.append(f"file = {_toml_str(c['LOG_FILE'])}")

    lines.extend([
        "",
        "[notifications]",
        f"low_disk_threshold = {_toml_str(format_size_setting(c.get('LOW_DISK_THRESHOLD')))}",
        f"low_disk_cooldown = {_toml_str(format_duration_setting(c.get('LOW_DISK_COOLDOWN')))}",
        f"smtp_host = {_toml_str(c.get('SMTP_HOST', ''))}",
        f"smtp_port = {int(c.get('SMTP_PORT', 587))}",
        f"smtp_use_tls = {_toml_bool(c.get('SMTP_USE_TLS', True))}",
        f"smtp_username = {_toml_str(c.get('SMTP_USERNAME', ''))}",
    ])
    if c.get("SMTP_PASSWORD"):
        lines.append(f"smtp_password = {_toml_str(c['SMTP_PASSWORD'])}")
    lines.extend([
        f"email_from = {_toml_str(c.get('EMAIL_FROM', ''))}",
        f"email_to = {_toml_str(c.get('EMAIL_TO', ''))}",
    ])
    lines.append("")

    tmp_path = target.with_suffix(".toml.tmp")
    tmp_path.write_text("\n".join(lines), encoding="utf-8")
    if c.get("SMTP_PASSWORD"):
        os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, target)
    return target


def render_default_config() -> str:
    """Return a documented starter config.toml string."""
    return '''# Tsugu configuration file

[app]
title = "TSUGU"
subtitle = ""
description = "A simple file sharing service."
scheme = "http"
domain = "localhost:5000"
# Base directory for tsugu.sqlite, files/, tmp/, chunks/, and secret_key:
# data_dir = "/var/lib/tsugu"
# Optional overrides (only needed if splitting paths across different drives):
# database = "/var/lib/tsugu/tsugu.sqlite"
# upload_folder = "/var/lib/tsugu/files"
# temp_dir = "/var/lib/tsugu/tmp"
# Nginx internal URL prefix for X-Accel-Redirect download offloading:
# x_accel_prefix = "/_protected_files"

[server]
host = "0.0.0.0"
port = 5000
threads = 8

[uploads]
# file_extensions = ["txt", "pdf", "png", "jpg", "jpeg", "gif", "webp", "mp3", "mp4", "webm"]
is_blacklist = false
max_file_size = "100MB"
# max_total_storage = "10GB"
# max_user_storage = "2GB"
# max_user_files = 500
# anonymous_max_file_size = "25MB"
# anonymous_max_expiration = "1d"
allow_custom_slug = "all"     # "all", "users", or "none"
stale_chunk_age = "1d"
# file_cache_max_age = "1d"
# min_free_space = "1GB"
chunk_size = "20MB"
keep_original_name = false
collision_policy = "reject"   # "reject" or "suffix"
filename_length = 8
url_prefix = "/f"
expiration_options = ["0", "30m", "6h", "1d", "2w"]
default_expiration = "0"
deletion_interval = 60
allow_anonymous_upload = true
# inline_extensions = ["png", "jpg", "jpeg", "gif", "webp", "mp4", "webm", "mp3", "pdf", "txt"]

[auth]
disable_login = false
registration_mode = "open"    # "open", "invite", or "closed"
session_lifetime_days = 31
# default_owner = "admin"

[ui]
corner_image = "default"      # "default", "", or path to custom image
favicon = "default"           # "default", "", or path to custom icon
default_theme = "system"      # "system", "light", "dark", or "soft-dark"
show_max_upload_size = true

[security]
login_allowed_networks = []
admin_allowed_networks = ["127.0.0.0/8", "::1/128", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]
trusted_proxies = 0
csrf_enabled = true
login_rate_limit = 10
login_rate_window = 60
upload_rate_limit = 0
upload_rate_window = 60
robots_disallow = true

[logging]
level = "INFO"
# file = "/var/log/tsugu/tsugu.log"

[notifications]
# low_disk_threshold = "2GB"
low_disk_cooldown = "6h"
# smtp_host = "smtp.gmail.com"
smtp_port = 587
smtp_use_tls = true
# smtp_username = "you@gmail.com"
# smtp_password = ""          # or set TSUGU_SMTP_PASSWORD env var
# email_from = "you@gmail.com"
# email_to = "alerts@example.com"
'''
