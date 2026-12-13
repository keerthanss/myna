from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

import server.manage as manage
from server.app import create_app
from server.config import load_config

REPO_ROOT = Path(__file__).resolve().parents[2]
PASSWORD = "operator-password"
NEW_PASSWORD = "new-operator-password"


def _run(tmp_path, *args, stdin=None):
    env = {**os.environ, "MYNA_HOSTED_DATA": str(tmp_path)}
    return subprocess.run(
        [sys.executable, "-m", "server.manage", *args],
        cwd=REPO_ROOT,
        env=env,
        input=stdin,
        capture_output=True,
        text=True,
    )


def _login(tmp_path, username, password):
    config = load_config()
    assert config.data_dir == tmp_path.resolve()
    with TestClient(create_app(config)) as client:
        return client.post(
            "/api/login", json={"username": username, "password": password}
        )


def test_adduser_password_stdin_creates_a_working_account(
    tmp_path, monkeypatch, config
):
    monkeypatch.setenv("MYNA_HOSTED_DATA", str(tmp_path))
    result = _run(
        tmp_path, "adduser", "alice", "--password-stdin", stdin=PASSWORD + "\n"
    )
    assert result.returncode == 0, result.stderr
    assert "alice" in result.stdout

    response = _login(tmp_path, "alice", PASSWORD)
    assert response.status_code == 200
    assert response.json() == {"username": "alice"}


def test_users_lists_usernames_and_created_dates(tmp_path, config):
    _run(tmp_path, "adduser", "alice", "--password-stdin", stdin=PASSWORD + "\n")
    _run(tmp_path, "adduser", "bob", "--password-stdin", stdin=PASSWORD + "\n")
    result = _run(tmp_path, "users")
    assert result.returncode == 0
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert len(lines) == 2
    assert lines[0].startswith("alice\t")
    assert lines[1].startswith("bob\t")


def test_duplicate_username_is_refused(tmp_path, config):
    first = _run(
        tmp_path, "adduser", "alice", "--password-stdin", stdin=PASSWORD + "\n"
    )
    assert first.returncode == 0
    second = _run(
        tmp_path, "adduser", "ALICE", "--password-stdin", stdin=PASSWORD + "\n"
    )
    assert second.returncode == 1
    assert "already exists" in second.stderr


def test_short_password_is_refused(tmp_path, config):
    result = _run(
        tmp_path, "adduser", "alice", "--password-stdin", stdin="ninechars\n"
    )
    assert result.returncode == 2
    listed = _run(tmp_path, "users")
    assert "alice" not in listed.stdout


def test_passwd_replaces_the_password(tmp_path, config, monkeypatch):
    _run(tmp_path, "adduser", "alice", "--password-stdin", stdin=PASSWORD + "\n")
    answers = iter([NEW_PASSWORD, NEW_PASSWORD])
    monkeypatch.setattr(
        manage, "_getpass_reader", lambda prompt="": (lambda: next(answers))
    )
    assert manage.main(["passwd", "alice"]) == 0
    assert _login(tmp_path, "alice", NEW_PASSWORD).status_code == 200
    assert _login(tmp_path, "alice", PASSWORD).status_code == 401


def test_passwd_for_unknown_user_fails(tmp_path, config, monkeypatch):
    answers = iter([NEW_PASSWORD, NEW_PASSWORD])
    monkeypatch.setattr(
        manage, "_getpass_reader", lambda prompt="": (lambda: next(answers))
    )
    assert manage.main(["passwd", "nobody"]) == 1
