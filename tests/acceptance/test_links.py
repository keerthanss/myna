"""Acceptance tests: direct-link refusal and fetch-time policy (brief 04/04e).

A positive fetch cannot be tested against 127.0.0.1: the fetcher refuses every
loopback and private target, and there is no test switch in the config. These
tests cover the refusal side and the fetch-time refusal of a hostname.
"""
import time
import uuid

from .conftest import CSRF_HEADER

BLOCKED_LINKS = [
    "http://127.0.0.1:9/a.mp3",
    "https://127.0.0.1/a.mp3",
    "http://127.1/a.mp3",
    "http://2130706433/a.mp3",
    "http://0x7f000001/a.mp3",
    "http://[::1]:9/a.mp3",
    "http://[::ffff:127.0.0.1]/a.mp3",
    "http://10.0.0.1/a.mp3",
    "http://172.16.0.1/a.mp3",
    "http://192.168.1.1/a.mp3",
    "http://169.254.169.254/latest/meta-data/",
    "http://0.0.0.0/a.mp3",
    "http://224.0.0.1/a.mp3",
    "http://[fe80::1]/a.mp3",
    "http://[fc00::1]/a.mp3",
    "http://[fec0::1]/a.mp3",
    "http://[64:ff9b::7f00:1]/a.mp3",
    "ftp://example.com/a.mp3",
    "file:///etc/hosts",
    "http://user:pass@example.com/a.mp3",
    "http://",
    "example.com/a.mp3",
    "http://example.com:99999/a.mp3",
    "http://example.com:abc/a.mp3",
    "   ",
]


def post_link(client, url, **overrides):
    body = {"url": url, "title": "QA link", "model": "large-v3-turbo"}
    body.update(overrides)
    return client.post("/api/links", json=body)
def test_unfetchable_links_refused_without_a_job(default_server):
    client = default_server.new_client()
    before_jobs = client.get("/api/jobs").json()["jobs"]
    before_files = default_server.incoming_names()

    for url in BLOCKED_LINKS:
        response = post_link(client, url)
        assert response.status_code == 400, (url, response.status_code, response.text)
        assert response.json().get("detail"), url

    after_jobs = client.get("/api/jobs").json()["jobs"]
    assert len(after_jobs) == len(before_jobs)
    assert default_server.incoming_names() == before_files


def test_link_validation_happens_before_a_job_exists(default_server):
    client = default_server.new_client()
    url = "https://example.com/a.mp3"
    assert post_link(client, url, model="fake-model").status_code == 400
    assert post_link(
        client, url, model="distil-large-v3", language="auto"
    ).status_code == 400
    assert post_link(client, url, expected_speakers=21).status_code == 400
    assert client.get("/api/jobs").json()["jobs"] == []
def test_hostname_resolving_to_a_private_address_fails_the_job(default_server):
    client = default_server.new_client()
    secret = "qa-" + uuid.uuid4().hex
    before_files = default_server.incoming_names()
    response = post_link(
        client, f"http://localhost:9/a.mp3?token={secret}"
    )
    assert response.status_code == 201, response.text
    job_id = response.json()["job_id"]

    deadline = time.monotonic() + 30
    job = None
    while time.monotonic() < deadline:
        response = client.get(f"/api/jobs/{job_id}")
        assert response.status_code == 200
        job = response.json()
        if job["state"] not in ("queued", "fetching"):
            break
        time.sleep(0.2)

    assert job is not None
    assert job["state"] == "failed", job
    message = (job["message"] or "").lower()
    assert "address" in message or "resolve" in message, job
    assert default_server.incoming_names() == before_files
    log = default_server.log_text()
    assert "Myna server listening" in log
    assert secret not in log
    assert client.post(f"/api/jobs/{job_id}/cancel").status_code == 409


def test_links_require_csrf_for_cookie_sessions(default_server):
    client = default_server.new_client()
    client.headers.pop(CSRF_HEADER, None)
    response = post_link(client, "https://example.com/a.mp3")
    assert response.status_code == 403