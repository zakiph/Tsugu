from __future__ import annotations

import logging
import shutil
import smtplib
import ssl
import time
from email.message import EmailMessage
from threading import Lock
from typing import Any


logger = logging.getLogger(__name__)


def _format_bytes(size: int | float) -> str:
    value = float(size)
    if value <= 0:
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB", "PB"]
    idx = 0
    while value >= 1024.0 and idx < len(units) - 1:
        value /= 1024.0
        idx += 1
    if idx == 0 or value >= 10 or value.is_integer():
        return f"{value:.0f} {units[idx]}"
    return f"{value:.1f} {units[idx]}"


def is_email_configured(config: dict[str, Any]) -> bool:
    """Return True when both SMTP host and recipient address are configured."""
    return bool((config.get("SMTP_HOST") or "").strip() and (config.get("EMAIL_TO") or "").strip())


def send_email(config: dict[str, Any], subject: str, body: str) -> None:
    """Send a plain-text email via SMTP using Python's standard library."""
    host = str(config.get("SMTP_HOST") or "").strip()
    recipient = str(config.get("EMAIL_TO") or "").strip()
    if not host or not recipient:
        raise ValueError("SMTP host and recipient email must be configured.")

    port = int(config.get("SMTP_PORT", 587))
    use_tls = bool(config.get("SMTP_USE_TLS", True))
    username = str(config.get("SMTP_USERNAME") or "").strip()
    password = str(config.get("SMTP_PASSWORD") or "")
    domain_host = str(config.get("DOMAIN", "localhost")).split(":")[0] or "localhost"
    sender = str(config.get("EMAIL_FROM") or "").strip() or username or f"tsugu@{domain_host}"

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = recipient
    msg.set_content(body)

    if port == 465:
        ctx = ssl.create_default_context()
        with smtplib.SMTP_SSL(host, port, timeout=15, context=ctx) as server:
            if username:
                server.login(username, password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=15) as server:
            if use_tls:
                server.ehlo()
                server.starttls(context=ssl.create_default_context())
                server.ehlo()
            if username:
                server.login(username, password)
            server.send_message(msg)


class LowDiskMonitor:
    """Tracks cooldown state and sends email alerts when free disk space drops below threshold."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._last_alert: float | None = None

    def check_and_notify(
        self,
        config: dict[str, Any],
        *,
        now_monotonic: float | None = None,
    ) -> bool:
        """Check UPLOAD_FOLDER free space and email if below LOW_DISK_THRESHOLD (respecting cooldown)."""
        threshold = config.get("LOW_DISK_THRESHOLD")
        if threshold is None or int(threshold) <= 0 or not is_email_configured(config):
            return False

        upload_folder = config.get("UPLOAD_FOLDER")
        if not upload_folder:
            return False

        disk = shutil.disk_usage(upload_folder)
        if disk.free >= int(threshold):
            return False

        cooldown = int(config.get("LOW_DISK_COOLDOWN") or 21600)
        now = time.monotonic() if now_monotonic is None else float(now_monotonic)

        with self._lock:
            if self._last_alert is not None and (now - self._last_alert) < cooldown:
                return False

            title = config.get("TITLE", "TSUGU")
            domain = config.get("DOMAIN", "localhost")
            subject = f"[{title}] Low disk space warning ({_format_bytes(disk.free)} free)"
            body = (
                f"Tsugu ({domain}) is running low on disk space.\n\n"
                f"Upload folder: {upload_folder}\n"
                f"Free space:    {_format_bytes(disk.free)} ({disk.free} bytes)\n"
                f"Total space:   {_format_bytes(disk.total)} ({disk.total} bytes)\n"
                f"Alert thresh:  {_format_bytes(int(threshold))} ({int(threshold)} bytes)\n"
            )
            try:
                send_email(config, subject, body)
                self._last_alert = now
                logger.warning("Sent low-disk alert email (%s free)", _format_bytes(disk.free))
                return True
            except Exception:
                logger.exception("Failed to send low-disk alert email")
                return False
