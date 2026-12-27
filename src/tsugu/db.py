from __future__ import annotations

import sqlite3
from flask import Flask, current_app, g


SCHEMA_VERSION = 4


def get_db() -> sqlite3.Connection:
    """Return a per-request SQLite connection with WAL, FK, and busy timeout enabled."""
    if "db" not in g:
        conn = sqlite3.connect(
            current_app.config["DATABASE"],
            timeout=5.0,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        g.db = conn
    return g.db


def close_db(e: BaseException | None = None) -> None:
    """Close the per-request database connection if open."""
    db = g.pop("db", None)
    if db is not None:
        db.close()


def _migrate_v1_to_v2(db: sqlite3.Connection) -> None:
    """Idempotently add v2 columns (downloads, last_accessed, burn_after_read) to files."""
    cols = {row["name"] for row in db.execute("PRAGMA table_info(files)").fetchall()}
    if "downloads" not in cols:
        db.execute("ALTER TABLE files ADD COLUMN downloads INTEGER NOT NULL DEFAULT 0")
    if "last_accessed" not in cols:
        db.execute("ALTER TABLE files ADD COLUMN last_accessed INTEGER")
    if "burn_after_read" not in cols:
        db.execute("ALTER TABLE files ADD COLUMN burn_after_read INTEGER NOT NULL DEFAULT 0")


def _migrate_v3_to_v4(db: sqlite3.Connection) -> None:
    """Idempotently add is_admin column to users."""
    cols = {row["name"] for row in db.execute("PRAGMA table_info(users)").fetchall()}
    if "is_admin" not in cols:
        db.execute("ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0")


def init_db(reset: bool = False) -> None:
    """Initialize database tables and apply schema migrations."""
    db = get_db()
    if reset:
        db.executescript(
            "DROP TABLE IF EXISTS invites;\n"
            "DROP TABLE IF EXISTS api_tokens;\n"
            "DROP TABLE IF EXISTS files;\n"
            "DROP TABLE IF EXISTS users;\n"
            "PRAGMA user_version = 0;\n"
        )
    with current_app.open_resource("schema.sql") as f:
        db.executescript(f.read().decode("utf-8"))

    version = int(db.execute("PRAGMA user_version").fetchone()[0])
    if version < 2:
        _migrate_v1_to_v2(db)
    if version < 4:
        _migrate_v3_to_v4(db)
    if version < SCHEMA_VERSION:
        db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    db.commit()


def ensure_schema() -> None:
    """Ensure required tables and columns exist without resetting existing data."""
    init_db(reset=False)


def init_app(app: Flask) -> None:
    """Register database teardown hook with the Flask app."""
    app.teardown_appcontext(close_db)
