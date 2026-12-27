from __future__ import annotations

import logging
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from flask import Flask
from werkzeug.middleware.proxy_fix import ProxyFix

from tsugu import admin, api, cleanup, db, security, web
from tsugu.config import load_config
from tsugu.notifications import LowDiskMonitor

__version__ = "2.0.0"


def _configure_logging(app: Flask) -> None:
    """Configure root/package logging level and optional rotating file handler."""
    level_name = str(app.config.get("LOG_LEVEL", "INFO")).upper()
    level = getattr(logging, level_name, logging.INFO)
    pkg_logger = logging.getLogger("tsugu")
    pkg_logger.setLevel(level)

    log_file = app.config.get("LOG_FILE")
    if log_file:
        log_path = Path(log_file).expanduser()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if not any(isinstance(h, RotatingFileHandler) and h.baseFilename == str(log_path) for h in pkg_logger.handlers):
            handler = RotatingFileHandler(log_path, maxBytes=5 * 1024 * 1024, backupCount=3)
            handler.setLevel(level)
            handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
            pkg_logger.addHandler(handler)


def create_app(
    config_path: str | Path | None = None,
    config_overrides: dict[str, Any] | None = None,
    start_cleanup: bool = False,
) -> Flask:
    """Create and configure the Tsugu Flask application."""
    app = Flask(__name__)
    load_config(app, config_path=config_path, config_overrides=config_overrides)
    _configure_logging(app)

    trusted_proxies = int(app.config.get("TRUSTED_PROXIES", 0))
    if trusted_proxies > 0:
        app.wsgi_app = ProxyFix(  # type: ignore[assignment]
            app.wsgi_app,
            x_for=trusted_proxies,
            x_proto=trusted_proxies,
            x_host=trusted_proxies,
            x_prefix=trusted_proxies,
        )

    db.init_app(app)
    security.init_app(app)
    web.register_template_filters(app)
    app.extensions["started_at"] = time.time()
    app.extensions["low_disk_monitor"] = LowDiskMonitor()

    app.register_blueprint(web.bp)
    app.register_blueprint(admin.bp)
    url_prefix = str(app.config.get("URL_PREFIX", "/f")).rstrip("/")
    app.add_url_rule(f"{url_prefix}/<filename>", endpoint="web.serve_file", view_func=web.serve_file)
    app.register_blueprint(api.bp)

    if start_cleanup:
        thread, stop_event = cleanup.start_cleanup_thread(app)
        app.extensions["cleanup_thread"] = thread
        app.extensions["cleanup_stop_event"] = stop_event

    return app
