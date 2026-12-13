from __future__ import annotations

import re
from pathlib import Path

from conftest import PASSWORD
from server import db

WEB_DIR = Path(__file__).resolve().parents[2] / "server" / "web"
CSP = (
    "default-src 'self'; frame-ancestors 'none'; base-uri 'none';"
    " form-action 'self'"
)
XSS = '<img src=x onerror="alert(1)">'


def _login(client, username="student"):
    response = client.post(
        "/api/login", json={"username": username, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text


def _job(dbconn, user_id, job_id, **kwargs):
    return db.create_job(
        dbconn,
        user_id,
        job_id,
        source="file",
        model="large-v3-turbo",
        **kwargs,
    )


def _html_files():
    return sorted(WEB_DIR.rglob("*.html"))
def test_signed_out_visitors_are_sent_to_login(client):
    for path in ("/", "/search", "/settings", "/jobs/" + "a" * 32):
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 302, path
        assert response.headers["location"] == "/login", path


def test_the_login_page_is_served_as_html_and_not_cached(client):
    response = client.get("/login")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"
    assert "Sign in to Myna" in response.text
    assert response.headers["content-security-policy"] == CSP
    assert response.headers["x-content-type-options"] == "nosniff"


def test_a_signed_in_visitor_sees_every_page(client, add_user, dbconn):
    user_id = add_user("student")
    _job(dbconn, user_id, "a" * 32, title="Owned")
    _login(client)

    for path in ("/", "/search", "/settings"):
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.headers["content-type"].startswith("text/html"), path
        assert response.headers["cache-control"] == "no-store", path
        assert response.headers["content-security-policy"] == CSP, path

    home = client.get("/login", follow_redirects=False)
    assert home.status_code == 302
    assert home.headers["location"] == "/"
def test_the_transcript_page_requires_ownership(client, add_user, dbconn):
    owner = add_user("owner")
    _job(dbconn, owner, "a" * 32, title="Owned")
    add_user("student")
    _login(client)

    assert client.get("/jobs/" + "a" * 32).status_code == 404
    assert client.get("/jobs/" + "b" * 32).status_code == 404


def test_hostile_job_ids_are_404_on_the_page(client, add_user, dbconn):
    user_id = add_user("student")
    _job(dbconn, user_id, "a" * 32)
    _login(client)

    for path in ("/jobs/C%3A", "/jobs/..%5C..%5Csecret", "/jobs/" + "a" * 33):
        assert client.get(path).status_code == 404, path
    page = client.get("/jobs/" + "a" * 32)
    assert page.status_code == 200
    assert page.headers["content-security-policy"] == CSP


def test_every_static_file_is_served_with_its_content_type(client):
    expected = {
        ".css": "text/css",
        ".js": "text/javascript",
        ".svg": "image/svg+xml",
    }
    files = [
        path
        for path in WEB_DIR.rglob("*")
        if path.is_file() and path.suffix.lower() in expected
    ]
    assert files, "no static assets found"
    for path in files:
        relative = path.relative_to(WEB_DIR).as_posix()
        response = client.get(f"/static/{relative}")
        assert response.status_code == 200, relative
        assert response.headers["content-type"].startswith(
            expected[path.suffix.lower()]
        ), relative


def test_the_service_worker_is_served_as_javascript(client):
    response = client.get("/sw.js")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/javascript")
    assert response.headers["service-worker-allowed"] == "/"


def test_static_paths_cannot_leave_the_web_folder(client):
    for path in (
        "/static/../app.py",
        "/static/%2e%2e/app.py",
        "/static/..%5C..%5Cserver%5Capp.py",
        "/static/nothing-here.js",
        "/static/login.html",
        "/static/C%3A%5CWindows%5Cwin.ini",
        "/static/%5C%5Cserver%5Capp.py",
    ):
        assert client.get(path).status_code == 404, path
def test_every_html_file_has_no_inline_scripts_styles_or_handlers():
    files = _html_files()
    assert files, "no HTML pages found"
    for path in files:
        html = path.read_text(encoding="utf-8")
        assert not re.search(r"<script\b(?![^>]*\bsrc=)", html, re.I), path
        assert "<style" not in html.lower(), path
        assert not re.search(r"\sstyle\s*=", html, re.I), path
        assert not re.search(r"\son[a-z]+\s*=", html, re.I), path
        assert "javascript:" not in html.lower(), path


def test_every_page_loads_only_local_assets_that_exist():
    for path in _html_files():
        html = path.read_text(encoding="utf-8")
        for match in re.finditer(r'(?:src|href)="([^"]+)"', html, re.I):
            value = match.group(1)
            if value.startswith("#"):
                continue
            assert value.startswith("/"), (path, value)
            assert not value.startswith("//"), (path, value)
            if value.startswith("/static/"):
                target = WEB_DIR / value[len("/static/"):]
                assert target.is_file(), (path, value)


def test_web_scripts_never_write_html_strings():
    scripts = sorted(WEB_DIR.rglob("*.js"))
    assert scripts, "no scripts found"
    for path in scripts:
        source = path.read_text(encoding="utf-8")
        for forbidden in (
            "innerHTML",
            "outerHTML",
            "insertAdjacentHTML",
            "document.write",
        ):
            assert forbidden not in source, (path, forbidden)
def test_transcript_text_is_data_not_markup(client, add_user, dbconn):
    user_id = add_user("student")
    _job(dbconn, user_id, "a" * 32, title="<b>Weird title</b>")
    db.add_segments(
        dbconn,
        user_id,
        "a" * 32,
        [
            {
                "idx": 0,
                "start": 0.0,
                "end": 1.0,
                "text": XSS,
                "speaker": "Speaker 1",
            }
        ],
    )
    _login(client)

    body = client.get("/api/jobs/" + "a" * 32 + "/transcript").json()
    assert body["segments"][0]["text"] == XSS
    assert body["job"]["title"] == "<b>Weird title</b>"

    page = client.get("/jobs/" + "a" * 32)
    assert XSS not in page.text
    assert "<b>Weird title</b>" not in page.text


def test_search_returns_hostile_text_as_data(client, add_user, dbconn):
    user_id = add_user("student")
    _job(dbconn, user_id, "a" * 32, title=XSS)
    db.add_segments(
        dbconn,
        user_id,
        "a" * 32,
        [{"idx": 0, "start": 0.0, "end": 1.0, "text": XSS, "speaker": None}],
    )
    _login(client)

    response = client.get("/api/search", params={"q": "img"})
    assert response.status_code == 200
    results = response.json()["results"]
    assert results[0]["text"] == XSS
    assert results[0]["title"] == XSS