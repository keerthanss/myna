"""Acceptance tests: optional Groq overflow, off by default (brief 09).

Everything here is black box over HTTP against the real server in its own data
folder. There is no real Groq key and no network in this run, so these tests
cover what a student and an attacker can observe without one: the default is
off, a key alone does nothing, enabling without a key stays off with one
warning, per-job consent is stored only while overflow is available, a
consenting job is routed only above the wait limit, and the key is never
echoed. A real call to Groq cannot be made here; the server's own offline
tests cover that HTTP layer with a mocked transport.
"""
from __future__ import annotations

import json
import sqlite3
import time

import pytest

from .conftest import (
    Server,
    queued_upload,
    run_worker,
    wav_bytes,
    worker_log_text,
)

FAKE_KEY = "gsk_QA_OFFLINE_SENTINEL_5e1f0a"
CONSENT_LABEL = "If the queue is long"
MISSING_KEY_MARK = "GROQ_API_KEY is missing"
GROQ_FALLBACK = (
    "Groq could not transcribe this audio, so it will run on the GPU."
)


def _rows(server, sql, params=()):
    conn = sqlite3.connect(str(server.data_dir / "myna.db"), timeout=10)
    try:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def _one(server, sql, params=()):
    rows = _rows(server, sql, params)
    assert len(rows) == 1, (sql, rows)
    return rows[0]


def _job(server, job_id):
    return _one(server, "SELECT * FROM jobs WHERE id = ?", (job_id,))


def _upload(server, upload_id):
    return _one(server, "SELECT * FROM uploads WHERE id = ?", (upload_id,))


def _server_file(server, name):
    path = server.data_dir / name
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8", errors="replace")


def _corrupt(server, upload_id):
    path = server.audio_path(upload_id)
    assert path.is_file(), upload_id
    path.write_bytes(b"this is not the audio that was uploaded")


@pytest.fixture(scope="module")
def off_server():
    server = Server("overflow-off")
    server.start()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture(scope="module")
def key_only_server():
    server = Server(
        "overflow-key-only",
        secrets=f"# offline sentinel, never a real key\nGROQ_API_KEY={FAKE_KEY}\n",
    )
    server.start()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture(scope="module")
def nokey_server():
    server = Server(
        "overflow-nokey", config={"overflow": {"enabled": True}}
    )
    server.start()
    try:
        result = run_worker(server, timeout=180)
        yield server, result
    finally:
        server.stop()


@pytest.fixture(scope="module")
def keyed_server():
    server = Server(
        "overflow-keyed",
        config={"overflow": {"enabled": True}},
        secrets=f"GROQ_API_KEY={FAKE_KEY}\n",
    )
    server.start()
    try:
        result = run_worker(server, timeout=180)
        yield server, result
    finally:
        server.stop()


@pytest.fixture(scope="module")
def overflow_ready_server():
    server = Server(
        "overflow-routing",
        config={"overflow": {"enabled": True, "wait_minutes": 0.0001}},
        secrets=f"GROQ_API_KEY={FAKE_KEY}\n",
    )
    server.start()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture(scope="module")
def quiet_overflow_server():
    server = Server(
        "overflow-below",
        config={"overflow": {"enabled": True, "wait_minutes": 100000}},
        secrets=f"GROQ_API_KEY={FAKE_KEY}\n",
    )
    server.start()
    try:
        yield server
    finally:
        server.stop()


def test_overflow_is_off_by_default(off_server):
    anon = off_server.anon_client()
    client = off_server.new_client("offapi")
    try:
        assert anon.get("/api/overflow").status_code == 401
        response = client.get("/api/overflow")
        assert response.status_code == 200, response.text
        assert response.json() == {"available": False}
        assert response.headers["cache-control"] == "no-store"
    finally:
        anon.close()
        client.close()


def test_consent_while_off_is_ignored_and_the_job_is_unchanged(off_server):
    client = off_server.new_client("offconsent")
    try:
        upload_id, job_id = queued_upload(
            client, wav_bytes(0.3), allow_overflow=True, title="off consent"
        )
        assert _upload(off_server, upload_id)["allow_overflow"] == 0
        row = _job(off_server, job_id)
        assert row["allow_overflow"] == 0
        assert row["overflow_attempted"] == 0
        assert row["message"] is None
        view = client.get(f"/api/jobs/{job_id}")
        assert view.status_code == 200, view.text
        assert view.json()["state"] == "queued"
        assert "groq" not in view.text.lower()
        assert "groq" not in client.get("/api/jobs").text.lower()
    finally:
        client.close()


def test_the_served_pages_carry_no_consent_box_when_off(off_server):
    client = off_server.new_client("offpages")
    try:
        for path in ("/", "/record"):
            response = client.get(path)
            assert response.status_code == 200, (path, response.status_code)
            body = response.text.lower()
            assert CONSENT_LABEL.lower() not in body, path
            assert "groq" not in body, path
    finally:
        client.close()


def test_a_key_without_the_enable_flag_does_nothing(key_only_server):
    client = key_only_server.new_client("keyonly")
    try:
        status = client.get("/api/overflow")
        assert status.status_code == 200, status.text
        assert status.json() == {"available": False}
        assert FAKE_KEY not in status.text
        upload_id, job_id = queued_upload(
            client, wav_bytes(0.3), allow_overflow=True
        )
        assert _upload(key_only_server, upload_id)["allow_overflow"] == 0
        assert _job(key_only_server, job_id)["allow_overflow"] == 0
        assert FAKE_KEY not in _server_file(key_only_server, "server.log")
    finally:
        client.close()


def test_enabled_without_a_key_stays_off_with_one_warning(nokey_server):
    server, result = nokey_server
    assert result.returncode == 0, result.stdout + result.stderr
    server_log = _server_file(server, "server.log")
    assert server_log.count(MISSING_KEY_MARK) == 1, server_log[-3000:]
    log = worker_log_text(server)
    assert log.count(MISSING_KEY_MARK) == 1, log[-3000:]
    assert "Sending this audio to Groq" not in log
    client = server.new_client("nokey")
    try:
        status = client.get("/api/overflow")
        assert status.status_code == 200, status.text
        assert status.json() == {"available": False}
        upload_id, job_id = queued_upload(
            client, wav_bytes(0.3), allow_overflow=True
        )
        assert _upload(server, upload_id)["allow_overflow"] == 0
        assert _job(server, job_id)["allow_overflow"] == 0
    finally:
        client.close()


def test_the_key_is_never_echoed_and_consent_is_stored_only_when_available(
    keyed_server,
):
    server, result = keyed_server
    assert result.returncode == 0, result.stdout + result.stderr
    client = server.new_client("keyed")
    try:
        status = client.get("/api/overflow")
        assert status.status_code == 200, status.text
        assert status.json() == {"available": True}

        upload_id, job_id = queued_upload(
            client, wav_bytes(0.3), allow_overflow=True, title="consented"
        )
        assert _upload(server, upload_id)["allow_overflow"] == 1
        assert _job(server, job_id)["allow_overflow"] == 1
        plain_upload, plain_job = queued_upload(
            client, wav_bytes(0.3), title="not consented"
        )
        assert _upload(server, plain_upload)["allow_overflow"] == 0
        assert _job(server, plain_job)["allow_overflow"] == 0

        for path in (
            "/healthz",
            "/api/me",
            "/api/overflow",
            "/api/jobs",
            f"/api/jobs/{job_id}",
            f"/api/jobs/{job_id}/transcript",
            f"/api/uploads/{upload_id}",
            "/api/tokens",
            "/api/jobs/does-not-exist",
            "/",
            "/static/js/overflow-consent.js",
        ):
            response = client.get(path)
            assert FAKE_KEY not in response.text, path
            assert FAKE_KEY not in json.dumps(dict(response.headers)), path
        bad = client.post(
            "/api/uploads",
            json={
                "source": "file",
                "title": "bad",
                "model": "large-v3-turbo",
                "allow_overflow": "maybe",
            },
        )
        assert bad.status_code == 422, bad.text
        assert FAKE_KEY not in bad.text
        login = client.post(
            "/api/login",
            json={"username": "nobody", "password": "wrong-password"},
        )
        assert login.status_code in (401, 429), login.text
        assert FAKE_KEY not in login.text

        link = client.post(
            "/api/links",
            json={
                "url": "http://localhost:9/audio.mp3",
                "title": "consented link",
                "model": "large-v3-turbo",
                "allow_overflow": True,
            },
        )
        assert link.status_code == 201, link.text
        assert FAKE_KEY not in link.text
        link_job = link.json()["job_id"]
        assert _job(server, link_job)["allow_overflow"] == 1
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            state = client.get(f"/api/jobs/{link_job}").json()["state"]
            if state not in ("queued", "fetching"):
                break
            time.sleep(0.2)

        for name in ("server.log", "server.stdout.log", "server.stderr.log"):
            assert FAKE_KEY not in _server_file(server, name), name
        assert FAKE_KEY not in worker_log_text(server)
        assert FAKE_KEY not in result.stdout
        assert FAKE_KEY not in result.stderr
    finally:
        client.close()


def test_a_consenting_job_over_the_limit_reaches_overflow(
    overflow_ready_server,
):
    server = overflow_ready_server
    client = server.new_client("routed")
    try:
        ahead_jobs = []
        for title in ("ahead one", "ahead two"):
            ahead_upload, ahead_job = queued_upload(
                client, wav_bytes(2.0), title=title
            )
            ahead_audio = server.audio_path(ahead_upload)
            assert ahead_audio.is_file()
            ahead_audio.unlink()
            ahead_jobs.append((ahead_upload, ahead_job))

        upload_id, job_id = queued_upload(
            client, wav_bytes(0.2), allow_overflow=True, title="consented"
        )
        _corrupt(server, upload_id)

        result = run_worker(server, timeout=300)
        assert result.returncode == 0, result.stdout + result.stderr

        first = client.get(f"/api/jobs/{ahead_jobs[0][1]}").json()
        second = client.get(f"/api/jobs/{ahead_jobs[1][1]}").json()
        assert first["state"] == "failed", first
        assert "audio file is missing" in (first["message"] or "")
        assert second["state"] == "queued", second

        job = client.get(f"/api/jobs/{job_id}").json()
        assert job["state"] == "queued", job
        assert job["message"] == GROQ_FALLBACK, job
        row = _job(server, job_id)
        assert row["allow_overflow"] == 0
        assert row["overflow_attempted"] == 1
        assert server.audio_path(upload_id).is_file()

        log = worker_log_text(server)
        assert f"Groq overflow failed for job {job_id}" in log, log[-3000:]
        assert "on CUDA" not in log
        assert "Downloading the model" not in log
        assert FAKE_KEY not in log
    finally:
        client.close()


def test_below_the_limit_and_without_consent_nothing_reaches_overflow(
    quiet_overflow_server,
):
    server = quiet_overflow_server
    client = server.new_client("quiet")
    try:
        ahead_upload, ahead_job = queued_upload(
            client, wav_bytes(1.0), title="ahead"
        )
        server.audio_path(ahead_upload).unlink()

        consent_upload, consent_job = queued_upload(
            client, wav_bytes(0.2), allow_overflow=True, title="below limit"
        )
        _corrupt(server, consent_upload)
        refuse_upload, refuse_job = queued_upload(
            client, wav_bytes(0.2), allow_overflow=False, title="no consent"
        )
        _corrupt(server, refuse_upload)

        result = run_worker(server, timeout=300)
        assert result.returncode == 0, result.stdout + result.stderr

        ahead = client.get(f"/api/jobs/{ahead_job}").json()
        assert ahead["state"] == "failed", ahead
        assert "audio file is missing" in (ahead["message"] or "")

        for job_id, upload_id, consent in (
            (consent_job, consent_upload, 1),
            (refuse_job, refuse_upload, 0),
        ):
            job = client.get(f"/api/jobs/{job_id}").json()
            assert job["state"] == "queued", job
            assert job["message"] is None, job
            row = _job(server, job_id)
            assert row["allow_overflow"] == consent
            assert row["overflow_attempted"] == 0
            assert server.audio_path(upload_id).is_file()

        log = worker_log_text(server)
        assert "Groq overflow failed" not in log, log[-3000:]
        assert "Transcribed by Groq" not in log
        assert "Sending this audio to Groq" not in log
        assert FAKE_KEY not in log
    finally:
        client.close()
