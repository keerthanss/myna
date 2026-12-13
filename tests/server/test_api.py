from __future__ import annotations

import hashlib

from fastapi.testclient import TestClient

from conftest import CSRF_HEADERS, PASSWORD
from server import auth, db


def _cookie_parts(response):
    header = response.headers["set-cookie"]
    first, *rest = [part.strip() for part in header.split(";")]
    return first, {part.lower() for part in rest}


def test_healthz_needs_no_auth_and_carries_security_headers(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert response.headers["content-security-policy"] == (
        "default-src 'self'; frame-ancestors 'none'; base-uri 'none';"
        " form-action 'self'"
    )
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "access-control-allow-origin" not in response.headers


def test_no_cors_headers_even_with_an_origin(client):
    response = client.get("/healthz", headers={"Origin": "http://evil.example"})
    assert "access-control-allow-origin" not in response.headers
    assert "access-control-allow-credentials" not in response.headers


def test_login_sets_session_cookie(client, add_user):
    add_user("alice")
    response = client.post(
        "/api/login", json={"username": "alice", "password": PASSWORD}
    )
    assert response.status_code == 200
    assert response.json() == {"username": "alice"}
    name_value, attributes = _cookie_parts(response)
    assert name_value.startswith(f"{auth.SESSION_COOKIE}=")
    assert "httponly" in attributes
    assert "samesite=lax" in attributes
    assert "path=/" in attributes
    assert not any(attribute.startswith("secure") for attribute in attributes)
    assert any(attribute.startswith("max-age=1209600") for attribute in attributes)
    assert client.get("/api/me").json() == {"username": "alice"}


def test_login_accepts_username_case_insensitively(client, add_user):
    add_user("Alice")
    response = client.post(
        "/api/login", json={"username": "alice", "password": PASSWORD}
    )
    assert response.status_code == 200
    assert response.json() == {"username": "Alice"}


def test_login_secure_cookie_only_over_https(app, add_user):
    add_user("alice")
    with TestClient(app, base_url="https://testserver") as https_client:
        response = https_client.post(
            "/api/login", json={"username": "alice", "password": PASSWORD}
        )
        assert response.status_code == 200
        _, attributes = _cookie_parts(response)
        assert "secure" in attributes
        assert "httponly" in attributes


def test_unknown_user_and_wrong_password_look_identical(client, add_user):
    add_user("alice")
    unknown = client.post(
        "/api/login", json={"username": "nobody", "password": PASSWORD}
    )
    wrong = client.post(
        "/api/login", json={"username": "alice", "password": "wrong-password"}
    )
    assert unknown.status_code == wrong.status_code == 401
    assert unknown.json() == wrong.json()
    assert "set-cookie" not in unknown.headers


def test_login_rate_limit_returns_429(client, add_user):
    add_user("alice")
    for _ in range(10):
        response = client.post(
            "/api/login", json={"username": "alice", "password": "not-the-password"}
        )
        assert response.status_code == 401
    blocked = client.post(
        "/api/login", json={"username": "alice", "password": PASSWORD}
    )
    assert blocked.status_code == 429
    assert "try again later" in blocked.json()["detail"].lower()
    assert "set-cookie" not in blocked.headers


def test_login_rate_limit_is_also_by_client_ip(client, add_user):
    add_user("alice")
    for index in range(10):
        client.post(
            "/api/login",
            json={"username": f"someone{index}", "password": "not-the-password"},
        )
    response = client.post(
        "/api/login", json={"username": "alice", "password": PASSWORD}
    )
    assert response.status_code == 429


def test_me_requires_authentication(client):
    response = client.get("/api/me")
    assert response.status_code == 401
    assert response.headers["x-content-type-options"] == "nosniff"


def test_logout_invalidates_the_session(client, add_user, dbconn):
    add_user("alice")
    client.post("/api/login", json={"username": "alice", "password": PASSWORD})
    assert client.get("/api/me").status_code == 200
    token = client.cookies.get(auth.SESSION_COOKIE)
    response = client.post("/api/logout", headers=CSRF_HEADERS)
    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert client.get("/api/me").status_code == 401
    stored = dbconn.execute("SELECT count(*) FROM sessions").fetchone()[0]
    assert stored == 0
    assert db.session_user(dbconn, auth.hash_token(token)) is None


def test_expired_session_is_refused(client, add_user, dbconn):
    user_id = add_user("alice")
    token = "stale-session-token"
    db.create_session(
        dbconn, user_id, auth.hash_token(token), "2000-01-01T00:00:00Z"
    )
    response = client.get(
        "/api/me", headers={"Cookie": f"{auth.SESSION_COOKIE}={token}"}
    )
    assert response.status_code == 401


def test_only_the_session_hash_is_stored(client, add_user, dbconn):
    add_user("alice")
    client.post("/api/login", json={"username": "alice", "password": PASSWORD})
    token = client.cookies.get(auth.SESSION_COOKIE)
    rows = dbconn.execute("SELECT token_hash FROM sessions").fetchall()
    assert len(rows) == 1
    assert rows[0]["token_hash"] != token
    assert rows[0]["token_hash"] == hashlib.sha256(token.encode()).hexdigest()


def test_cookie_posts_require_the_csrf_header(client, add_user):
    add_user("alice")
    client.post("/api/login", json={"username": "alice", "password": PASSWORD})
    missing = client.post("/api/tokens", json={"name": "extension"})
    assert missing.status_code == 403
    assert auth.CSRF_HEADER in missing.json()["detail"]
    wrong_value = client.post(
        "/api/tokens", json={"name": "extension"}, headers={auth.CSRF_HEADER: "0"}
    )
    assert wrong_value.status_code == 403
    accepted = client.post(
        "/api/tokens", json={"name": "extension"}, headers=CSRF_HEADERS
    )
    assert accepted.status_code == 201
    delete_missing = client.delete(
        f"/api/tokens/{accepted.json()['id']}"
    )
    assert delete_missing.status_code == 403


def test_bearer_requests_do_not_need_the_csrf_header(app, add_user):
    add_user("alice")
    with TestClient(app) as cookie_client:
        cookie_client.post(
            "/api/login", json={"username": "alice", "password": PASSWORD}
        )
        created = cookie_client.post(
            "/api/tokens", json={"name": "extension"}, headers=CSRF_HEADERS
        )
        token = created.json()["token"]

    with TestClient(app) as bearer_client:
        me = bearer_client.get(
            "/api/me", headers={"Authorization": f"Bearer {token}"}
        )
        assert me.status_code == 200
        assert me.json() == {"username": "alice"}
        second = bearer_client.post(
            "/api/tokens",
            json={"name": "second"},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert second.status_code == 201
        revoked = bearer_client.delete(
            f"/api/tokens/{created.json()['id']}",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert revoked.status_code == 200


def test_token_lifecycle(app, add_user):
    add_user("alice")
    with TestClient(app) as client:
        client.post("/api/login", json={"username": "alice", "password": PASSWORD})
        created = client.post(
            "/api/tokens", json={"name": "Chrome extension"}, headers=CSRF_HEADERS
        )
        assert created.status_code == 201
        body = created.json()
        assert body["token"].startswith("myna_")
        assert body["name"] == "Chrome extension"
        assert set(body) == {"id", "name", "token", "created_at"}

        listed = client.get("/api/tokens").json()["tokens"]
        assert len(listed) == 1
        assert set(listed[0]) == {
            "id",
            "name",
            "created_at",
            "last_used_at",
            "revoked_at",
        }
        assert body["token"] not in str(listed)

        with TestClient(app) as bearer_client:
            me = bearer_client.get(
                "/api/me", headers={"Authorization": f"Bearer {body['token']}"}
            )
            assert me.status_code == 200

        listed = client.get("/api/tokens").json()["tokens"]
        assert listed[0]["last_used_at"] is not None

        revoked = client.delete(f"/api/tokens/{body['id']}", headers=CSRF_HEADERS)
        assert revoked.status_code == 200
        with TestClient(app) as bearer_client:
            me = bearer_client.get(
                "/api/me", headers={"Authorization": f"Bearer {body['token']}"}
            )
            assert me.status_code == 401
        listed = client.get("/api/tokens").json()["tokens"]
        assert listed[0]["revoked_at"] is not None


def test_token_names_are_validated(client, add_user):
    add_user("alice")
    client.post("/api/login", json={"username": "alice", "password": PASSWORD})
    blank = client.post("/api/tokens", json={"name": "   "}, headers=CSRF_HEADERS)
    assert blank.status_code == 400
    too_long = client.post(
        "/api/tokens", json={"name": "x" * 101}, headers=CSRF_HEADERS
    )
    assert too_long.status_code == 400


def test_one_user_cannot_see_or_revoke_another_users_tokens(
    client, add_user, dbconn
):
    add_user("alice")
    add_user("bob")
    client.post("/api/login", json={"username": "alice", "password": PASSWORD})
    alice_token = client.post(
        "/api/tokens", json={"name": "alice-laptop"}, headers=CSRF_HEADERS
    ).json()

    client.post("/api/login", json={"username": "bob", "password": PASSWORD})
    assert client.get("/api/tokens").json()["tokens"] == []
    assert client.delete(
        f"/api/tokens/{alice_token['id']}", headers=CSRF_HEADERS
    ).status_code == 404
    stored = dbconn.execute(
        "SELECT count(*) FROM api_tokens WHERE revoked_at IS NULL"
    ).fetchone()[0]
    assert stored == 1
    assert client.get("/api/tokens").json()["tokens"] == []


def test_revoked_token_fails_even_if_unknown_id_is_404(client, add_user):
    add_user("alice")
    client.post("/api/login", json={"username": "alice", "password": PASSWORD})
    assert client.delete("/api/tokens/9999", headers=CSRF_HEADERS).status_code == 404


def test_bearer_with_a_junk_token_is_401(client):
    response = client.get(
        "/api/me", headers={"Authorization": "Bearer myna_not-a-real-token"}
    )
    assert response.status_code == 401


def test_unknown_route_has_security_headers(client):
    response = client.get("/nope")
    assert response.status_code == 404
    assert response.headers["referrer-policy"] == "no-referrer"


def test_there_is_no_public_sign_up(client):
    assert client.post("/api/signup", json={"username": "x"}).status_code == 404
    assert client.post("/api/users", json={"username": "x"}).status_code == 404
