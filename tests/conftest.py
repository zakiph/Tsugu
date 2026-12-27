from __future__ import annotations

import re
from pathlib import Path

import pytest

from tsugu import create_app
from tsugu.db import init_db


@pytest.fixture
def make_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Factory fixture to build isolated Tsugu apps in temporary directories."""
    monkeypatch.delenv("TSUGU_CONFIG", raising=False)

    def _factory(config_toml: str = "", overrides: dict | None = None):
        data_dir = tmp_path / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        cfg_file = tmp_path / "config.toml"
        if config_toml:
            cfg_file.write_text(config_toml, encoding="utf-8")

        merged_overrides = {
            "TESTING": True,
            "DATA_DIR": str(data_dir),
            "DATABASE": str(data_dir / "tsugu.sqlite"),
            "UPLOAD_FOLDER": str(data_dir / "files"),
            "SESSION_COOKIE_SECURE": False,
        }
        if overrides:
            merged_overrides.update(overrides)

        app = create_app(
            config_path=cfg_file if config_toml else None,
            config_overrides=merged_overrides,
            start_cleanup=False,
        )
        with app.app_context():
            init_db(reset=True)
        return app

    return _factory


@pytest.fixture
def app(make_app):
    return make_app()


@pytest.fixture
def client(app):
    return app.test_client()


def get_csrf_token(client) -> str:
    """Fetch a page to initialize session and extract the CSRF token."""
    resp = client.get("/")
    if resp.status_code == 302:
        resp = client.get("/login")
    match = re.search(rb'<meta name="csrf-token" content="([^"]+)"', resp.data)
    assert match is not None, "CSRF meta tag not found in HTML response"
    return match.group(1).decode("utf-8")
