"""Acceptance tests: the web app's pages, assets and small APIs (brief 06).

Black box over HTTP: the real server in a subprocess, a fresh data folder and
accounts made with ``python -m server.manage``. Nothing here imports the
product. The GPU-dependent student flow lives in ``test_web_flow.py``.
"""
from __future__ import annotations

import re
import uuid

import httpx

from .conftest import (
    CSRF_HEADER,
    PASSWORD,
    queued_upload,
    wav_bytes,
)

EXPECTED_CSP = {
    "default-src": "'self'",
    "frame-ancestors": "'none'",
    "base-uri": "'none'",
    "form-action": "'self'",
}
SIGNED_IN_PAGES = ("/", "/search", "/settings")
INLINE_STYLE = re.compile(r"\sstyle\s*=", re.IGNORECASE)
INLINE_HANDLER = re.compile(r"\son[a-z]+\s*=", re.IGNORECASE)
SCRIPT_TAG = re.compile(r"<script\b[^>]*>", re.IGNORECASE)
SCRIPT_SRC = re.compile(
    r"<script\b[^>]*\bsrc\s*=\s*[\"']([^\"']+)", re.IGNORECASE
)
STYLE_TAG = re.compile(r"<style\b", re.IGNORECASE)
EXTERNAL_ASSET = re.compile(
    r"(?:src|href)\s*=\s*[\"'](?:https?:)?//", re.IGNORECASE
)
HOSTILE = '<img src=x onerror=alert(1)>'
FTS_TRAPS = [
    '"', '""', '"""', "(", ")", "*", "NEAR(", "NEAR/2", "AND", "OR", "NOT",
    "foo:bar", "-word", '"unbalanced', 'a"b', "^", "\\", "{", "}", "col:val",
    "term AND term", "term OR", "x NEAR/2 y", "d'oh", "* *", "1 = 1", "a-b",
    "+", "a:", ":", "a ^ b",
]
def csp_directives(response: httpx.Response) -> tuple[dict[str, str], str]:
    header = response.headers.get("content-security-policy", "")
    directives = {}
    for part in header.split(";"):
        piece = part.strip()
        if not piece:
            continue
        name, _, value = piece.partition(" ")
        directives[name] = value.strip()
    return directives, header


def assert_page_security(response: httpx.Response) -> None:
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/html")
    directives, header = csp_directives(response)
    assert directives == EXPECTED_CSP, header
    assert "unsafe-inline" not in header
    assert "unsafe-eval" not in header
    assert response.headers.get("x-content-type-options") == "nosniff"
    assert response.headers.get("referrer-policy") == "no-referrer"
    assert response.headers.get("cache-control") == "no-store"


def fetch_signed_in_pages(client, job_id: str) -> dict[str, str]:
    pages = {}
    for path in SIGNED_IN_PAGES:
        response = client.get(path)
        assert_page_security(response)
        pages[path] = response.text
    response = client.get(f"/jobs/{job_id}")
    assert_page_security(response)
    pages[f"/jobs/{job_id}"] = response.text
    return pages


def test_signed_out_pages_redirect_to_login(default_server):
    anon = default_server.anon_client()
    try:
        for path in ("/", "/search", "/settings", f"/jobs/{uuid.uuid4().hex}"):
            response = anon.get(path)
            assert response.status_code == 302, (path, response.status_code)
            assert response.headers["location"] == "/login", path
        assert_page_security(anon.get("/login"))
        assert "Sign in" in anon.get("/login").text
        assert anon.get("/api/me").status_code == 401
        for asset in ("/static/app.css", "/static/js/login.js", "/sw.js"):
            response = anon.get(asset)
            assert response.status_code == 200, (asset, response.status_code)
            assert not response.headers["content-type"].startswith("text/html")
    finally:
        anon.close()

def test_signed_in_pages_carry_the_strict_csp(default_server):
    client = default_server.new_client()
    try:
        _, job_id = queued_upload(client, wav_bytes(0.1))
        pages = fetch_signed_in_pages(client, job_id)
        for path, body in pages.items():
            assert body.lstrip().lower().startswith("<!doctype html>"), path
        response = client.get("/login")
        assert response.status_code == 302
        assert response.headers["location"] == "/"
    finally:
        client.close()


def test_served_html_has_no_inline_script_style_or_handlers(default_server):
    client = default_server.new_client()
    anon = default_server.anon_client()
    try:
        _, job_id = queued_upload(client, wav_bytes(0.1))
        pages = fetch_signed_in_pages(client, job_id)
        login = anon.get("/login")
        assert_page_security(login)
        pages["/login"] = login.text
        for path, body in pages.items():
            tags = SCRIPT_TAG.findall(body)
            assert tags, path
            for tag in tags:
                assert re.search(r"\bsrc\s*=", tag), (path, tag)
            assert STYLE_TAG.search(body) is None, path
            assert INLINE_STYLE.search(body) is None, path
            assert INLINE_HANDLER.search(body) is None, path
            assert EXTERNAL_ASSET.search(body) is None, path
            assert "javascript:" not in body.lower(), path
            for source in SCRIPT_SRC.findall(body):
                assert source.startswith("/static/"), (path, source)
    finally:
        anon.close()
        client.close()


def test_pages_are_mobile_ready_with_labelled_controls(default_server):
    client = default_server.new_client("mobile")
    try:
        _, job_id = queued_upload(client, wav_bytes(0.1))
        pages = fetch_signed_in_pages(client, job_id)
        anon = default_server.anon_client()
        try:
            login = anon.get("/login")
            assert_page_security(login)
            pages["/login"] = login.text
        finally:
            anon.close()
        for path, body in pages.items():
            assert re.search(r"<html[^>]*\blang=", body), path
            viewport = re.search(
                r"<meta[^>]*name=[\"']viewport[\"'][^>]*>", body
            )
            assert viewport, path
            assert "width=device-width" in viewport.group(0), path
            assert len(re.findall(r"<h1\b", body)) == 1, path
            assert 'class="skip-link"' in body, path
            labelled = set(
                re.findall(r"<label[^>]*\bfor=[\"']([^\"']+)", body)
            )
            for tag in re.findall(
                r"<(?:input|select|textarea)\b[^>]*>", body
            ):
                field = re.search(r"\bid=[\"']([^\"']+)", tag)
                if field:
                    assert field.group(1) in labelled, (path, tag)
    finally:
        client.close()


def test_page_routes_use_the_session_cookie_not_a_bearer_token(default_server):
    owner = default_server.new_client("pageread")
    anon = default_server.anon_client()
    bearer = None
    try:
        _, job_id = queued_upload(owner, wav_bytes(0.1))
        token = owner.post("/api/tokens", json={"name": "page"}).json()["token"]
        bearer = httpx.Client(
            base_url=default_server.url,
            headers={"Authorization": f"Bearer {token}"},
            follow_redirects=False,
            timeout=httpx.Timeout(30),
            trust_env=False,
        )
        assert bearer.get("/api/jobs").status_code == 200
        assert bearer.get("/api/jobs").json()["jobs"]
        pages = SIGNED_IN_PAGES + (f"/jobs/{job_id}",)
        for path in pages:
            response = bearer.get(path)
            assert response.status_code == 302, (path, response.status_code)
            assert response.headers["location"] == "/login", path
        for path in pages:
            assert anon.get(path).status_code == 302, path
    finally:
        if bearer is not None:
            bearer.close()
        anon.close()
        owner.close()


def test_the_transcript_page_is_owner_only(default_server):
    alice = default_server.new_client("alice")
    bob = default_server.new_client("bob")
    try:
        _, job_id = queued_upload(bob, wav_bytes(0.1))
        assert bob.get(f"/jobs/{job_id}").status_code == 200
        response = alice.get(f"/jobs/{job_id}")
        assert response.status_code == 404, response.text
        for bad in (
            "does-not-exist", "a" * 65, "%2e%2e", "x" * 64 + "!",
        ):
            assert bob.get(f"/jobs/{bad}").status_code in (404, 405), bad
    finally:
        alice.close()
        bob.close()

def test_static_assets_have_the_right_types_and_stay_inside_web(default_server):
    client = default_server.new_client()
    try:
        expected = {
            "/static/app.css": "text/css",
            "/static/js/api.js": "text/javascript",
            "/static/js/segments.js": "text/javascript",
            "/static/favicon.svg": "image/svg+xml",
        }
        for path, media in expected.items():
            response = client.get(path)
            assert response.status_code == 200, (path, response.text)
            assert response.headers["content-type"].startswith(media), path
            directives, _ = csp_directives(response)
            assert directives == EXPECTED_CSP, path
        worker = client.get("/sw.js")
        assert worker.status_code == 200
        assert worker.headers["content-type"].startswith("text/javascript")
        assert worker.headers.get("service-worker-allowed") == "/"
        assert worker.headers.get("cache-control") == "no-store"
        assert "myna-local-audio" in worker.text
        for path in (
            "/static/login.html",
            "/static/index.html",
            "/static/%2e%2e/app.py",
            "/static/..%2fapp.py",
            "/static/%2e%2e%2f%2e%2e%2fserver%2fapp.py",
            "/static/C:%5CWindows%5Cwin.ini",
            "/static/",
        ):
            response = client.get(path)
            assert response.status_code in (404, 405), (path, response.status_code)
    finally:
        client.close()

def test_login_cookie_is_httponly_and_logout_ends_the_session(default_server):
    username = "cookie_" + uuid.uuid4().hex[:10]
    default_server.create_user(username)
    anon = default_server.anon_client()
    anon.headers[CSRF_HEADER] = "1"
    try:
        bad = anon.post(
            "/api/login",
            json={"username": username, "password": "wrong-password"},
        )
        assert bad.status_code == 401
        assert "set-cookie" not in bad.headers
        response = anon.post(
            "/api/login",
            json={"username": username, "password": PASSWORD},
        )
        assert response.status_code == 200, response.text
        cookie = response.headers.get("set-cookie", "").lower()
        assert "httponly" in cookie
        assert "samesite=lax" in cookie
        assert "path=/" in cookie
        assert "secure" not in cookie
        assert anon.get("/").status_code == 200
        assert anon.get("/api/me").json() == {"username": username}
        assert anon.post("/api/logout").status_code == 200
        assert anon.get("/").status_code == 302
        assert anon.get("/api/me").status_code == 401
    finally:
        anon.close()

def test_tokens_can_be_created_listed_used_and_revoked(default_server):
    owner = default_server.new_client("token")
    other = default_server.new_client("other")
    try:
        username = owner.get("/api/me").json()["username"]
        assert owner.get("/api/tokens").json() == {"tokens": []}
        for name in ("", "   ", "n" * 101):
            response = owner.post("/api/tokens", json={"name": name})
            assert response.status_code == 400, (name[:10], response.status_code)
        assert owner.post("/api/tokens", json={}).status_code == 422
        huge = owner.post("/api/tokens", json={"name": "n" * 9000})
        assert huge.status_code == 413, huge.text
        created = owner.post("/api/tokens", json={"name": "My laptop"})
        assert created.status_code == 201, created.text
        body = created.json()
        assert set(body) == {"id", "name", "token", "created_at"}
        assert body["name"] == "My laptop"
        assert isinstance(body["id"], int) and body["id"] >= 1
        token = body["token"]
        token_id = body["id"]
        assert isinstance(token, str) and len(token) >= 20

        listed = owner.get("/api/tokens").json()["tokens"]
        assert len(listed) == 1
        entry = listed[0]
        assert set(entry) == {
            "id", "name", "created_at", "last_used_at", "revoked_at",
        }
        assert entry["id"] == token_id
        assert entry["last_used_at"] is None
        assert entry["revoked_at"] is None
        assert token not in owner.get("/api/tokens").text
        bearer = httpx.Client(
            base_url=default_server.url,
            headers={"Authorization": f"Bearer {token}"},
            follow_redirects=False,
            timeout=httpx.Timeout(30),
            trust_env=False,
        )
        try:
            assert bearer.get("/api/me").json() == {"username": username}
            assert bearer.get("/api/jobs").status_code == 200
            assert bearer.get("/api/tokens").status_code == 200
        finally:
            bearer.close()
        used = owner.get("/api/tokens").json()["tokens"][0]
        assert used["last_used_at"] is not None

        assert other.delete(f"/api/tokens/{token_id}").status_code == 404
        for bad in (0, -1, 2**62 + 1, "abc"):
            assert owner.delete(f"/api/tokens/{bad}").status_code == 422, bad
        owner.headers.pop(CSRF_HEADER, None)
        assert owner.post("/api/tokens", json={"name": "csrf"}).status_code == 403
        assert owner.delete(f"/api/tokens/{token_id}").status_code == 403
        owner.headers[CSRF_HEADER] = "1"

        revoked = owner.delete(f"/api/tokens/{token_id}")
        assert revoked.status_code == 200, revoked.text
        assert revoked.json() == {"ok": True}
        after = owner.get("/api/tokens").json()["tokens"][0]
        assert after["revoked_at"] is not None
        dead = httpx.Client(
            base_url=default_server.url,
            headers={"Authorization": f"Bearer {token}"},
            follow_redirects=False,
            timeout=httpx.Timeout(30),
            trust_env=False,
        )
        try:
            assert dead.get("/api/me").status_code == 401
            assert dead.get("/api/jobs").status_code == 401
        finally:
            dead.close()

        anon = default_server.anon_client()
        try:
            assert anon.get("/api/tokens").status_code == 401
            assert anon.post("/api/tokens", json={"name": "x"}).status_code == 401
            assert anon.delete(f"/api/tokens/{token_id}").status_code == 401
        finally:
            anon.close()
    finally:
        owner.close()
        other.close()

def test_deleting_a_queued_job_removes_it_and_its_audio(default_server):
    owner = default_server.new_client("delete")
    other = default_server.new_client("deleteother")
    anon = default_server.anon_client()
    try:
        upload_id, job_id = queued_upload(
            owner, wav_bytes(0.2), title="Delete me"
        )
        audio = default_server.audio_path(upload_id)
        assert audio.is_file()
        assert other.delete(f"/api/jobs/{job_id}").status_code == 404
        assert owner.get(f"/api/jobs/{job_id}").status_code == 200
        assert audio.is_file()
        owner.headers.pop(CSRF_HEADER, None)
        assert owner.delete(f"/api/jobs/{job_id}").status_code == 403
        owner.headers[CSRF_HEADER] = "1"
        assert anon.delete(f"/api/jobs/{job_id}").status_code == 401

        response = owner.delete(f"/api/jobs/{job_id}")
        assert response.status_code == 200, response.text
        assert response.json() == {"ok": True}
        assert not audio.exists()
        assert owner.get(f"/api/jobs/{job_id}").status_code == 404
        assert owner.get(f"/api/jobs/{job_id}/transcript").status_code == 404
        assert owner.get(f"/api/jobs/{job_id}/download.txt").status_code == 404
        assert owner.get(f"/jobs/{job_id}").status_code == 404
        listed = [job["id"] for job in owner.get("/api/jobs").json()["jobs"]]
        assert job_id not in listed
        assert default_server.files_for(upload_id) == []
        assert owner.delete(f"/api/jobs/{job_id}").status_code == 404
    finally:
        anon.close()
        owner.close()
        other.close()

def test_hostile_titles_are_returned_as_plain_data(default_server):
    client = default_server.new_client()
    try:
        _, job_id = queued_upload(client, wav_bytes(0.2), title=HOSTILE)
        listing = client.get("/api/jobs")
        assert listing.status_code == 200
        assert listing.headers["content-type"].startswith("application/json")
        job = next(
            item for item in listing.json()["jobs"] if item["id"] == job_id
        )
        assert job["title"] == HOSTILE
        detail = client.get(f"/api/jobs/{job_id}/transcript")
        assert detail.status_code == 200
        assert detail.headers["content-type"].startswith("application/json")
        assert detail.json()["job"]["title"] == HOSTILE
        page = client.get(f"/jobs/{job_id}")
        assert page.status_code == 200
        assert HOSTILE not in page.text
        assert "<img" not in page.text.lower()
    finally:
        client.close()

def test_search_queries_are_data_and_bad_fts_never_500(default_server):
    client = default_server.new_client()
    anon = default_server.anon_client()
    try:
        assert anon.get("/api/search", params={"q": "x"}).status_code == 401
        empty = client.get("/api/search")
        assert empty.status_code == 200
        assert empty.json() == {"query": "", "results": []}
        hostile = client.get("/api/search", params={"q": HOSTILE})
        assert hostile.status_code == 200, hostile.text
        assert hostile.headers["content-type"].startswith("application/json")
        assert hostile.json()["query"] == HOSTILE
        assert hostile.json()["results"] == []
        for query in FTS_TRAPS + [
            "' OR 1=1 --",
            '"><svg onload=alert(1)>',
            "a" * 201,
            "\x00",
        ]:
            response = client.get("/api/search", params={"q": query})
            assert response.status_code in (200, 400), (
                query, response.status_code, response.text,
            )
            if response.status_code == 200:
                payload = response.json()
                assert isinstance(payload.get("results"), list), query
        for limit in (0, 101, -1, "abc"):
            response = client.get(
                "/api/search", params={"q": "x", "limit": limit}
            )
            assert response.status_code == 422, (limit, response.status_code)
    finally:
        anon.close()
        client.close()


def test_no_audio_or_chunks_are_left_after_a_refused_completion(small_server):
    from .conftest import complete, create_upload, put_chunk

    client = small_server.new_client()
    try:
        upload_id = create_upload(client)["id"]
        piece = b"not media" * 20
        assert put_chunk(client, upload_id, 0, piece).status_code == 200
        assert complete(client, upload_id, 1).status_code == 422
        assert small_server.files_for(upload_id) == []
    finally:
        client.close()