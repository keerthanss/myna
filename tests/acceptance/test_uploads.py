"""Acceptance tests: resumable uploads (brief 04, hardened by 04e).

Black box: the real server over HTTP, real files under ``data/tmp/qa``.
"""
import uuid

import httpx
import pytest

from .conftest import (
    CSRF_HEADER,
    complete,
    create_upload,
    put_chunk,
    queued_upload,
    sha,
    split,
    wav_bytes,
)


def test_create_upload_contract(client):
    info = create_upload(client)
    assert set(info) == {"id", "max_chunk_bytes", "max_chunks"}
    assert info["max_chunk_bytes"] == 16 * 1024 * 1024
    assert info["max_chunks"] == 2000
    response = client.get(f"/api/uploads/{info['id']}")
    assert response.status_code == 200
    assert response.json() == {
        "id": info["id"],
        "state": "open",
        "received": [],
        "total_bytes": 0,
    }
def test_resume_after_interrupted_upload(default_server):
    client = default_server.new_client()
    data = wav_bytes(0.2)
    pieces = split(data, 2)
    assert len(pieces) == 2
    upload_id = create_upload(client)["id"]

    response = put_chunk(client, upload_id, 1, pieces[1])
    assert response.status_code == 200, response.text
    info = client.get(f"/api/uploads/{upload_id}").json()
    assert info["state"] == "open"
    assert info["received"] == [1]
    assert info["total_bytes"] == len(pieces[1])

    response = put_chunk(client, upload_id, 0, pieces[0])
    assert response.status_code == 200, response.text
    info = client.get(f"/api/uploads/{upload_id}").json()
    assert info["received"] == [0, 1]
    assert info["total_bytes"] == len(data)

    response = put_chunk(client, upload_id, 1, pieces[1])
    assert response.status_code == 200, response.text

    response = complete(client, upload_id, 2)
    assert response.status_code == 200, response.text
    job_id = response.json()["job_id"]
    assert client.get(f"/api/uploads/{upload_id}").json()["state"] == "complete"

    job = client.get(f"/api/jobs/{job_id}")
    assert job.status_code == 200
    assert job.json()["state"] == "queued"
    assert job.json()["source"] == "file"
    assert default_server.audio_path(upload_id).is_file()
    incoming = default_server.incoming_root()
    assert not (incoming / upload_id).exists()
    assert not list(incoming.glob(f"{upload_id}.tmp-*"))
def test_duplicate_chunk_same_hash_is_a_noop(default_server):
    client = default_server.new_client()
    upload_id = create_upload(client)["id"]
    data = b"duplicate-chunk" * 60
    first = put_chunk(client, upload_id, 0, data)
    second = put_chunk(client, upload_id, 0, data)
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    info = client.get(f"/api/uploads/{upload_id}").json()
    assert info["received"] == [0]
    assert info["total_bytes"] == len(data)


def test_different_hash_at_the_same_index_conflicts(default_server):
    client = default_server.new_client()
    upload_id = create_upload(client)["id"]
    first, second = b"first-body" * 20, b"second-body" * 20
    assert put_chunk(client, upload_id, 0, first).status_code == 200
    response = put_chunk(client, upload_id, 0, second)
    assert response.status_code == 409, response.text
    info = client.get(f"/api/uploads/{upload_id}").json()
    assert info["received"] == [0]
    assert info["total_bytes"] == len(first)


def test_hash_mismatch_is_refused_and_not_recorded(default_server):
    client = default_server.new_client()
    upload_id = create_upload(client)["id"]
    body = b"the real body"
    response = put_chunk(
        client, upload_id, 0, body, header=sha(b"some other body")
    )
    assert response.status_code == 400, response.text
    info = client.get(f"/api/uploads/{upload_id}").json()
    assert info["received"] == []
    assert info["total_bytes"] == 0


def test_malformed_sha_is_refused(default_server):
    client = default_server.new_client()
    upload_id = create_upload(client)["id"]
    body = b"tiny"
    for header in ("", "short", "g" * 64, "0" * 63, "0" * 65):
        response = put_chunk(client, upload_id, 0, body, header=header)
        assert response.status_code == 400, (header, response.status_code)
    response = client.put(
        f"/api/uploads/{upload_id}/chunks/0", content=body
    )
    assert response.status_code == 400, response.text
def test_chunk_size_index_and_count_limits(small_server):
    client = small_server.new_client()
    info = create_upload(client)
    assert info["max_chunk_bytes"] == 2048
    assert info["max_chunks"] == 4
    upload_id = info["id"]

    body = b"x" * 10
    assert put_chunk(client, upload_id, 0, body).status_code == 200
    assert put_chunk(client, upload_id, 4, body).status_code == 400
    assert put_chunk(client, upload_id, -1, body).status_code == 400
    assert complete(client, upload_id, 0).status_code == 400
    assert complete(client, upload_id, 5).status_code == 400


def test_oversize_chunk_is_refused(small_server):
    client = small_server.new_client()
    upload_id = create_upload(client)["id"]
    response = put_chunk(client, upload_id, 0, b"o" * 2049)
    assert response.status_code == 413, response.text
    info = client.get(f"/api/uploads/{upload_id}").json()
    assert info["received"] == []
    assert info["total_bytes"] == 0


def test_total_file_size_limit(small_server):
    client = small_server.new_client()
    upload_id = create_upload(client)["id"]
    first = b"a" * 2000
    second = b"b" * 1500
    assert put_chunk(client, upload_id, 0, first).status_code == 200
    response = put_chunk(client, upload_id, 1, second)
    assert response.status_code == 413, response.text
    info = client.get(f"/api/uploads/{upload_id}").json()
    assert info["received"] == [0]
    assert info["total_bytes"] == len(first)


def test_missing_chunks_are_recoverable(small_server):
    client = small_server.new_client()
    upload_id = create_upload(client)["id"]
    second = b"s" * 10
    assert put_chunk(client, upload_id, 1, second).status_code == 200
    response = complete(client, upload_id, 2)
    assert response.status_code == 400, response.text
    assert "missing" in response.text.lower()
    info = client.get(f"/api/uploads/{upload_id}").json()
    assert info["received"] == [1]
    assert put_chunk(client, upload_id, 0, b"f" * 10).status_code == 200
    assert client.get(f"/api/uploads/{upload_id}").json()["received"] == [0, 1]
def test_non_media_completion_refused_and_files_removed(small_server):
    client = small_server.new_client()
    upload_id = create_upload(client)["id"]
    assert put_chunk(client, upload_id, 0, b"not media" * 20).status_code == 200
    response = complete(client, upload_id, 1)
    assert response.status_code == 422, response.text
    assert response.json()["detail"]
    info = client.get(f"/api/uploads/{upload_id}").json()
    assert info["state"] == "open"
    assert info["received"] == []
    assert small_server.files_for(upload_id) == []


def test_corrupt_chunk_completion_refused_and_files_removed(small_server):
    client = small_server.new_client()
    upload_id = create_upload(client)["id"]
    data = wav_bytes(0.05)
    assert put_chunk(client, upload_id, 0, data).status_code == 200
    chunk = small_server.incoming_root() / upload_id / "0.part"
    assert chunk.is_file()
    chunk.write_bytes(b"\x00" * len(data))
    response = complete(client, upload_id, 1)
    assert response.status_code == 422, response.text
    info = client.get(f"/api/uploads/{upload_id}").json()
    assert info["received"] == []
    assert small_server.files_for(upload_id) == []


def test_duration_over_the_limit_is_refused(duration_server):
    client = duration_server.new_client()
    upload_id = create_upload(client)["id"]
    data = wav_bytes(2.0)
    assert put_chunk(client, upload_id, 0, data).status_code == 200
    response = complete(client, upload_id, 1)
    assert response.status_code == 422, response.text
    assert "limit" in response.json()["detail"].lower()
    info = client.get(f"/api/uploads/{upload_id}").json()
    assert info["state"] == "open"
    assert info["received"] == []
    assert duration_server.files_for(upload_id) == []
def test_cross_user_uploads_and_jobs_are_404(default_server):
    bob = default_server.new_client("bob")
    alice = default_server.new_client("alice")
    upload_id = create_upload(bob)["id"]

    assert alice.get(f"/api/uploads/{upload_id}").status_code == 404
    assert put_chunk(alice, upload_id, 0, b"x").status_code == 404
    assert complete(alice, upload_id, 1).status_code == 404

    assert put_chunk(bob, upload_id, 0, wav_bytes(0.1)).status_code == 200
    response = complete(bob, upload_id, 1)
    assert response.status_code == 200, response.text
    job_id = response.json()["job_id"]
    assert alice.get(f"/api/jobs/{job_id}").status_code == 404
    assert alice.post(f"/api/jobs/{job_id}/cancel").status_code == 404


def test_upload_ids_are_contained(default_server, client):
    before = default_server.incoming_names()
    bad_ids = [
        "..",
        ".",
        "C:",
        "C:\\Windows\\win.ini",
        "%2e%2e",
        "..%5c..%5cwin.ini",
        "a" * 65,
        "does-not-exist",
    ]
    for upload_id in bad_ids:
        response = client.get(f"/api/uploads/{upload_id}")
        assert response.status_code in (404, 405), (upload_id, response.status_code)
        response = client.put(
            f"/api/uploads/{upload_id}/chunks/0",
            content=b"x",
            headers={"X-Chunk-SHA256": sha(b"x")},
        )
        assert response.status_code in (400, 404, 405), (
            upload_id,
            response.status_code,
        )
    assert default_server.incoming_names() == before
def test_upload_validation(default_server):
    client = default_server.new_client()

    def post(**overrides):
        body = {"source": "file", "title": "valid", "model": "large-v3-turbo"}
        body.update(overrides)
        return client.post("/api/uploads", json=body)

    assert post(model="fake-model").status_code == 400
    assert post(model="distil-large-v3", language="auto").status_code == 400
    assert post(language="zz").status_code == 400
    assert post(expected_speakers=21).status_code == 400
    assert post(expected_speakers=-1).status_code == 400
    assert post(source="device").status_code == 422
    assert post(title="t" * 201).status_code == 422
    missing_model = client.post(
        "/api/uploads", json={"source": "file", "title": "no model"}
    )
    assert missing_model.status_code == 422

    assert post(model="distil-large-v3", language="en").status_code == 201
    assert post(expected_speakers=20).status_code == 201
    assert post(source="room").status_code == 201


def test_tab_source_is_accepted(default_server):
    client = default_server.new_client()
    response = client.post(
        "/api/uploads",
        json={"source": "tab", "title": "tab", "model": "large-v3-turbo"},
    )
    assert response.status_code == 201, response.text


def test_json_body_limits(default_server):
    client = default_server.new_client()
    response = client.post(
        "/api/uploads",
        content=b"{not json",
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422, response.text
    response = client.post(
        "/api/uploads",
        json={
            "source": "file",
            "title": "t" * 9001,
            "model": "large-v3-turbo",
        },
    )
    assert response.status_code == 413, response.text
def test_csrf_header_required_for_cookie_sessions(default_server):
    client = default_server.new_client()
    body = {"source": "file", "title": "csrf", "model": "large-v3-turbo"}
    client.headers.pop(CSRF_HEADER, None)
    assert client.post("/api/uploads", json=body).status_code == 403
    assert client.put(
        "/api/uploads/x/chunks/0",
        content=b"x",
        headers={"X-Chunk-SHA256": sha(b"x")},
    ).status_code == 403
    assert client.post(
        "/api/uploads/x/complete", json={"chunks": 1}
    ).status_code == 403
    assert client.post(
        "/api/links",
        json={"url": "https://example.com/a.mp3", "model": "large-v3-turbo"},
    ).status_code == 403
    assert client.post("/api/jobs/x/cancel").status_code == 403
    client.headers[CSRF_HEADER] = "0"
    assert client.post("/api/uploads", json=body).status_code == 403


def test_signed_out_requests_are_401(default_server):
    anon = default_server.anon_client()
    body = {"source": "file", "title": "anon", "model": "large-v3-turbo"}
    assert anon.get("/api/jobs").status_code == 401
    assert anon.post("/api/uploads", json=body).status_code == 401
    assert anon.get("/api/uploads/x").status_code == 401
    assert anon.put(
        "/api/uploads/x/chunks/0",
        content=b"x",
        headers={"X-Chunk-SHA256": sha(b"x")},
    ).status_code == 401
    assert anon.post(
        "/api/uploads/x/complete", json={"chunks": 1}
    ).status_code == 401
    assert anon.get("/api/jobs/x").status_code == 401
    assert anon.post("/api/jobs/x/cancel").status_code == 401
    assert anon.post(
        "/api/links",
        json={"url": "https://example.com/a.mp3", "model": "large-v3-turbo"},
    ).status_code == 401
def test_bearer_token_authenticates_without_csrf(default_server):
    client = default_server.new_client()
    response = client.post("/api/tokens", json={"name": "qa"})
    assert response.status_code == 201, response.text
    token = response.json()["token"]

    def bearer_client(value):
        return httpx.Client(
            base_url=default_server.url,
            headers={"Authorization": value},
            timeout=httpx.Timeout(30),
            trust_env=False,
        )

    bearer = bearer_client(f"Bearer {token}")
    try:
        assert bearer.get("/api/me").status_code == 200
        assert bearer.get("/api/jobs").status_code == 200
        response = bearer.post(
            "/api/uploads",
            json={
                "source": "file",
                "title": "bearer",
                "model": "large-v3-turbo",
            },
        )
        assert response.status_code == 201, response.text
    finally:
        bearer.close()

    for value in ("Bearer nonsense", "Token abc"):
        bad = bearer_client(value)
        try:
            assert bad.get("/api/jobs").status_code == 401, value
        finally:
            bad.close()
def test_resume_from_a_fresh_session(default_server):
    username = "resume_" + uuid.uuid4().hex[:10]
    default_server.create_user(username)
    first = default_server.login(username)
    try:
        data = wav_bytes(0.2)
        pieces = split(data, 3)
        assert len(pieces) == 3
        upload_id = create_upload(first)["id"]
        assert put_chunk(first, upload_id, 0, pieces[0]).status_code == 200
    finally:
        first.close()

    second = default_server.login(username)
    try:
        info = second.get(f"/api/uploads/{upload_id}").json()
        assert info["received"] == [0]
        for index in (2, 1):
            response = put_chunk(second, upload_id, index, pieces[index])
            assert response.status_code == 200, response.text
        response = complete(second, upload_id, 3)
        assert response.status_code == 200, response.text
        assert (
            second.get(f"/api/uploads/{upload_id}").json()["state"]
            == "complete"
        )
    finally:
        second.close()