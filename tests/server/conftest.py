"""Shared fixtures for the hosted server tests. All tests are offline."""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import pytest
from fastapi.testclient import TestClient

from server import auth, db
from server.app import create_app
from server.config import load_config

PASSWORD = "correct-horse-battery"
CSRF_HEADERS = {auth.CSRF_HEADER: "1"}


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("MYNA_HOSTED_DATA", str(tmp_path))
    return load_config()


@pytest.fixture
def app(config):
    return create_app(config)


@pytest.fixture
def client(app):
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def dbconn(config):
    conn = db.connect(config.db_path)
    db.init_db(conn)
    try:
        yield conn
    finally:
        conn.close()


@pytest.fixture
def add_user(dbconn):
    def _add(username: str = "student", password: str = PASSWORD) -> int:
        return db.create_user(dbconn, username, auth.hash_password(password))

    return _add


@pytest.fixture
def login(client):
    def _login(
        username: str = "student", password: str = PASSWORD, **kwargs
    ):
        return client.post(
            "/api/login",
            json={"username": username, "password": password},
            **kwargs,
        )

    return _login
