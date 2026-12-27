from __future__ import annotations

import smtplib
import time
from types import SimpleNamespace

from werkzeug.security import generate_password_hash

from tests.conftest import get_csrf_token
from tsugu.db import get_db
from tsugu.notifications import LowDiskMonitor, send_email


def test_send_email_starttls_and_ssl(monkeypatch):
    calls: list[tuple[str, object]] = []

    class DummySMTP:
        def __init__(self, host, port, timeout=None, context=None):
            calls.append(("init", (host, port)))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def ehlo(self):
            calls.append(("ehlo", None))

        def starttls(self, context=None):
            calls.append(("starttls", context is not None))

        def login(self, user, pw):
            calls.append(("login", (user, pw)))

        def send_message(self, msg):
            calls.append(("send", (msg["From"], msg["To"], msg["Subject"])))

    monkeypatch.setattr(smtplib, "SMTP", DummySMTP)
    send_email(
        {
            "SMTP_HOST": "smtp.example.test",
            "SMTP_PORT": 587,
            "SMTP_USE_TLS": True,
            "SMTP_USERNAME": "bot@example.test",
            "SMTP_PASSWORD": "secret",
            "EMAIL_TO": "admin@example.test",
        },
        "Hello",
        "Body text",
    )
    assert ("init", ("smtp.example.test", 587)) in calls
    assert ("starttls", True) in calls
    assert ("login", ("bot@example.test", "secret")) in calls
    assert ("send", ("bot@example.test", "admin@example.test", "Hello")) in calls

    calls.clear()
    monkeypatch.setattr(smtplib, "SMTP_SSL", DummySMTP)
    send_email(
        {
            "SMTP_HOST": "smtp.example.test",
            "SMTP_PORT": 465,
            "EMAIL_FROM": "noreply@example.test",
            "EMAIL_TO": "admin@example.test",
        },
        "SSL Test",
        "Body",
    )
    assert ("init", ("smtp.example.test", 465)) in calls
    assert ("send", ("noreply@example.test", "admin@example.test", "SSL Test")) in calls


def test_low_disk_monitor_threshold_and_cooldown(monkeypatch, tmp_path):
    sent: list[str] = []
    monkeypatch.setattr("tsugu.notifications.send_email", lambda cfg, subj, body: sent.append(subj))

    cfg = {
        "TITLE": "TSUGU",
        "DOMAIN": "files.local",
        "UPLOAD_FOLDER": str(tmp_path),
        "LOW_DISK_THRESHOLD": 1000,
        "LOW_DISK_COOLDOWN": 3600,
        "SMTP_HOST": "smtp.example.test",
        "EMAIL_TO": "admin@example.test",
    }
    monitor = LowDiskMonitor()

    # Plenty of free space -> no email
    monkeypatch.setattr("shutil.disk_usage", lambda p: SimpleNamespace(total=5000, used=3000, free=2000))
    assert monitor.check_and_notify(cfg, now_monotonic=100.0) is False
    assert sent == []

    # Below threshold -> sends email
    monkeypatch.setattr("shutil.disk_usage", lambda p: SimpleNamespace(total=5000, used=4500, free=500))
    assert monitor.check_and_notify(cfg, now_monotonic=200.0) is True
    assert len(sent) == 1

    # Within cooldown -> suppressed
    assert monitor.check_and_notify(cfg, now_monotonic=1000.0) is False
    assert len(sent) == 1

    # After cooldown -> sends again
    assert monitor.check_and_notify(cfg, now_monotonic=3801.0) is True
    assert len(sent) == 2


def test_admin_test_email_endpoint(make_app, monkeypatch):
    app = make_app()
    with app.app_context():
        db = get_db()
        db.execute(
            "INSERT INTO users (username, password, created, is_admin) VALUES (?, ?, ?, 1)",
            ("adminuser", generate_password_hash("password123"), int(time.time())),
        )
        db.commit()

    c = app.test_client()
    csrf = get_csrf_token(c)
    c.post(
        "/api/login",
        json={"username": "adminuser", "password": "password123"},
        headers={"X-CSRF-Token": csrf},
    )
    csrf = get_csrf_token(c)

    # Unconfigured -> 400
    r_unconf = c.post("/api/admin/test-email", headers={"X-CSRF-Token": csrf})
    assert r_unconf.status_code == 400

    # Configured -> 200 (with mocked send_email)
    app.config["SMTP_HOST"] = "smtp.example.test"
    app.config["EMAIL_TO"] = "admin@example.test"
    monkeypatch.setattr("tsugu.admin.send_email", lambda cfg, subj, body: None)
    r_ok = c.post("/api/admin/test-email", headers={"X-CSRF-Token": csrf})
    assert r_ok.status_code == 200
    assert "admin@example.test" in r_ok.get_json()["message"]
