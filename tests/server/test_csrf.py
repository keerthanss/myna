"""Regression tests for the CSRF and response fixes in brief 03c."""

from __future__ import annotations

from fastapi.testclient import TestClient

from conftest import CSRF_HEADERS, PASSWORD
from server import auth, db


def _session_token(add_user, dbconn, username: str = "alice") -> str:
    user_id = add_user(username)
    token = auth.new_session_token()
    db.create_session(
        dbconn, user_id, auth.hash_token(token), "2999-01-01T00:00:00Z"
    )
    return token


def _session_headers(token: str, **extra: str) -> dict[str, str]:
    return {"Cookie": f"{auth.SESSION_COOKIE}={token}", **extra}


def test_malformed_sibling_cookie_cannot_bypass_csrf(app, add_user, dbconn):
    token = _session_token(add_user, dbconn)
    with TestClient(app) as client:
        headers = {"Cookie": f'a=b"c; {auth.SESSION_COOKIE}={token}'}
        bypass = client.post(
            "/api/tokens", json={"name": "extension"}, headers=headers
        )
        assert bypass.status_code == 403
        assert auth.CSRF_HEADER in bypass.json()["detail"]
        accepted = client.post(
            "/api/tokens",
            json={"name": "extension"},
            headers={**headers, **CSRF_HEADERS},
        )
        assert accepted.status_code == 201


def test_malformed_cookie_variants_cannot_bypass_csrf(app, add_user, dbconn):
    token = _session_token(add_user, dbconn)
    variants = [
        f"x y=1; {auth.SESSION_COOKIE}={token}",
        f";;; a=b;; {auth.SESSION_COOKIE}={token};;;",
        f'{auth.SESSION_COOKIE}="{token}"',
        f"{auth.SESSION_COOKIE}=junk; {auth.SESSION_COOKIE}={token}",
        f"{auth.SESSION_COOKIE}={token}; {auth.SESSION_COOKIE}=junk",
        f"{auth.SESSION_COOKIE}=; a=b",
        f'a=b"c; {auth.SESSION_COOKIE}="{token}',
    ]
    with TestClient(app) as client:
        for cookie in variants:
            response = client.post(
                "/api/tokens",
                json={"name": "extension"},
                headers={"Cookie": cookie},
            )
            assert response.status_code == 403, cookie


def test_empty_or_malformed_authorization_does_not_exempt_csrf(
    app, add_user, dbconn
):
    token = _session_token(add_user, dbconn)
    with TestClient(app) as client:
        for value in ("", "Bearer", "Basic dXNlcjpwdw==", "Bearer   "):
            response = client.post(
                "/api/tokens",
                json={"name": "extension"},
                headers=_session_headers(token, Authorization=value),
            )
            assert response.status_code == 403, value


def test_only_a_valid_unrevoked_bearer_token_exempts_csrf(
    app, add_user, dbconn
):
    user_id = add_user("alice")
    session = auth.new_session_token()
    db.create_session(
        dbconn, user_id, auth.hash_token(session), "2999-01-01T00:00:00Z"
    )
    valid = auth.new_api_token()
    db.create_api_token(dbconn, user_id, "extension", auth.hash_token(valid))
    revoked = auth.new_api_token()
    revoked_id = db.create_api_token(
        dbconn, user_id, "old", auth.hash_token(revoked)
    )
    db.revoke_api_token(dbconn, user_id, revoked_id)

    with TestClient(app) as client:
        accepted = client.post(
            "/api/tokens",
            json={"name": "second"},
            headers=_session_headers(session, Authorization=f"Bearer {valid}"),
        )
        assert accepted.status_code == 201
        for value in (f"Bearer {revoked}", "Bearer myna_not-a-real-token"):
            refused = client.post(
                "/api/tokens",
                json={"name": "second"},
                headers=_session_headers(session, Authorization=value),
            )
            assert refused.status_code == 403, value


def test_api_responses_carry_no_store(app, add_user):
    add_user("alice")
    with TestClient(app) as client:
        login = client.post(
            "/api/login", json={"username": "alice", "password": PASSWORD}
        )
        assert login.status_code == 200
        assert login.headers["cache-control"] == "no-store"
        assert client.get("/api/me").headers["cache-control"] == "no-store"

    with TestClient(app) as anonymous:
        denied = anonymous.get("/api/me")
        assert denied.status_code == 401
        assert denied.headers["cache-control"] == "no-store"
        refused = anonymous.post("/api/tokens", json={"name": "extension"})
        assert refused.status_code == 401
        assert refused.headers["cache-control"] == "no-store"


def test_a_1024_character_four_byte_password_is_accepted(app, add_user):
    password = "\U0001F600" * 1024
    add_user("alice", password=password)
    with TestClient(app) as client:
        accepted = client.post(
            "/api/login", json={"username": "alice", "password": password}
        )
        assert accepted.status_code == 200
        too_long = client.post(
            "/api/login",
            json={"username": "alice", "password": password + "\U0001F600"},
        )
        assert too_long.status_code == 422


def test_multiple_cookie_headers_cannot_bypass_csrf(app, add_user, dbconn):
    token = _session_token(add_user, dbconn)
    session = f"{auth.SESSION_COOKIE}={token}"
    cases = [
        [("Cookie", session), ("Cookie", "a=1")],
        [("Cookie", "a=1"), ("Cookie", session)],
        [("Cookie", "a=1"), ("Cookie", "b=2"), ("Cookie", session)],
        [("Cookie", f"{auth.SESSION_COOKIE}="), ("Cookie", session)],
    ]
    with TestClient(app) as client:
        for headers in cases:
            refused = client.post(
                "/api/tokens", json={"name": "extension"}, headers=headers
            )
            assert refused.status_code == 403, headers
            accepted = client.post(
                "/api/tokens",
                json={"name": "extension"},
                headers=[*headers, (auth.CSRF_HEADER, "1")],
            )
            assert accepted.status_code == 201, headers
