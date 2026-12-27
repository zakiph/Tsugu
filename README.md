# Tsugu

A lightweight, self-hosted file sharing service (Hatoba v2) packaged as a standard Python package with a global `tsugu` CLI.

## Features

- **Minimalist monochrome UI** with light, true-black dark, and soft-charcoal themes, self-hosted fonts, and zero external frontend CDNs.
- **Chunked & drag-and-drop uploads**, folder traversal, `Ctrl+V` clipboard paste, custom share slugs, and burn-after-read links.
- **In-browser preview & editing** for images, audio, video, and text, plus live search, sortable columns, and countdown timers.
- **Flexible access control**: open, invite-only, or closed registration, per-IP login/upload rate limiting, optional guest size/expiration caps, and `robots.txt` / `X-Robots-Tag` search engine blocking.
- **Storage quotas**: site-wide and per-user storage/file limits (automatically excluding symlinked files added via CLI).
- **LAN/VPN-only Admin Panel** (`/admin`) for live configuration changes, Storage Doctor audits, invite generation, and user/file management.
- **Low-disk email alerts** using Python's standard library `smtplib` (no extra dependencies).
- **Production-ready**: Waitress WSGI server, optional Nginx `X-Accel-Redirect` offloading, and systemd service template.

## Installation

```bash
python -m venv .venv
source .venv/bin/activate
pip install .
```

Or install globally with `pipx`:

```bash
pipx install .
```

Optional content-type detection with Google Magika:

```bash
pip install ".[magika]"
```

## Quick Start

1. Initialize the database (and write a starter `config.toml`):

```bash
tsugu init --write-config
```

2. Create an admin user:

```bash
tsugu user add alice --admin
```

3. Start the server (Waitress, using `[server]` host/port/threads from `config.toml`):

```bash
tsugu serve
```

## Admin Panel

Navigate to `/admin` from a local/LAN/VPN IP (configured in `[security].admin_allowed_networks`, default loopback + RFC 1918 ranges) and sign in with an admin account (`is_admin = 1`). Requests from public IPs return `404`.

From `/admin` you can:
- Monitor users, files, downloads, storage/disk meters, top file types, and recent uploads.
- Edit and persist `config.toml` settings live (with inline `?` tooltips).
- Create/revoke registration invite links and manage users/files.
- Run **Storage Doctor** and send a test SMTP email.

## CLI Usage

The `tsugu` command works from any directory:

```bash
# Add local files (symlinks by default, or --copy)
tsugu add /path/to/video.mkv /path/to/archive.zip --owner alice --expires 7d
tsugu add -C ./notes.txt --slug my-notes --burn -q

# Add a directory recursively or zipped into one archive
tsugu add ./photos --recursive --owner alice
tsugu add ./project --zip --expires 1d

# List, edit, get URLs, or remove files
tsugu ls
tsugu ls --owner alice --search video --urls
tsugu edit 1 --name renamed.mkv --expires 2w --no-burn
tsugu url 1
tsugu rm 1 --yes

# Clean expired files, audit storage, and inspect stats
tsugu clean
tsugu doctor --fix
tsugu stats

# Manage users, invites, API tokens, and config
tsugu user add bob --admin
tsugu user promote alice
tsugu user demote bob
tsugu user ls
tsugu user passwd alice
tsugu invite create --uses 3 --expires 7d
tsugu invite ls
tsugu token create alice --name laptop
tsugu config show
```

## API Token Uploads (`curl`)

Create a token in the web UI (**Tokens** button) or via `tsugu token create <username>` and upload without browser CSRF cookies:

```bash
curl -H "Authorization: Bearer tsu_..." -F "file=@./image.png" http://localhost:5000/api/upload
```

## Configuration

See [`config.example.toml`](config.example.toml) for all available options (`[app]`, `[server]`, `[uploads]`, `[auth]`, `[ui]`, `[security]`, `[logging]`, `[notifications]`). You can also set `TSUGU_SMTP_PASSWORD` in the environment instead of storing an SMTP password in `config.toml`.

Tsugu searches for `config.toml` in this order:
1. `--config` / `TSUGU_CONFIG` environment variable
2. `./config.toml`
3. `${TSUGU_DATA_DIR}/config.toml`
4. `${XDG_CONFIG_HOME:-~/.config}/tsugu/config.toml`
5. Built-in defaults using `${TSUGU_DATA_DIR:-${XDG_DATA_HOME:-~/.local/share}/tsugu}`

## Reverse Proxy & Systemd Deployment

Ready-to-use templates are included in [`deploy/`](deploy/):
- [`deploy/tsugu.service`](deploy/tsugu.service): systemd unit running `tsugu serve`.
- [`deploy/nginx.conf`](deploy/nginx.conf): nginx reverse proxy with `ProxyFix` headers and optional `X-Accel-Redirect` offloading (`x_accel_prefix = "/_protected_files"`).
- For WSGI servers (`gunicorn`, `uwsgi`, etc.), point to `tsugu.wsgi:app`.

## Development & Testing

```bash
pip install -e ".[dev]"
pytest -v
```
