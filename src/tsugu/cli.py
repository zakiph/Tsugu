from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import click
from flask import Flask
from werkzeug.security import generate_password_hash

from tsugu import create_app
from tsugu.cleanup import start_cleanup_thread
from tsugu.config import default_config_file_path, render_default_config
from tsugu.db import ensure_schema, get_db, init_db
from tsugu.security import generate_api_token
from tsugu.storage import (
    _UNSET,
    add_local_directory_zip,
    add_local_file,
    build_file_url,
    cleanup_expired_files,
    delete_file_record,
    generate_random_string,
    parse_expiration,
    run_doctor,
    update_file_metadata,
)
from tsugu.web import format_bytes, format_timestamp


def _make_app(ctx: click.Context, start_cleanup: bool = False) -> Flask:
    config_path = ctx.obj.get("config_path") if ctx.obj else None
    return create_app(config_path=config_path, start_cleanup=start_cleanup)


def _resolve_owner_id(db, owner_name: str | None) -> int | None:
    if not owner_name:
        return None
    row = db.execute("SELECT id FROM users WHERE username = ?", (owner_name,)).fetchone()
    if row is None:
        raise click.ClickException(f"User '{owner_name}' does not exist.")
    return int(row["id"])


def _resolve_file_target(db, target: str):
    """Resolve a target by numeric ID, exact share name, or unique original_name."""
    if target.isdigit():
        row = db.execute("SELECT * FROM files WHERE id = ?", (int(target),)).fetchone()
        if row is not None:
            return row

    row = db.execute("SELECT * FROM files WHERE name = ?", (target,)).fetchone()
    if row is not None:
        return row

    matches = db.execute(
        "SELECT * FROM files WHERE original_name = ?",
        (target,),
    ).fetchall()
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        ids = ", ".join(f"{m['id']} ({m['name']})" for m in matches)
        raise click.ClickException(
            f"Multiple files match '{target}': {ids}. Specify ID or share name instead."
        )
    raise click.ClickException(f"File '{target}' not found.")


@click.group()
@click.option(
    "-c",
    "--config",
    "config_path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Path to config.toml.",
)
@click.pass_context
def main(ctx: click.Context, config_path: Path | None) -> None:
    """Tsugu — lightweight self-hosted file sharing."""
    ctx.ensure_object(dict)
    ctx.obj["config_path"] = config_path


@main.command("init")
@click.option("--reset", is_flag=True, help="Drop and recreate database tables.")
@click.option("--write-config", is_flag=True, help="Write a starter config.toml if missing.")
@click.pass_context
def init_cmd(ctx: click.Context, reset: bool, write_config: bool) -> None:
    """Initialize the Tsugu database (and optionally write config.toml)."""
    if reset and not click.confirm("This will delete all existing users, files, and tokens. Continue?"):
        raise click.Abort()

    app = _make_app(ctx)
    with app.app_context():
        init_db(reset=reset)
        click.echo(f"Initialized database at {app.config['DATABASE']}")

    if write_config:
        target = ctx.obj.get("config_path") or default_config_file_path()
        if target.exists():
            click.echo(f"Config already exists at {target} (not overwritten).")
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(render_default_config(), encoding="utf-8")
            click.echo(f"Wrote starter config to {target}")


@main.command("serve")
@click.option("--host", default=None, help="Bind host (defaults to [server].host).")
@click.option("--port", default=None, type=int, help="Bind port (defaults to [server].port).")
@click.option("--threads", default=None, type=int, help="Waitress worker threads (defaults to [server].threads).")
@click.option("--debug", is_flag=True, help="Run Flask development server with debug mode.")
@click.option("--no-cleanup", is_flag=True, help="Disable background expired-file cleanup.")
@click.pass_context
def serve_cmd(
    ctx: click.Context,
    host: str | None,
    port: int | None,
    threads: int | None,
    debug: bool,
    no_cleanup: bool,
) -> None:
    """Start the Tsugu web server."""
    app = _make_app(ctx, start_cleanup=False)
    with app.app_context():
        ensure_schema()

    bind_host = host or app.config.get("SERVER_HOST", "0.0.0.0")
    bind_port = port if port is not None else int(app.config.get("SERVER_PORT", 5000))
    worker_threads = threads if threads is not None else int(app.config.get("SERVER_THREADS", 8))

    if not no_cleanup:
        start_cleanup_thread(app)

    if debug:
        app.run(host=bind_host, port=bind_port, debug=True, use_reloader=False)
        return

    from waitress import serve

    click.echo(f"Serving Tsugu on http://{bind_host}:{bind_port} (threads={worker_threads})")
    serve(app, host=bind_host, port=bind_port, threads=worker_threads)


@main.command("add")
@click.argument("paths", nargs=-1, required=True, type=click.Path(path_type=Path))
@click.option("-C", "--copy", "copy_file", is_flag=True, help="Copy files instead of symlinking.")
@click.option("-r", "--recursive", is_flag=True, help="Recursively add files inside directories.")
@click.option("--zip", "zip_dirs", is_flag=True, help="Zip each directory into a single .zip share.")
@click.option("-o", "--owner", default=None, help="Owner username (defaults to config default_owner).")
@click.option("-e", "--expires", default=None, help="Expiration duration (e.g. 30m, 6h, 1d, 2w, or 0).")
@click.option("-n", "--name", "display_name", default=None, help="Custom display filename (single item).")
@click.option("--slug", default=None, help="Custom share slug (single item).")
@click.option("--burn", is_flag=True, help="Burn after first download.")
@click.option("--keep-name", is_flag=True, help="Keep original filename on disk.")
@click.option("-q", "--url-only", is_flag=True, help="Print only the resulting share URL(s).")
@click.pass_context
def add_cmd(
    ctx: click.Context,
    paths: tuple[Path, ...],
    copy_file: bool,
    recursive: bool,
    zip_dirs: bool,
    owner: str | None,
    expires: str | None,
    display_name: str | None,
    slug: str | None,
    burn: bool,
    keep_name: bool,
    url_only: bool,
) -> None:
    """Add local files or directories to Tsugu (symlinked by default)."""
    if (display_name or slug) and len(paths) > 1:
        raise click.ClickException("--name and --slug can only be used with a single item.")
    if recursive and zip_dirs:
        raise click.ClickException("Choose either --recursive or --zip, not both.")

    app = _make_app(ctx)
    with app.app_context():
        ensure_schema()
        db = get_db()
        effective_owner = owner if owner is not None else app.config.get("DEFAULT_OWNER")
        owner_id = _resolve_owner_id(db, effective_owner)

        had_error = False
        for path in paths:
            try:
                if path.is_dir():
                    if zip_dirs:
                        record = add_local_directory_zip(
                            db=db,
                            source_dir=path,
                            config=app.config,
                            owner_id=owner_id,
                            expiration_spec=expires,
                            display_name=display_name,
                            keep_original_name=keep_name,
                            slug=slug,
                            burn_after_read=burn,
                        )
                        if url_only:
                            click.echo(record["url"])
                        else:
                            burn_tag = ", burn" if burn else ""
                            click.echo(
                                f"[{record['id']}] {record['original_name']} "
                                f"({format_bytes(record['size'])}, zipped{burn_tag}) -> {record['url']}"
                            )
                    elif recursive:
                        if slug or display_name:
                            raise click.ClickException("--slug and --name cannot be used with --recursive.")
                        for sub in sorted(p for p in path.rglob("*") if p.is_file()):
                            rec = add_local_file(
                                db=db,
                                source_path=sub,
                                config=app.config,
                                owner_id=owner_id,
                                copy=copy_file,
                                expiration_spec=expires,
                                keep_original_name=keep_name,
                                burn_after_read=burn,
                            )
                            if url_only:
                                click.echo(rec["url"])
                            else:
                                mode = "copied" if copy_file else "symlinked"
                                click.echo(
                                    f"[{rec['id']}] {rec['original_name']} "
                                    f"({format_bytes(rec['size'])}, {mode}) -> {rec['url']}"
                                )
                    else:
                        raise ValueError("Path is a directory. Use --recursive or --zip.")
                else:
                    record = add_local_file(
                        db=db,
                        source_path=path,
                        config=app.config,
                        owner_id=owner_id,
                        copy=copy_file,
                        expiration_spec=expires,
                        display_name=display_name,
                        keep_original_name=keep_name,
                        slug=slug,
                        burn_after_read=burn,
                    )
                    if url_only:
                        click.echo(record["url"])
                    else:
                        mode = "copied" if copy_file else "symlinked"
                        burn_tag = ", burn" if burn else ""
                        click.echo(
                            f"[{record['id']}] {record['original_name']} "
                            f"({format_bytes(record['size'])}, {mode}{burn_tag}) -> {record['url']}"
                        )
            except (FileNotFoundError, FileExistsError, ValueError, OSError) as exc:
                click.echo(f"Error adding {path}: {exc}", err=True)
                had_error = True

        if had_error:
            raise SystemExit(1)


@main.command("ls")
@click.option(
    "--order",
    type=click.Choice(["id", "name", "size", "created", "expires"], case_sensitive=False),
    default="id",
    show_default=True,
    help="Sort column.",
)
@click.option("--desc", is_flag=True, help="Sort descending.")
@click.option("--owner", default=None, help="Filter by owner username.")
@click.option("--search", default=None, help="Filter by original or share filename.")
@click.option("--urls", is_flag=True, help="Include full share URLs.")
@click.option("--json", "as_json", is_flag=True, help="Output JSON.")
@click.pass_context
def ls_cmd(
    ctx: click.Context,
    order: str,
    desc: bool,
    owner: str | None,
    search: str | None,
    urls: bool,
    as_json: bool,
) -> None:
    """List files stored in Tsugu."""
    app = _make_app(ctx)
    with app.app_context():
        ensure_schema()
        db = get_db()

        col_map = {
            "id": "f.id",
            "name": "f.original_name",
            "size": "f.size",
            "created": "f.created",
            "expires": "f.expires",
        }
        order_col = col_map[order.lower()]
        direction = "DESC" if desc else "ASC"

        where_clauses: list[str] = []
        params: list[Any] = []

        if owner:
            where_clauses.append("u.username = ?")
            params.append(owner)
        if search:
            where_clauses.append("(f.original_name LIKE ? OR f.name LIKE ?)")
            like_q = f"%{search}%"
            params.extend([like_q, like_q])

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        query = (
            "SELECT f.id, f.name, f.original_name, f.type, f.size, f.created, f.expires, "
            "f.downloads, f.last_accessed, f.burn_after_read, "
            "u.username AS owner_name "
            "FROM files f LEFT JOIN users u ON f.owner = u.id "
            f"{where_sql} "
            f"ORDER BY {order_col} {direction}"
        )
        rows = db.execute(query, params).fetchall()
        upload_folder = Path(app.config["UPLOAD_FOLDER"])
        now = int(time.time())

        if as_json:
            payload = []
            for r in rows:
                target = upload_folder / r["name"]
                is_link = target.is_symlink()
                broken = is_link and not target.exists()
                payload.append(
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "original_name": r["original_name"],
                        "type": r["type"],
                        "size": r["size"],
                        "owner": r["owner_name"],
                        "created": r["created"],
                        "expires": r["expires"],
                        "downloads": r["downloads"],
                        "last_accessed": r["last_accessed"],
                        "burn_after_read": bool(r["burn_after_read"]),
                        "url": build_file_url(app.config, r["name"]),
                        "is_symlink": is_link,
                        "broken_symlink": broken,
                    }
                )
            click.echo(json.dumps(payload, indent=2))
            return

        if not rows:
            click.echo("No files found.")
            return

        header = f"{'ID':<4} {'Share':<14} {'Name':<24} {'Size':>8} {'DL':>4} {'Owner':<10} {'Status':<20}"
        if urls:
            header += " URL"
        click.echo(header)
        click.echo("-" * len(header))

        for r in rows:
            target = upload_folder / r["name"]
            is_link = target.is_symlink()
            broken = is_link and not target.exists()

            if broken:
                status = "BROKEN SYMLINK"
            elif r["expires"] is not None:
                status = "EXPIRED" if r["expires"] <= now else f"exp {format_timestamp(r['expires'])}"
            else:
                status = format_timestamp(r["created"])

            if r["burn_after_read"]:
                status = f"[BURN] {status}"

            owner_disp = r["owner_name"] or "-"
            orig_disp = r["original_name"]
            if len(orig_disp) > 23:
                orig_disp = orig_disp[:20] + "..."
            share_disp = r["name"]
            if len(share_disp) > 13:
                share_disp = share_disp[:10] + "..."

            line = (
                f"{r['id']:<4} {share_disp:<14} {orig_disp:<24} "
                f"{format_bytes(r['size']):>8} {r['downloads']:>4} {owner_disp:<10} {status:<20}"
            )
            if urls:
                line += f" {build_file_url(app.config, r['name'])}"
            click.echo(line)


main.add_command(ls_cmd, name="list")


@main.command("rm")
@click.argument("targets", nargs=-1, required=True)
@click.option("-y", "--yes", is_flag=True, help="Skip confirmation prompt.")
@click.pass_context
def rm_cmd(ctx: click.Context, targets: tuple[str, ...], yes: bool) -> None:
    """Remove files by ID, share name, or original filename."""
    app = _make_app(ctx)
    with app.app_context():
        ensure_schema()
        db = get_db()
        rows = [_resolve_file_target(db, t) for t in targets]

        if not yes:
            names = ", ".join(f"{r['original_name']} ({r['name']})" for r in rows)
            if not click.confirm(f"Delete {len(rows)} file(s): {names}?"):
                raise click.Abort()

        for row in rows:
            delete_file_record(db, row, app.config["UPLOAD_FOLDER"])
            click.echo(f"Deleted [{row['id']}] {row['original_name']} ({row['name']})")


main.add_command(rm_cmd, name="delete")


@main.command("url")
@click.argument("target")
@click.pass_context
def url_cmd(ctx: click.Context, target: str) -> None:
    """Print the share URL for a file by ID, share name, or original name."""
    app = _make_app(ctx)
    with app.app_context():
        ensure_schema()
        db = get_db()
        row = _resolve_file_target(db, target)
        click.echo(build_file_url(app.config, row["name"]))


@main.command("edit")
@click.argument("target")
@click.option("-n", "--name", "display_name", default=None, help="New display filename.")
@click.option("-e", "--expires", default=None, help="New expiration (e.g. 1d, 30m, or 0 for never).")
@click.option("--burn/--no-burn", default=None, help="Enable or disable burn-after-download.")
@click.pass_context
def edit_cmd(
    ctx: click.Context,
    target: str,
    display_name: str | None,
    expires: str | None,
    burn: bool | None,
) -> None:
    """Edit metadata for an existing file."""
    app = _make_app(ctx)
    with app.app_context():
        ensure_schema()
        db = get_db()
        row = _resolve_file_target(db, target)
        exp_arg = expires if expires is not None else _UNSET
        try:
            updated = update_file_metadata(
                db,
                row,
                original_name=display_name,
                expiration_spec=exp_arg,
                burn_after_read=burn,
            )
        except ValueError as exc:
            raise click.ClickException(str(exc))
        click.echo(
            f"Updated [{row['id']}] {updated['original_name']} ({updated['name']})"
            + (" [BURN]" if updated["burn_after_read"] else "")
        )


@main.command("doctor")
@click.option("--fix", is_flag=True, help="Remove broken symlinks, missing/expired rows, and orphaned files.")
@click.pass_context
def doctor_cmd(ctx: click.Context, fix: bool) -> None:
    """Audit Tsugu storage and database for inconsistencies."""
    app = _make_app(ctx)
    with app.app_context():
        ensure_schema()
        db = get_db()
        report = run_doctor(db, app.config["UPLOAD_FOLDER"], fix=fix)
        click.echo(f"Broken symlinks: {len(report['broken_symlinks'])}")
        click.echo(f"Missing files:   {len(report['missing_files'])}")
        click.echo(f"Expired rows:    {len(report['expired_files'])}")
        click.echo(f"Orphaned files:  {len(report['orphaned_files'])}")
        if fix:
            click.echo("Cleanup applied.")


@main.command("clean")
@click.pass_context
def clean_cmd(ctx: click.Context) -> None:
    """Delete all expired files immediately."""
    app = _make_app(ctx)
    with app.app_context():
        ensure_schema()
        db = get_db()
        count = cleanup_expired_files(
            db,
            app.config["UPLOAD_FOLDER"],
            data_dir=app.config.get("DATA_DIR"),
            stale_chunk_age=app.config.get("STALE_CHUNK_AGE"),
        )
        click.echo(f"Removed {count} expired file(s).")


@main.command("stats")
@click.pass_context
def stats_cmd(ctx: click.Context) -> None:
    """Print site statistics."""
    app = _make_app(ctx)
    with app.app_context():
        ensure_schema()
        db = get_db()
        now = int(time.time())
        month_ago = now - 30 * 86400

        users = db.execute("SELECT created FROM users").fetchall()
        files = db.execute("SELECT name, size, type, created FROM files").fetchall()
        upload_folder = Path(app.config["UPLOAD_FOLDER"])

        broken_symlinks = 0
        stored_size = 0
        symlink_size = 0
        for f in files:
            target = upload_folder / f["name"]
            if target.is_symlink():
                symlink_size += f["size"]
                if not target.exists():
                    broken_symlinks += 1
            else:
                stored_size += f["size"]

        click.echo(f"Users: {len(users)} (new in 30d: {sum(1 for u in users if u['created'] > month_ago)})")
        click.echo(f"Files: {len(files)} (new in 30d: {sum(1 for f in files if f['created'] > month_ago)})")
        click.echo(f"Stored size: {format_bytes(stored_size)} ({stored_size} bytes)")
        if symlink_size > 0:
            click.echo(f"Symlinked size: {format_bytes(symlink_size)} ({symlink_size} bytes)")
        click.echo(f"Broken symlinks: {broken_symlinks}")

        type_counts = db.execute(
            "SELECT type, COUNT(*) AS cnt FROM files GROUP BY type ORDER BY cnt DESC"
        ).fetchall()
        if type_counts:
            click.echo("Files per type:")
            for row in type_counts:
                click.echo(f"  {row['type']}: {row['cnt']}")


@main.group("user")
def user_group() -> None:
    """Manage Tsugu users."""


@user_group.command("add")
@click.argument("username")
@click.option("--password", default=None, help="Password (prompted securely if omitted).")
@click.option("--admin", "is_admin", is_flag=True, help="Grant admin privileges.")
@click.pass_context
def user_add_cmd(ctx: click.Context, username: str, password: str | None, is_admin: bool) -> None:
    """Create a new user."""
    username = username.strip()
    if len(username) < 4 or len(username) > 20:
        raise click.ClickException("Username must be between 4 and 20 characters.")

    if password is None:
        password = click.prompt("Password", hide_input=True, confirmation_prompt=True)
    if len(password) < 8:
        raise click.ClickException("Password must be at least 8 characters.")

    app = _make_app(ctx)
    with app.app_context():
        ensure_schema()
        db = get_db()
        if db.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone() is not None:
            raise click.ClickException(f"User '{username}' already exists.")
        db.execute(
            "INSERT INTO users (username, password, created, is_admin) VALUES (?, ?, ?, ?)",
            (username, generate_password_hash(password), int(time.time()), 1 if is_admin else 0),
        )
        db.commit()
        role_note = " (admin)" if is_admin else ""
        click.echo(f"User '{username}' created{role_note}.")


@user_group.command("promote")
@click.argument("username")
@click.pass_context
def user_promote_cmd(ctx: click.Context, username: str) -> None:
    """Grant admin privileges to a user."""
    app = _make_app(ctx)
    with app.app_context():
        ensure_schema()
        db = get_db()
        cur = db.execute("UPDATE users SET is_admin = 1 WHERE username = ?", (username,))
        db.commit()
        if cur.rowcount == 0:
            raise click.ClickException(f"User '{username}' not found.")
        click.echo(f"User '{username}' promoted to admin.")


@user_group.command("demote")
@click.argument("username")
@click.pass_context
def user_demote_cmd(ctx: click.Context, username: str) -> None:
    """Revoke admin privileges from a user."""
    app = _make_app(ctx)
    with app.app_context():
        ensure_schema()
        db = get_db()
        cur = db.execute("UPDATE users SET is_admin = 0 WHERE username = ?", (username,))
        db.commit()
        if cur.rowcount == 0:
            raise click.ClickException(f"User '{username}' not found.")
        click.echo(f"User '{username}' demoted.")


@user_group.command("rm")
@click.argument("username")
@click.pass_context
def user_rm_cmd(ctx: click.Context, username: str) -> None:
    """Delete a user (owned files become unowned)."""
    app = _make_app(ctx)
    with app.app_context():
        ensure_schema()
        db = get_db()
        row = db.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
        if row is None:
            raise click.ClickException(f"User '{username}' not found.")
        db.execute("DELETE FROM users WHERE id = ?", (row["id"],))
        db.commit()
        click.echo(f"User '{username}' deleted.")


@user_group.command("ls")
@click.pass_context
def user_ls_cmd(ctx: click.Context) -> None:
    """List all users."""
    app = _make_app(ctx)
    with app.app_context():
        ensure_schema()
        db = get_db()
        rows = db.execute(
            "SELECT u.id, u.username, u.is_admin, u.created, COUNT(f.id) AS file_count "
            "FROM users u LEFT JOIN files f ON f.owner = u.id "
            "GROUP BY u.id ORDER BY u.id ASC"
        ).fetchall()
        if not rows:
            click.echo("No users found.")
            return
        click.echo(f"{'ID':<4} {'Username':<20} {'Role':<7} {'Files':>6}  {'Created'}")
        click.echo("-" * 62)
        for r in rows:
            role = "admin" if r["is_admin"] else "user"
            click.echo(
                f"{r['id']:<4} {r['username']:<20} {role:<7} {r['file_count']:>6}  {format_timestamp(r['created'])}"
            )


@user_group.command("passwd")
@click.argument("username")
@click.option("--password", default=None, help="New password (prompted securely if omitted).")
@click.pass_context
def user_passwd_cmd(ctx: click.Context, username: str, password: str | None) -> None:
    """Change a user's password."""
    if password is None:
        password = click.prompt("New password", hide_input=True, confirmation_prompt=True)
    if len(password) < 8:
        raise click.ClickException("Password must be at least 8 characters.")

    app = _make_app(ctx)
    with app.app_context():
        ensure_schema()
        db = get_db()
        row = db.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
        if row is None:
            raise click.ClickException(f"User '{username}' not found.")
        db.execute(
            "UPDATE users SET password = ? WHERE id = ?",
            (generate_password_hash(password), row["id"]),
        )
        db.commit()
        click.echo(f"Password updated for '{username}'.")


@main.group("token")
def token_group() -> None:
    """Manage API tokens for CLI and curl uploads."""


@token_group.command("create")
@click.argument("username")
@click.option("--name", default="default", show_default=True, help="Label for this token.")
@click.pass_context
def token_create_cmd(ctx: click.Context, username: str, name: str) -> None:
    """Create an API token for USERNAME."""
    app = _make_app(ctx)
    with app.app_context():
        ensure_schema()
        db = get_db()
        user_id = _resolve_owner_id(db, username)
        raw_token, prefix, token_hash = generate_api_token()
        db.execute(
            "INSERT INTO api_tokens (user_id, name, token_hash, prefix, created) VALUES (?, ?, ?, ?, ?)",
            (user_id, name.strip() or "default", token_hash, prefix, int(time.time())),
        )
        db.commit()
        click.echo(f"Created token '{name}' for '{username}':")
        click.echo(raw_token)
        click.echo("Save this token now — it will not be shown again.")


@token_group.command("ls")
@click.option("--user", "username", default=None, help="Filter by username.")
@click.pass_context
def token_ls_cmd(ctx: click.Context, username: str | None) -> None:
    """List API tokens."""
    app = _make_app(ctx)
    with app.app_context():
        ensure_schema()
        db = get_db()
        if username:
            rows = db.execute(
                "SELECT t.id, t.prefix, t.name, u.username, t.created, t.last_used "
                "FROM api_tokens t JOIN users u ON t.user_id = u.id "
                "WHERE u.username = ? ORDER BY t.id ASC",
                (username,),
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT t.id, t.prefix, t.name, u.username, t.created, t.last_used "
                "FROM api_tokens t JOIN users u ON t.user_id = u.id "
                "ORDER BY t.id ASC"
            ).fetchall()
        if not rows:
            click.echo("No API tokens found.")
            return
        click.echo(f"{'ID':<4} {'Prefix':<14} {'Name':<16} {'User':<14} {'Last Used'}")
        click.echo("-" * 70)
        for r in rows:
            last_used = format_timestamp(r["last_used"]) if r["last_used"] else "never"
            click.echo(f"{r['id']:<4} {r['prefix']:<14} {r['name']:<16} {r['username']:<14} {last_used}")


@token_group.command("revoke")
@click.argument("target")
@click.pass_context
def token_revoke_cmd(ctx: click.Context, target: str) -> None:
    """Revoke an API token by numeric ID or prefix."""
    app = _make_app(ctx)
    with app.app_context():
        ensure_schema()
        db = get_db()
        row = None
        if target.isdigit():
            row = db.execute("SELECT id, prefix, name FROM api_tokens WHERE id = ?", (int(target),)).fetchone()
        if row is None:
            row = db.execute("SELECT id, prefix, name FROM api_tokens WHERE prefix = ?", (target,)).fetchone()
        if row is None:
            raise click.ClickException(f"Token '{target}' not found.")
        db.execute("DELETE FROM api_tokens WHERE id = ?", (row["id"],))
        db.commit()
        click.echo(f"Revoked token [{row['id']}] {row['name']} ({row['prefix']}).")


@main.group("invite")
def invite_group() -> None:
    """Manage registration invite codes."""


@invite_group.command("create")
@click.option("--uses", default=1, show_default=True, type=int, help="Max uses (0 for unlimited).")
@click.option("-e", "--expires", default=None, help="Expiration duration (e.g. 1d, 7d, 0).")
@click.option("--by", "creator", default=None, help="Creator username.")
@click.option("-q", "--url-only", is_flag=True, help="Print only the invite URL.")
@click.pass_context
def invite_create_cmd(
    ctx: click.Context,
    uses: int,
    expires: str | None,
    creator: str | None,
    url_only: bool,
) -> None:
    """Create a registration invite code."""
    app = _make_app(ctx)
    with app.app_context():
        ensure_schema()
        db = get_db()
        creator_id = _resolve_owner_id(db, creator)
        now = int(time.time())
        try:
            exp_ts = parse_expiration(expires, now=now) if expires else None
        except ValueError as exc:
            raise click.ClickException(str(exc))

        code = generate_random_string(12)
        db.execute(
            "INSERT INTO invites (code, created_by, max_uses, uses, created, expires) VALUES (?, ?, ?, 0, ?, ?)",
            (code, creator_id, max(0, int(uses)), now, exp_ts),
        )
        db.commit()

        url = f"{app.config['SCHEME']}://{app.config['DOMAIN']}/login?invite={code}"
        if url_only:
            click.echo(url)
        else:
            uses_label = "unlimited" if uses <= 0 else str(uses)
            click.echo(f"Invite code: {code} (uses: {uses_label})")
            click.echo(f"Invite URL:  {url}")


@invite_group.command("ls")
@click.pass_context
def invite_ls_cmd(ctx: click.Context) -> None:
    """List registration invite codes."""
    app = _make_app(ctx)
    with app.app_context():
        ensure_schema()
        db = get_db()
        rows = db.execute(
            "SELECT i.id, i.code, i.max_uses, i.uses, i.created, i.expires, u.username AS creator "
            "FROM invites i LEFT JOIN users u ON i.created_by = u.id ORDER BY i.id ASC"
        ).fetchall()
        if not rows:
            click.echo("No invites found.")
            return

        now = int(time.time())
        click.echo(f"{'ID':<4} {'Code':<14} {'Uses':<8} {'Status':<10} {'Creator':<12} {'Expires'}")
        click.echo("-" * 72)
        for r in rows:
            max_u = r["max_uses"]
            uses_disp = f"{r['uses']}/{'∞' if max_u <= 0 else max_u}"
            if r["expires"] is not None and r["expires"] <= now:
                status = "expired"
            elif max_u > 0 and r["uses"] >= max_u:
                status = "exhausted"
            else:
                status = "active"
            exp_disp = format_timestamp(r["expires"]) if r["expires"] else "never"
            creator_disp = r["creator"] or "-"
            click.echo(f"{r['id']:<4} {r['code']:<14} {uses_disp:<8} {status:<10} {creator_disp:<12} {exp_disp}")


@invite_group.command("revoke")
@click.argument("target")
@click.pass_context
def invite_revoke_cmd(ctx: click.Context, target: str) -> None:
    """Revoke an invite code by numeric ID or code."""
    app = _make_app(ctx)
    with app.app_context():
        ensure_schema()
        db = get_db()
        row = None
        if target.isdigit():
            row = db.execute("SELECT id, code FROM invites WHERE id = ?", (int(target),)).fetchone()
        if row is None:
            row = db.execute("SELECT id, code FROM invites WHERE code = ?", (target,)).fetchone()
        if row is None:
            raise click.ClickException(f"Invite '{target}' not found.")
        db.execute("DELETE FROM invites WHERE id = ?", (row["id"],))
        db.commit()
        click.echo(f"Revoked invite [{row['id']}] {row['code']}.")


@main.group("config")
def config_group() -> None:
    """Inspect or initialize Tsugu configuration."""


@config_group.command("show")
@click.pass_context
def config_show_cmd(ctx: click.Context) -> None:
    """Print active configuration (with SECRET_KEY redacted)."""
    app = _make_app(ctx)
    click.echo(f"Config file: {app.config.get('CONFIG_PATH') or '(defaults)'}")
    keys = [
        "TITLE",
        "SUBTITLE",
        "SCHEME",
        "DOMAIN",
        "SERVER_HOST",
        "SERVER_PORT",
        "SERVER_THREADS",
        "DATA_DIR",
        "DATABASE",
        "UPLOAD_FOLDER",
        "TEMP_DIR",
        "FILE_EXTENSIONS",
        "IS_BLACKLIST",
        "MAX_CONTENT_LENGTH",
        "MAX_TOTAL_STORAGE",
        "MAX_USER_STORAGE",
        "MAX_USER_FILES",
        "ANONYMOUS_MAX_FILE_SIZE",
        "ANONYMOUS_MAX_EXPIRATION",
        "ALLOW_CUSTOM_SLUG",
        "STALE_CHUNK_AGE",
        "FILE_CACHE_MAX_AGE",
        "MIN_FREE_SPACE",
        "CHUNK_SIZE",
        "KEEP_ORIGINAL_NAME",
        "COLLISION_POLICY",
        "FILENAME_LENGTH",
        "URL_PREFIX",
        "EXPIRATION_OPTIONS",
        "DEFAULT_EXPIRATION",
        "DELETION_INTERVAL",
        "ALLOW_ANONYMOUS_UPLOAD",
        "INLINE_EXTENSIONS",
        "DISABLE_LOGIN",
        "REGISTRATION_MODE",
        "DEFAULT_OWNER",
        "CORNER_IMAGE",
        "FAVICON",
        "DEFAULT_THEME",
        "SHOW_MAX_UPLOAD_SIZE",
        "LOGIN_ALLOWED_NETWORKS",
        "ADMIN_ALLOWED_NETWORKS",
        "TRUSTED_PROXIES",
        "CSRF_ENABLED",
        "LOGIN_RATE_LIMIT",
        "LOGIN_RATE_WINDOW",
        "UPLOAD_RATE_LIMIT",
        "UPLOAD_RATE_WINDOW",
        "ROBOTS_DISALLOW",
        "LOG_LEVEL",
        "LOG_FILE",
        "LOW_DISK_THRESHOLD",
        "LOW_DISK_COOLDOWN",
        "SMTP_HOST",
        "SMTP_PORT",
        "SMTP_USE_TLS",
        "SMTP_USERNAME",
        "EMAIL_FROM",
        "EMAIL_TO",
        "SESSION_COOKIE_SECURE",
    ]
    for key in keys:
        click.echo(f"{key}: {app.config.get(key)}")
    click.echo(f"SMTP_PASSWORD: {'<redacted>' if app.config.get('SMTP_PASSWORD') else '(not set)'}")
    click.echo("SECRET_KEY: <redacted>")


@config_group.command("init")
@click.option("--path", "target_path", type=click.Path(dir_okay=False, path_type=Path), default=None)
@click.option("--force", is_flag=True, help="Overwrite existing config file.")
@click.pass_context
def config_init_cmd(ctx: click.Context, target_path: Path | None, force: bool) -> None:
    """Write a starter config.toml file."""
    target = target_path or ctx.obj.get("config_path") or default_config_file_path()
    if target.exists() and not force:
        raise click.ClickException(f"Config already exists at {target}. Use --force to overwrite.")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_default_config(), encoding="utf-8")
    click.echo(f"Wrote config to {target}")
