from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import sqlite3
import string
import time
import zipfile
from pathlib import Path
from typing import Any

from werkzeug.datastructures import FileStorage
from werkzeug.utils import secure_filename

from tsugu.config import parse_duration_seconds

try:
    from magika import Magika

    _magika = Magika()
except ImportError:
    _magika = None


UNIT_SECONDS = {
    "m": 60,
    "h": 3600,
    "d": 86400,
    "w": 604800,
}

_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_UNSET = object()


class StorageQuotaError(Exception):
    """Raised when an upload would exceed max_total_storage, max_user_storage, max_user_files, or min_free_space."""


class FileTooLargeError(ValueError):
    """Raised when an upload exceeds the effective max_file_size for the uploader."""


def generate_random_string(length: int = 8) -> str:
    """Generate a cryptographically random alphanumeric string."""
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def parse_expiration(spec: str | None, now: int | None = None) -> int | None:
    """Parse an expiration spec ('0', '30m', '6h', '1d', '2w') into a Unix timestamp."""
    if spec is None:
        return None
    spec = spec.strip()
    if not spec or spec == "0":
        return None
    if len(spec) < 2:
        raise ValueError(f"Invalid expiration format: {spec!r}")
    unit = spec[-1].lower()
    if unit not in UNIT_SECONDS:
        raise ValueError(f"Invalid expiration unit: {unit!r}")
    try:
        amount = int(spec[:-1])
    except ValueError as exc:
        raise ValueError(f"Invalid expiration value: {spec!r}") from exc
    if amount <= 0:
        raise ValueError(f"Expiration duration must be positive: {spec!r}")

    base = int(time.time()) if now is None else now
    return base + amount * UNIT_SECONDS[unit]


def _extract_extension(filename: str) -> str:
    """Return lowercase extension without leading dot, or empty string."""
    _, ext = os.path.splitext(filename)
    return ext.lstrip(".").lower()


def validate_slug(slug: str, fallback_ext: str = "") -> str:
    """Validate and normalize a custom share slug (appending fallback_ext if omitted)."""
    cleaned = slug.strip()
    if not cleaned or ".." in cleaned or not _SLUG_RE.match(cleaned):
        raise ValueError(
            "Invalid slug. Use 1-64 characters (letters, digits, '.', '_', '-') starting with alphanumeric."
        )
    if "." not in cleaned and fallback_ext:
        cleaned = f"{cleaned}.{fallback_ext}"
    return cleaned


def detect_file_type(file_path: Path, fallback_ext: str) -> str:
    """Detect file type using Magika on disk (without loading into RAM) or fallback ext."""
    if _magika is not None:
        try:
            result = _magika.identify_path(file_path)
            label = getattr(result.output, "ct_label", None)
            if label:
                return str(label).lower()
        except Exception:
            pass
    return fallback_ext or "bin"


def is_file_allowed(file_path: Path, safe_filename: str, config: dict[str, Any]) -> tuple[bool, str]:
    """Check whether a saved file satisfies extension/Magika whitelist or blacklist rules."""
    ext = _extract_extension(safe_filename)
    detected_type = detect_file_type(file_path, ext)
    allowed_exts: set[str] | None = config.get("FILE_EXTENSIONS")
    is_blacklist = bool(config.get("IS_BLACKLIST", False))

    if not allowed_exts:
        return True, detected_type

    candidate = detected_type if _magika is not None else ext
    if is_blacklist:
        return (candidate not in allowed_exts), detected_type
    return (bool(candidate) and candidate in allowed_exts), detected_type


def effective_max_file_size(config: dict[str, Any], *, logged_in: bool) -> int | None:
    """Return the applicable max upload size in bytes for logged-in vs anonymous uploaders."""
    base = config.get("MAX_CONTENT_LENGTH")
    if logged_in:
        return int(base) if base is not None else None
    anon = config.get("ANONYMOUS_MAX_FILE_SIZE")
    if anon is None:
        return int(base) if base is not None else None
    if base is None:
        return int(anon)
    return min(int(base), int(anon))


def effective_expiration_options(config: dict[str, Any], *, logged_in: bool) -> tuple[list[str], str]:
    """Return (options, default_option) respecting ANONYMOUS_MAX_EXPIRATION for guests."""
    options = list(config.get("EXPIRATION_OPTIONS") or ["0"])
    default = str(config.get("DEFAULT_EXPIRATION") or options[0]).strip()
    if logged_in:
        return options, default

    cap = config.get("ANONYMOUS_MAX_EXPIRATION")
    cap_secs = parse_duration_seconds(cap) if cap else None
    if not cap or cap_secs is None:
        return options, default

    filtered: list[str] = []
    for opt in options:
        if opt == "0":
            continue
        try:
            secs = parse_duration_seconds(opt)
        except ValueError:
            secs = None
        if secs is not None and secs <= cap_secs:
            filtered.append(opt)

    if not filtered:
        filtered = [cap]
    if default not in filtered:
        default = filtered[-1]
    return filtered, default


def check_storage_limits(
    db: sqlite3.Connection,
    upload_folder: str | Path,
    incoming_size: int,
    config: dict[str, Any],
    owner_id: int | None = None,
) -> None:
    """Ensure upload respects MAX_TOTAL_STORAGE, MAX_USER_STORAGE, MAX_USER_FILES (excluding symlinks), and MIN_FREE_SPACE."""
    max_total = config.get("MAX_TOTAL_STORAGE")
    max_user = config.get("MAX_USER_STORAGE") if owner_id is not None else None
    max_user_files = config.get("MAX_USER_FILES") if owner_id is not None else None
    if max_total is not None or max_user is not None or max_user_files is not None:
        folder = Path(upload_folder)
        rows = db.execute("SELECT name, size, owner FROM files").fetchall()
        total_used = 0
        user_used = 0
        user_file_count = 0
        for row in rows:
            if (folder / row["name"]).is_symlink():
                continue
            sz = int(row["size"])
            total_used += sz
            if owner_id is not None and row["owner"] == owner_id:
                user_used += sz
                user_file_count += 1

        if max_total is not None and total_used + incoming_size > int(max_total):
            raise StorageQuotaError("Server storage quota exceeded.")
        if max_user is not None and user_used + incoming_size > int(max_user):
            raise StorageQuotaError("User storage quota exceeded.")
        if max_user_files is not None and user_file_count + 1 > int(max_user_files):
            raise StorageQuotaError("User file count limit exceeded.")

    min_free = config.get("MIN_FREE_SPACE")
    if min_free is not None:
        free_bytes = shutil.disk_usage(upload_folder).free
        if free_bytes - incoming_size < int(min_free):
            raise StorageQuotaError("Insufficient free disk space on server.")


def build_storage_filename(
    safe_original_name: str,
    keep_original_name: bool,
    upload_folder: str | Path,
    filename_length: int = 8,
    collision_policy: str = "reject",
    slug: str | None = None,
) -> str:
    """Build a target storage filename inside upload_folder."""
    folder = Path(upload_folder)
    stem, ext_with_dot = os.path.splitext(safe_original_name)
    ext = ext_with_dot.lstrip(".").lower()

    if slug:
        candidate = validate_slug(slug, fallback_ext=ext)
        if os.path.lexists(folder / candidate):
            raise FileExistsError(f"Slug '{candidate}' already exists.")
        return candidate

    if keep_original_name:
        if not safe_original_name:
            raise ValueError("Invalid filename.")
        target = folder / safe_original_name
        if not os.path.lexists(target):
            return safe_original_name
        if collision_policy == "suffix":
            counter = 1
            while True:
                candidate = f"{stem}-{counter}{ext_with_dot}"
                if not os.path.lexists(folder / candidate):
                    return candidate
                counter += 1
        raise FileExistsError(f"Filename '{safe_original_name}' already exists.")

    length = max(4, int(filename_length))
    while True:
        random_part = generate_random_string(length)
        candidate = f"{random_part}.{ext}" if ext else random_part
        if not os.path.lexists(folder / candidate):
            return candidate


def build_file_url(config: dict[str, Any], filename: str) -> str:
    """Build the public share URL for a stored filename."""
    scheme = config.get("SCHEME", "http")
    domain = config.get("DOMAIN", "localhost:5000")
    prefix = str(config.get("URL_PREFIX", "/f")).rstrip("/")
    return f"{scheme}://{domain}{prefix}/{filename}"


def _insert_file_row(
    db: sqlite3.Connection,
    *,
    owner_id: int | None,
    storage_name: str,
    original_name: str,
    detected_type: str,
    size: int,
    now: int,
    expires: int | None,
    delete_password: str,
    burn_after_read: bool,
) -> int:
    cursor = db.execute(
        "INSERT INTO files (owner, name, original_name, type, size, created, expires, password, burn_after_read) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            owner_id,
            storage_name,
            original_name,
            detected_type,
            size,
            now,
            expires,
            delete_password,
            1 if burn_after_read else 0,
        ),
    )
    db.commit()
    return int(cursor.lastrowid)


def save_uploaded_file(
    db: sqlite3.Connection,
    file_storage: FileStorage,
    config: dict[str, Any],
    owner_id: int | None = None,
    expiration_spec: str | None = None,
    slug: str | None = None,
    burn_after_read: bool = False,
) -> dict[str, Any]:
    """Save an uploaded Flask FileStorage to disk, validate type & quota, and record in DB."""
    raw_name = file_storage.filename or ""
    safe_name = secure_filename(raw_name) or "upload"

    upload_folder = Path(config["UPLOAD_FOLDER"])
    keep_original = bool(config.get("KEEP_ORIGINAL_NAME", False))
    filename_length = int(config.get("FILENAME_LENGTH", 8))
    collision_policy = str(config.get("COLLISION_POLICY", "reject"))

    storage_name = build_storage_filename(
        safe_name,
        keep_original,
        upload_folder,
        filename_length=filename_length,
        collision_policy=collision_policy,
        slug=slug,
    )
    target_path = upload_folder / storage_name

    file_storage.save(target_path)
    try:
        allowed, detected_type = is_file_allowed(target_path, safe_name, config)
        if not allowed:
            os.unlink(target_path)
            raise PermissionError("File type not allowed.")

        size = os.path.getsize(target_path)
        eff_max = effective_max_file_size(config, logged_in=(owner_id is not None))
        if eff_max is not None and size > int(eff_max):
            raise FileTooLargeError("File size too large.")
        check_storage_limits(db, upload_folder, size, config, owner_id=owner_id)

        now = int(time.time())
        expires = parse_expiration(expiration_spec, now=now) if expiration_spec else None
        delete_password = generate_random_string(16)

        _insert_file_row(
            db,
            owner_id=owner_id,
            storage_name=storage_name,
            original_name=safe_name,
            detected_type=detected_type,
            size=size,
            now=now,
            expires=expires,
            delete_password=delete_password,
            burn_after_read=burn_after_read,
        )
    except Exception:
        if os.path.lexists(target_path):
            try:
                os.unlink(target_path)
            except OSError:
                pass
        raise

    return {
        "message": "File uploaded.",
        "filename": storage_name,
        "original_name": safe_name,
        "password": delete_password,
        "size": size,
        "created": now,
        "expiration": expires,
        "downloads": 0,
        "burn_after_read": bool(burn_after_read),
        "url": build_file_url(config, storage_name),
    }


def add_local_file(
    db: sqlite3.Connection,
    source_path: str | Path,
    config: dict[str, Any],
    owner_id: int | None = None,
    copy: bool = False,
    expiration_spec: str | None = None,
    display_name: str | None = None,
    keep_original_name: bool = False,
    slug: str | None = None,
    burn_after_read: bool = False,
) -> dict[str, Any]:
    """Add a local file into Tsugu storage (symlink by default or copy) and DB."""
    abs_source = Path(os.path.abspath(os.path.expanduser(str(source_path))))
    if not abs_source.exists():
        raise FileNotFoundError(f"Source file not found: {abs_source}")
    if not abs_source.is_file():
        raise ValueError(f"Source path is not a regular file: {abs_source}")

    original_name = display_name or abs_source.name
    safe_for_storage = secure_filename(original_name) or "file"
    upload_folder = Path(config["UPLOAD_FOLDER"])
    storage_name = build_storage_filename(
        safe_for_storage,
        keep_original_name,
        upload_folder,
        filename_length=int(config.get("FILENAME_LENGTH", 8)),
        collision_policy=str(config.get("COLLISION_POLICY", "reject")),
        slug=slug,
    )
    target_path = upload_folder / storage_name

    if copy:
        shutil.copy2(abs_source, target_path)
    else:
        os.symlink(abs_source, target_path)

    try:
        ext = _extract_extension(original_name)
        detected_type = detect_file_type(target_path, ext)
        size = os.path.getsize(target_path)
        now = int(time.time())
        expires = parse_expiration(expiration_spec, now=now) if expiration_spec else None
        delete_password = generate_random_string(16)

        file_id = _insert_file_row(
            db,
            owner_id=owner_id,
            storage_name=storage_name,
            original_name=original_name,
            detected_type=detected_type,
            size=size,
            now=now,
            expires=expires,
            delete_password=delete_password,
            burn_after_read=burn_after_read,
        )
    except Exception:
        if os.path.lexists(target_path):
            try:
                os.unlink(target_path)
            except OSError:
                pass
        raise

    return {
        "id": file_id,
        "name": storage_name,
        "original_name": original_name,
        "type": detected_type,
        "size": size,
        "created": now,
        "expires": expires,
        "password": delete_password,
        "burn_after_read": bool(burn_after_read),
        "url": build_file_url(config, storage_name),
        "is_symlink": not copy,
    }


def add_local_directory_zip(
    db: sqlite3.Connection,
    source_dir: str | Path,
    config: dict[str, Any],
    owner_id: int | None = None,
    expiration_spec: str | None = None,
    display_name: str | None = None,
    keep_original_name: bool = False,
    slug: str | None = None,
    burn_after_read: bool = False,
) -> dict[str, Any]:
    """Zip a local directory into Tsugu storage and record it in DB."""
    abs_dir = Path(os.path.abspath(os.path.expanduser(str(source_dir))))
    if not abs_dir.is_dir():
        raise ValueError(f"Not a directory: {abs_dir}")

    zip_name = display_name or f"{abs_dir.name}.zip"
    if not zip_name.lower().endswith(".zip"):
        zip_name = f"{zip_name}.zip"
    safe_for_storage = secure_filename(zip_name) or "archive.zip"

    upload_folder = Path(config["UPLOAD_FOLDER"])
    storage_name = build_storage_filename(
        safe_for_storage,
        keep_original_name,
        upload_folder,
        filename_length=int(config.get("FILENAME_LENGTH", 8)),
        collision_policy=str(config.get("COLLISION_POLICY", "reject")),
        slug=slug,
    )
    target_path = upload_folder / storage_name

    try:
        with zipfile.ZipFile(target_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for root, _, filenames in os.walk(abs_dir):
                for fname in sorted(filenames):
                    full_path = Path(root) / fname
                    if full_path.is_file():
                        zf.write(full_path, arcname=full_path.relative_to(abs_dir))

        size = os.path.getsize(target_path)
        now = int(time.time())
        expires = parse_expiration(expiration_spec, now=now) if expiration_spec else None
        delete_password = generate_random_string(16)

        file_id = _insert_file_row(
            db,
            owner_id=owner_id,
            storage_name=storage_name,
            original_name=zip_name,
            detected_type="zip",
            size=size,
            now=now,
            expires=expires,
            delete_password=delete_password,
            burn_after_read=burn_after_read,
        )
    except Exception:
        if os.path.lexists(target_path):
            try:
                os.unlink(target_path)
            except OSError:
                pass
        raise

    return {
        "id": file_id,
        "name": storage_name,
        "original_name": zip_name,
        "type": "zip",
        "size": size,
        "created": now,
        "expires": expires,
        "password": delete_password,
        "burn_after_read": bool(burn_after_read),
        "url": build_file_url(config, storage_name),
        "is_symlink": False,
    }


def update_file_metadata(
    db: sqlite3.Connection,
    file_row: sqlite3.Row | dict[str, Any],
    *,
    original_name: str | None = None,
    expiration_spec: Any = _UNSET,
    burn_after_read: bool | None = None,
) -> dict[str, Any]:
    """Update a file's display name, expiration, and/or burn-after-read flag."""
    new_name = file_row["original_name"]
    if original_name is not None:
        cleaned = secure_filename(original_name.strip())
        if not cleaned:
            raise ValueError("Invalid display filename.")
        new_name = cleaned

    new_expires = file_row["expires"]
    if expiration_spec is not _UNSET:
        new_expires = parse_expiration(expiration_spec) if expiration_spec else None

    new_burn = int(file_row["burn_after_read"])
    if burn_after_read is not None:
        new_burn = 1 if burn_after_read else 0

    db.execute(
        "UPDATE files SET original_name = ?, expires = ?, burn_after_read = ? WHERE id = ?",
        (new_name, new_expires, new_burn, file_row["id"]),
    )
    db.commit()

    return {
        "name": file_row["name"],
        "original_name": new_name,
        "expires": new_expires,
        "burn_after_read": bool(new_burn),
    }


def _chunks_root(config: dict[str, Any]) -> Path:
    root = Path(config["DATA_DIR"]) / "chunks"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _chunk_dir(config: dict[str, Any], upload_id: str) -> Path:
    if not upload_id or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", upload_id):
        raise ValueError("Invalid upload ID.")
    return _chunks_root(config) / upload_id


def init_chunked_upload(
    db: sqlite3.Connection,
    config: dict[str, Any],
    filename: str,
    total_size: int,
    *,
    owner_id: int | None = None,
    expiration_spec: str | None = None,
    slug: str | None = None,
    burn_after_read: bool = False,
) -> dict[str, Any]:
    """Initialize a chunked upload session under <DATA_DIR>/chunks/<upload_id>."""
    if total_size < 0:
        raise ValueError("Invalid file size.")
    max_len = effective_max_file_size(config, logged_in=(owner_id is not None))
    if max_len is not None and total_size > int(max_len):
        raise FileTooLargeError("File size too large.")

    check_storage_limits(db, config["UPLOAD_FOLDER"], total_size, config, owner_id=owner_id)

    safe_name = secure_filename(filename or "") or "upload"
    if slug:
        ext = _extract_extension(safe_name)
        candidate = validate_slug(slug, fallback_ext=ext)
        if os.path.lexists(Path(config["UPLOAD_FOLDER"]) / candidate):
            raise FileExistsError(f"Slug '{candidate}' already exists.")
    if expiration_spec:
        parse_expiration(expiration_spec)

    upload_id = generate_random_string(24)
    cdir = _chunk_dir(config, upload_id)
    cdir.mkdir(parents=True, exist_ok=True)

    meta = {
        "filename": safe_name,
        "total_size": int(total_size),
        "owner_id": owner_id,
        "expiration_spec": expiration_spec,
        "slug": slug,
        "burn_after_read": bool(burn_after_read),
        "created": int(time.time()),
    }
    (cdir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    (cdir / "data.part").write_bytes(b"")

    return {
        "upload_id": upload_id,
        "chunk_size": int(config.get("CHUNK_SIZE") or 20 * 1024 * 1024),
    }


def write_upload_chunk(
    config: dict[str, Any],
    upload_id: str,
    chunk_bytes: bytes,
) -> dict[str, Any]:
    """Append a chunk of bytes to an active chunked upload."""
    cdir = _chunk_dir(config, upload_id)
    meta_path = cdir / "meta.json"
    part_path = cdir / "data.part"
    if not meta_path.is_file() or not part_path.is_file():
        raise FileNotFoundError("Upload session not found.")

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    current_size = part_path.stat().st_size
    if current_size + len(chunk_bytes) > int(meta["total_size"]):
        raise ValueError("Uploaded chunks exceed declared total size.")

    with part_path.open("ab") as f:
        f.write(chunk_bytes)

    return {"received": current_size + len(chunk_bytes), "total": int(meta["total_size"])}


def complete_chunked_upload(
    db: sqlite3.Connection,
    config: dict[str, Any],
    upload_id: str,
) -> dict[str, Any]:
    """Finalize a chunked upload: validate type/quota, move to UPLOAD_FOLDER, record in DB."""
    cdir = _chunk_dir(config, upload_id)
    meta_path = cdir / "meta.json"
    part_path = cdir / "data.part"
    if not meta_path.is_file() or not part_path.is_file():
        raise FileNotFoundError("Upload session not found.")

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    actual_size = part_path.stat().st_size
    if actual_size != int(meta["total_size"]):
        raise ValueError(f"Incomplete upload: expected {meta['total_size']} bytes, got {actual_size}.")

    safe_name = meta["filename"]
    upload_folder = Path(config["UPLOAD_FOLDER"])
    storage_name = build_storage_filename(
        safe_name,
        bool(config.get("KEEP_ORIGINAL_NAME", False)),
        upload_folder,
        filename_length=int(config.get("FILENAME_LENGTH", 8)),
        collision_policy=str(config.get("COLLISION_POLICY", "reject")),
        slug=meta.get("slug"),
    )
    target_path = upload_folder / storage_name

    shutil.move(str(part_path), str(target_path))
    shutil.rmtree(cdir, ignore_errors=True)

    try:
        allowed, detected_type = is_file_allowed(target_path, safe_name, config)
        if not allowed:
            os.unlink(target_path)
            raise PermissionError("File type not allowed.")

        check_storage_limits(db, upload_folder, actual_size, config, owner_id=meta.get("owner_id"))

        now = int(time.time())
        exp_spec = meta.get("expiration_spec")
        expires = parse_expiration(exp_spec, now=now) if exp_spec else None
        delete_password = generate_random_string(16)
        burn = bool(meta.get("burn_after_read", False))

        _insert_file_row(
            db,
            owner_id=meta.get("owner_id"),
            storage_name=storage_name,
            original_name=safe_name,
            detected_type=detected_type,
            size=actual_size,
            now=now,
            expires=expires,
            delete_password=delete_password,
            burn_after_read=burn,
        )
    except Exception:
        if os.path.lexists(target_path):
            try:
                os.unlink(target_path)
            except OSError:
                pass
        raise

    return {
        "message": "File uploaded.",
        "filename": storage_name,
        "original_name": safe_name,
        "password": delete_password,
        "size": actual_size,
        "created": now,
        "expiration": expires,
        "downloads": 0,
        "burn_after_read": burn,
        "url": build_file_url(config, storage_name),
    }


def abort_chunked_upload(config: dict[str, Any], upload_id: str) -> None:
    """Remove a chunked upload directory if present."""
    cdir = _chunk_dir(config, upload_id)
    if cdir.exists():
        shutil.rmtree(cdir, ignore_errors=True)


def cleanup_stale_chunks(data_dir: str | Path, max_age_seconds: int = 86400) -> int:
    """Remove abandoned chunked upload directories older than max_age_seconds."""
    root = Path(data_dir) / "chunks"
    if not root.is_dir():
        return 0
    cutoff = time.time() - max_age_seconds
    removed = 0
    for child in root.iterdir():
        if child.is_dir() and child.stat().st_mtime <= cutoff:
            shutil.rmtree(child, ignore_errors=True)
            removed += 1
    return removed


def delete_file_record(db: sqlite3.Connection, file_row: sqlite3.Row | dict[str, Any], upload_folder: str | Path) -> None:
    """Remove a file or symlink from disk (ignoring missing) and delete its DB row."""
    target_path = Path(upload_folder) / file_row["name"]
    if os.path.lexists(target_path):
        try:
            os.unlink(target_path)
        except FileNotFoundError:
            pass
    db.execute("DELETE FROM files WHERE id = ?", (file_row["id"],))
    db.commit()


def cleanup_expired_files(
    db: sqlite3.Connection,
    upload_folder: str | Path,
    now: int | None = None,
    data_dir: str | Path | None = None,
    stale_chunk_age: int | None = 86400,
) -> int:
    """Delete all expired files from disk and DB (and stale chunks if data_dir given)."""
    cutoff = int(time.time()) if now is None else now
    expired = db.execute(
        "SELECT id, name FROM files WHERE expires IS NOT NULL AND expires <= ?",
        (cutoff,),
    ).fetchall()
    for row in expired:
        delete_file_record(db, row, upload_folder)
    if data_dir is not None and stale_chunk_age:
        cleanup_stale_chunks(data_dir, max_age_seconds=int(stale_chunk_age))
    return len(expired)


def run_doctor(db: sqlite3.Connection, upload_folder: str | Path, fix: bool = False) -> dict[str, Any]:
    """Audit storage vs DB for broken symlinks, missing files, orphaned files, and expired rows."""
    folder = Path(upload_folder)
    now = int(time.time())
    rows = db.execute("SELECT id, name, original_name, expires FROM files").fetchall()
    db_names = {r["name"] for r in rows}

    broken_symlinks: list[dict[str, Any]] = []
    missing_files: list[dict[str, Any]] = []
    expired_files: list[dict[str, Any]] = []
    orphaned_files: list[str] = []

    for r in rows:
        target = folder / r["name"]
        if target.is_symlink() and not target.exists():
            broken_symlinks.append({"id": r["id"], "name": r["name"], "original_name": r["original_name"]})
            if fix:
                delete_file_record(db, r, folder)
        elif not os.path.lexists(target):
            missing_files.append({"id": r["id"], "name": r["name"], "original_name": r["original_name"]})
            if fix:
                delete_file_record(db, r, folder)
        elif r["expires"] is not None and r["expires"] <= now:
            expired_files.append({"id": r["id"], "name": r["name"], "original_name": r["original_name"]})
            if fix:
                delete_file_record(db, r, folder)

    if folder.is_dir():
        for entry in sorted(folder.iterdir()):
            if entry.name not in db_names:
                orphaned_files.append(entry.name)
                if fix:
                    try:
                        entry.unlink()
                    except OSError:
                        pass

    return {
        "broken_symlinks": broken_symlinks,
        "missing_files": missing_files,
        "expired_files": expired_files,
        "orphaned_files": orphaned_files,
        "fixed": fix,
    }
