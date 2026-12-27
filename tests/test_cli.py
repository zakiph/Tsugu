from __future__ import annotations

import json
from pathlib import Path

from click.testing import CliRunner

from tsugu.cli import main


def test_cli_full_workflow(tmp_path: Path, monkeypatch):
    data_dir = tmp_path / "data"
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        f"""
[app]
data_dir = "{data_dir}"
domain = "files.example.test"
scheme = "https"

[auth]
default_owner = "alice"
""",
        encoding="utf-8",
    )

    sample_a = tmp_path / "movie.mkv"
    sample_a.write_bytes(b"fake-mkv-data")
    sample_b = tmp_path / "notes.txt"
    sample_b.write_text("hello tsugu", encoding="utf-8")

    runner = CliRunner()

    # init
    res = runner.invoke(main, ["-c", str(cfg_path), "init"])
    assert res.exit_code == 0, res.output

    # user add + ls + passwd
    res = runner.invoke(main, ["-c", str(cfg_path), "user", "add", "alice", "--password", "secretpass123"])
    assert res.exit_code == 0, res.output

    res = runner.invoke(main, ["-c", str(cfg_path), "user", "ls"])
    assert res.exit_code == 0
    assert "alice" in res.output

    res = runner.invoke(main, ["-c", str(cfg_path), "user", "passwd", "alice", "--password", "newsecretpass"])
    assert res.exit_code == 0

    # add multiple files (one symlinked, one copied)
    res = runner.invoke(
        main,
        ["-c", str(cfg_path), "add", str(sample_a), str(sample_b), "--expires", "1d", "-q"],
    )
    assert res.exit_code == 0, res.output
    urls = res.output.strip().splitlines()
    assert len(urls) == 2
    assert all(u.startswith("https://files.example.test/f/") for u in urls)

    # ls --json
    res = runner.invoke(main, ["-c", str(cfg_path), "ls", "--json"])
    assert res.exit_code == 0
    items = json.loads(res.output)
    assert len(items) == 2
    assert all(item["owner"] == "alice" for item in items)
    assert all(item["is_symlink"] is True for item in items)

    # url command by ID and share name
    res = runner.invoke(main, ["-c", str(cfg_path), "url", "1"])
    assert res.exit_code == 0
    assert res.output.strip() == urls[0]

    # stats
    res = runner.invoke(main, ["-c", str(cfg_path), "stats"])
    assert res.exit_code == 0
    assert "Users: 1" in res.output
    assert "Files: 2" in res.output

    # rm by ID and original name
    res = runner.invoke(main, ["-c", str(cfg_path), "rm", "1", "notes.txt", "--yes"])
    assert res.exit_code == 0, res.output

    res = runner.invoke(main, ["-c", str(cfg_path), "ls"])
    assert res.exit_code == 0
    assert "No files found." in res.output

    # token create / ls / revoke
    res = runner.invoke(main, ["-c", str(cfg_path), "token", "create", "alice", "--name", "laptop"])
    assert res.exit_code == 0, res.output
    assert "tsu_" in res.output

    res = runner.invoke(main, ["-c", str(cfg_path), "token", "ls"])
    assert res.exit_code == 0
    assert "laptop" in res.output

    res = runner.invoke(main, ["-c", str(cfg_path), "token", "revoke", "1"])
    assert res.exit_code == 0

    # Directory --zip and --recursive, edit, and doctor
    folder = tmp_path / "bundle"
    folder.mkdir()
    (folder / "one.txt").write_text("1", encoding="utf-8")
    (folder / "two.txt").write_text("2", encoding="utf-8")

    res = runner.invoke(main, ["-c", str(cfg_path), "add", str(folder), "--zip", "--slug", "mybundle", "--burn"])
    assert res.exit_code == 0, res.output
    assert "mybundle.zip" in res.output

    res = runner.invoke(main, ["-c", str(cfg_path), "edit", "mybundle.zip", "--name", "renamed.zip", "--no-burn"])
    assert res.exit_code == 0, res.output
    assert "renamed.zip" in res.output

    res = runner.invoke(main, ["-c", str(cfg_path), "add", str(folder), "--recursive", "-q"])
    assert res.exit_code == 0, res.output
    assert len(res.output.strip().splitlines()) == 2

    # Create an orphaned file on disk and verify doctor --fix removes it
    orphan = data_dir / "files" / "orphan.bin"
    orphan.write_bytes(b"stray")
    res = runner.invoke(main, ["-c", str(cfg_path), "doctor"])
    assert res.exit_code == 0
    assert "Orphaned files:  1" in res.output

    res = runner.invoke(main, ["-c", str(cfg_path), "doctor", "--fix"])
    assert res.exit_code == 0
    assert not orphan.exists()

    # invite create / ls / revoke
    res = runner.invoke(main, ["-c", str(cfg_path), "invite", "create", "--uses", "2", "--expires", "1d"])
    assert res.exit_code == 0, res.output
    assert "Invite code:" in res.output

    res = runner.invoke(main, ["-c", str(cfg_path), "invite", "ls"])
    assert res.exit_code == 0
    assert "0/2" in res.output
    assert "active" in res.output

    res = runner.invoke(main, ["-c", str(cfg_path), "invite", "revoke", "1"])
    assert res.exit_code == 0

    # user --admin / promote / demote
    res = runner.invoke(main, ["-c", str(cfg_path), "user", "add", "bobuser", "--password", "password123", "--admin"])
    assert res.exit_code == 0
    assert "(admin)" in res.output

    res = runner.invoke(main, ["-c", str(cfg_path), "user", "demote", "bobuser"])
    assert res.exit_code == 0

    res = runner.invoke(main, ["-c", str(cfg_path), "user", "promote", "alice"])
    assert res.exit_code == 0

    res = runner.invoke(main, ["-c", str(cfg_path), "user", "ls"])
    assert res.exit_code == 0
    assert "admin" in res.output
