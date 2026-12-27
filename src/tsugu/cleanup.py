from __future__ import annotations

import logging
from threading import Event, Thread
from flask import Flask

from tsugu.db import get_db
from tsugu.storage import cleanup_expired_files

logger = logging.getLogger(__name__)


def start_cleanup_thread(app: Flask, stop_event: Event | None = None) -> tuple[Thread, Event]:
    """Start a resilient daemon thread that periodically removes expired files."""
    event = stop_event or Event()
    interval = max(1, int(app.config.get("DELETION_INTERVAL", 60)))

    def _worker() -> None:
        while not event.is_set():
            try:
                with app.app_context():
                    db = get_db()
                    cleanup_expired_files(
                        db,
                        app.config["UPLOAD_FOLDER"],
                        data_dir=app.config.get("DATA_DIR"),
                        stale_chunk_age=app.config.get("STALE_CHUNK_AGE"),
                    )
                    monitor = app.extensions.get("low_disk_monitor")
                    if monitor is not None:
                        monitor.check_and_notify(app.config)
            except Exception:
                logger.exception("Error while cleaning up expired files")
            event.wait(interval)

    thread = Thread(target=_worker, name="tsugu-cleanup", daemon=True)
    thread.start()
    return thread, event
