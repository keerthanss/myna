"""Regression tests for the fixes requested in brief 03b."""

from __future__ import annotations

import asyncio
import base64
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from fastapi.testclient import TestClient

import server.manage as manage
from conftest import CSRF_HEADERS, PASSWORD
from server import auth, db
from server.app import (
    SECURITY_HEADERS,
    ApiBodyLimitMiddleware,
    create_app,
)
from server.config import load_config


def _cookie_attributes(response) -> set[str]:
    header = response.headers["set-cookie"]
    _, *rest = [part.strip() for part in header.split(";")]
    return {part.lower() for part in rest}


def test_create_job_refuses_another_users_upload(dbconn):
    alice = db.create_user(dbconn, "alice", "x" * 20)
    bob = db.create_user(dbconn, "bob", "x" * 20)
    db.create_upload(dbconn, alice, "u1", source="file", model="large-v3-turbo")

    assert (
        db.create_job(dbconn, bob, "job-b", source="file", model="m", upload_id="u1")
        is None
    )
    assert db.get_job(dbconn, bob, "job-b") is None
    assert (
        db.create_job(dbconn, alice, "job-a", source="file", model="m", upload_id="u1")
        == "job-a"
    )

def test_password_change_revokes_sessions_and_tokens(config, dbconn, monkeypatch):
    user_id = db.create_user(dbconn, "alice", auth.hash_password(PASSWORD))
    db.create_session(
        dbconn, user_id, auth.hash_token("old-session"), "2999-01-01T00:00:00Z"
    )
    db.create_api_token(dbconn, user_id, "extension", auth.hash_token("myna_old"))
    answers = iter(["new-operator-password", "new-operator-password"])
    monkeypatch.setattr(
        manage, "_getpass_reader", lambda prompt="": (lambda: next(answers))
    )

    assert manage.main(["passwd", "alice"]) == 0
    assert dbconn.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0
    assert (
        dbconn.execute(
            "SELECT count(*) FROM api_tokens WHERE revoked_at IS NULL"
        ).fetchone()[0]
        == 0
    )
    with TestClient(create_app(config)) as client:
        stale = client.get(
            "/api/me", headers={"Cookie": f"{auth.SESSION_COOKIE}=old-session"}
        )
        assert stale.status_code == 401
        revoked = client.get(
            "/api/me", headers={"Authorization": "Bearer myna_old"}
        )
        assert revoked.status_code == 401
        changed = client.post(
            "/api/login",
            json={"username": "alice", "password": "new-operator-password"},
        )
        assert changed.status_code == 200


def test_concurrent_wrong_logins_cannot_exceed_the_cap(app, add_user):
    add_user("alice")
    with TestClient(app) as warmup:
        warmup.get("/healthz")
    ready = threading.Barrier(40)

    def attempt(_: int) -> int:
        with TestClient(app) as client:
            ready.wait()
            return client.post(
                "/api/login",
                json={"username": "alice", "password": "wrong-password"},
            ).status_code

    with ThreadPoolExecutor(max_workers=40) as pool:
        statuses = list(pool.map(attempt, range(40)))
    accepted = statuses.count(401)
    assert accepted <= 10
    assert accepted + statuses.count(429) == 40

def test_empty_credentials_do_not_feed_the_limiter(client, add_user):
    for _ in range(50):
        response = client.post("/api/login", json={"username": "", "password": ""})
        assert response.status_code == 401
    add_user("alice")
    accepted = client.post(
        "/api/login", json={"username": "alice", "password": PASSWORD}
    )
    assert accepted.status_code == 200


def test_reservation_caps_attempts_before_verification():
    limiter = auth.LoginRateLimiter(max_attempts=3, window_seconds=900)
    reserved = [limiter.reserve("alice", "10.0.0.1", now=0.0) for _ in range(3)]
    assert all(attempt is not None for attempt in reserved)
    assert limiter.reserve("alice", "10.0.0.1", now=0.0) is None
    limiter.release("alice", "10.0.0.1", reserved[0], now=0.0)
    assert limiter.reserve("alice", "10.0.0.1", now=0.0) is not None


def test_limiter_expires_and_caps_its_memory():
    limiter = auth.LoginRateLimiter(max_attempts=10, window_seconds=900, max_keys=5)
    for index in range(50):
        limiter.record_failure(f"user{index}", f"10.0.0.{index}", now=0.0)
    assert len(limiter._failures) <= 5
    limiter.record_failure("fresh", "10.9.9.9", now=901.0)
    assert len(limiter._failures) <= 5
    assert not limiter.blocked("fresh", "10.9.9.9", now=901.0)


def _encoded(n, r, p, salt_len, key_len):
    salt = base64.b64encode(b"s" * salt_len).decode()
    key = base64.b64encode(b"k" * key_len).decode()
    return f"scrypt${n}${r}${p}${salt}${key}"


def test_verify_password_refuses_out_of_policy_parameters():
    for encoded in (
        _encoded(2**70, 8, 1, 16, 64),
        _encoded(2**14 + 1, 8, 1, 16, 64),
        _encoded(2**14, 10**6, 1, 16, 64),
        _encoded(2**14, 8, 10**6, 16, 64),
        _encoded(2**14, 8, 1, 1, 64),
        _encoded(2**14, 8, 1, 16, 8),
        _encoded(2**14, 8, 1, 16, 4096),
    ):
        assert not auth.verify_password("whatever", encoded)

def test_unhandled_exceptions_still_carry_security_headers(app):
    @app.get("/api/explode")
    def explode():
        raise RuntimeError("boom")

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/api/explode")
    assert response.status_code == 500
    for name, value in SECURITY_HEADERS.items():
        assert response.headers[name.lower()] == value
    assert response.headers["cache-control"] == "no-store"


def test_invalid_token_ids_are_4xx_not_500(client, add_user):
    add_user("alice")
    client.post("/api/login", json={"username": "alice", "password": PASSWORD})
    for token_id in ("9" * 40, "not-a-number"):
        response = client.delete(f"/api/tokens/{token_id}", headers=CSRF_HEADERS)
        assert response.status_code in (404, 422)
        assert response.headers["x-content-type-options"] == "nosniff"


def test_oversized_login_and_token_bodies_are_refused(client, add_user):
    huge = b'{"username": "' + b"a" * 9000 + b'", "password": "whatever"}'
    too_big = client.post(
        "/api/login", content=huge, headers={"Content-Type": "application/json"}
    )
    assert too_big.status_code == 413
    assert too_big.headers["x-content-type-options"] == "nosniff"

    long_password = client.post(
        "/api/login", json={"username": "alice", "password": "x" * 1025}
    )
    assert long_password.status_code == 422
    long_username = client.post(
        "/api/login", json={"username": "a" * 65, "password": PASSWORD}
    )
    assert long_username.status_code == 422

    add_user("alice")
    client.post("/api/login", json={"username": "alice", "password": PASSWORD})
    oversized_token = client.post(
        "/api/tokens", json={"name": "x" * 9000}, headers=CSRF_HEADERS
    )
    assert oversized_token.status_code == 413

def test_spoofed_forwarded_proto_does_not_secure_the_cookie(client, add_user):
    add_user("alice")
    response = client.post(
        "/api/login",
        json={"username": "alice", "password": PASSWORD},
        headers={"X-Forwarded-Proto": "https"},
    )
    assert response.status_code == 200
    assert "secure" not in _cookie_attributes(response)


def test_trusted_proxy_headers_may_set_secure(config, add_user):
    add_user("alice")
    trusted = create_app(replace(config, trust_proxy_headers=True))
    with TestClient(trusted) as client:
        response = client.post(
            "/api/login",
            json={"username": "alice", "password": PASSWORD},
            headers={"X-Forwarded-Proto": "https"},
        )
    assert response.status_code == 200
    assert "secure" in _cookie_attributes(response)


def test_trust_proxy_headers_defaults_off(config, tmp_path, monkeypatch):
    assert config.trust_proxy_headers is False
    (tmp_path / "config.json").write_text(
        json.dumps({"trust_proxy_headers": True}), encoding="utf-8"
    )
    monkeypatch.setenv("MYNA_HOSTED_DATA", str(tmp_path))
    assert load_config().trust_proxy_headers is True


def test_csrf_rule_covers_routes_without_their_own_check(client, add_user):
    add_user("alice")
    client.post("/api/login", json={"username": "alice", "password": PASSWORD})

    @client.app.post("/api/experimental-write")
    def experimental_write():
        return {"ok": True}

    assert client.post("/api/experimental-write").status_code == 403
    accepted = client.post("/api/experimental-write", headers=CSRF_HEADERS)
    assert accepted.status_code == 200


def test_logout_without_csrf_header_is_refused(client, add_user):
    add_user("alice")
    client.post("/api/login", json={"username": "alice", "password": PASSWORD})
    assert client.post("/api/logout").status_code == 403
    assert client.get("/api/me").status_code == 200

def test_a_non_ascii_content_length_does_not_crash_the_body_limit():
    calls = []
    sent = []

    async def inner(scope, receive, send):
        calls.append(scope["path"])

    async def receive():
        return {"type": "http.request", "body": b"{}", "more_body": False}

    async def send(message):
        sent.append(message)

    middleware = ApiBodyLimitMiddleware(
        inner, max_bytes=8192, paths=frozenset({"/api/login"})
    )
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/login",
        "headers": [(b"content-length", b"\xb2")],
    }
    asyncio.run(middleware(scope, receive, send))
    assert calls == ["/api/login"]
    assert sent == []
