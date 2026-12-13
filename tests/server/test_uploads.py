from __future__ import annotations

import hashlib
import io
import os
import struct
import subprocess
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import av
import pytest
from fastapi.testclient import TestClient

from conftest import CSRF_HEADERS, PASSWORD
from server import db, links, uploads
from server.app import create_app


def _login(client, username="student", password=PASSWORD):
    response = client.post(
        "/api/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200, response.text


def _wav(seconds=2, rate=8000):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(struct.pack("<h", 0) * int(rate * seconds))
    return buffer.getvalue()


def _split(data, count):
    step = len(data) // count
    pieces = [data[index * step:(index + 1) * step] for index in range(count - 1)]
    pieces.append(data[(count - 1) * step:])
    return pieces


def _start(client, **overrides):
    body = {
        "source": "file",
        "title": "Lecture",
        "model": "large-v3-turbo",
        "language": "en",
    }
    body.update(overrides)
    return client.post("/api/uploads", json=body, headers=CSRF_HEADERS)


def _put(client, upload_id, index, data, digest=None):
    headers = dict(CSRF_HEADERS)
    headers["X-Chunk-SHA256"] = (
        digest if digest is not None else hashlib.sha256(data).hexdigest()
    )
    return client.put(
        f"/api/uploads/{upload_id}/chunks/{index}", content=data, headers=headers
    )


def _complete(client, upload_id, chunks):
    return client.post(
        f"/api/uploads/{upload_id}/complete",
        json={"chunks": chunks},
        headers=CSRF_HEADERS,
    )


def test_chunk_round_trip_and_resume(client, add_user, config):
    add_user("student")
    _login(client)
    recording = _wav(2)
    pieces = _split(recording, 3)

    started = _start(client)
    assert started.status_code == 201, started.text
    body = started.json()
    upload_id = body["id"]
    assert body["max_chunks"] == 2000
    assert body["max_chunk_bytes"] == 16 * 1024**2

    assert _put(client, upload_id, 0, pieces[0]).status_code == 200
    assert _put(client, upload_id, 2, pieces[2]).status_code == 200
    info = client.get(f"/api/uploads/{upload_id}").json()
    assert info["received"] == [0, 2]
    assert info["total_bytes"] == len(pieces[0]) + len(pieces[2])

    assert _put(client, upload_id, 1, pieces[1]).status_code == 200
    completed = _complete(client, upload_id, 3)
    assert completed.status_code == 200, completed.text
    job_id = completed.json()["job_id"]

    job = client.get(f"/api/jobs/{job_id}").json()
    assert job["state"] == "queued"
    assert job["source"] == "file"
    assert job["title"] == "Lecture"
    audio = config.incoming_dir / f"{upload_id}.audio"
    assert audio.read_bytes() == recording
    assert not (config.incoming_dir / upload_id).exists()
    assert client.get(f"/api/uploads/{upload_id}").json()["state"] == "complete"


def test_duplicate_chunk_is_a_noop_and_conflict_is_409(client, add_user, dbconn):
    add_user("student")
    _login(client)
    upload_id = _start(client).json()["id"]
    first = b"a" * 100
    other = b"b" * 100

    assert _put(client, upload_id, 0, first).status_code == 200
    assert _put(client, upload_id, 0, first).status_code == 200
    info = client.get(f"/api/uploads/{upload_id}").json()
    assert info["received"] == [0]
    assert info["total_bytes"] == 100

    conflict = _put(client, upload_id, 0, other)
    assert conflict.status_code == 409
    stored = dbconn.execute(
        "SELECT sha256 FROM upload_chunks WHERE idx = 0"
    ).fetchone()["sha256"]
    assert stored == hashlib.sha256(first).hexdigest()
    assert client.get(f"/api/uploads/{upload_id}").json()["total_bytes"] == 100


def test_chunk_hash_must_match_the_body(client, add_user):
    add_user("student")
    _login(client)
    upload_id = _start(client).json()["id"]
    data = b"payload"

    assert _put(client, upload_id, 0, data, digest="not-a-digest").status_code == 400
    wrong = hashlib.sha256(b"different").hexdigest()
    assert _put(client, upload_id, 0, data, digest=wrong).status_code == 400
    assert client.get(f"/api/uploads/{upload_id}").json()["received"] == []


def test_oversize_chunk_is_413(config, add_user):
    add_user("student")
    with TestClient(create_app(replace(config, max_chunk_bytes=64))) as client:
        _login(client)
        upload_id = _start(client).json()["id"]
        assert _put(client, upload_id, 0, b"x" * 65).status_code == 413
        assert client.get(f"/api/uploads/{upload_id}").json()["received"] == []


def test_total_over_max_file_is_413(config, add_user):
    add_user("student")
    tuned = replace(config, max_chunk_bytes=600, max_file_bytes=1000)
    with TestClient(create_app(tuned)) as client:
        _login(client)
        upload_id = _start(client).json()["id"]
        assert _put(client, upload_id, 0, b"a" * 600).status_code == 200
        assert _put(client, upload_id, 1, b"b" * 600).status_code == 413
        info = client.get(f"/api/uploads/{upload_id}").json()
        assert info["received"] == [0]
        assert info["total_bytes"] == 600


def test_chunk_index_is_bounded_behind_max_chunks(config, add_user):
    add_user("student")
    with TestClient(create_app(replace(config, max_chunks=2))) as client:
        _login(client)
        upload_id = _start(client).json()["id"]
        assert _put(client, upload_id, 2, b"x").status_code == 400
        negative = _put(client, upload_id, -1, b"x")
        assert negative.status_code == 400


def test_complete_requires_every_chunk(client, add_user):
    add_user("student")
    _login(client)
    pieces = _split(_wav(1), 3)
    upload_id = _start(client).json()["id"]
    assert _put(client, upload_id, 0, pieces[0]).status_code == 200
    assert _put(client, upload_id, 2, pieces[2]).status_code == 200

    missing = _complete(client, upload_id, 3)
    assert missing.status_code == 400
    assert "1" in missing.json()["detail"]
    assert client.get(f"/api/uploads/{upload_id}").json()["received"] == [0, 2]


def test_assembled_file_must_be_media(client, add_user, config):
    add_user("student")
    _login(client)
    upload_id = _start(client).json()["id"]
    assert _put(client, upload_id, 0, b"this is not media" * 50).status_code == 200

    response = _complete(client, upload_id, 1)
    assert response.status_code == 422
    assert "audio or video" in response.json()["detail"]
    assert not (config.incoming_dir / f"{upload_id}.audio").exists()
    info = client.get(f"/api/uploads/{upload_id}").json()
    assert info == {
        "id": upload_id,
        "state": "open",
        "received": [],
        "total_bytes": 0,
    }
    assert list(config.incoming_dir.iterdir()) == []


def test_duration_over_limit_is_422(config, add_user):
    add_user("student")
    with TestClient(create_app(replace(config, max_duration_seconds=1))) as client:
        _login(client)
        upload_id = _start(client).json()["id"]
        assert _put(client, upload_id, 0, _wav(2)).status_code == 200
        response = _complete(client, upload_id, 1)
        assert response.status_code == 422
        assert "limit" in response.json()["detail"]
        assert not (config.incoming_dir / f"{upload_id}.audio").exists()


def test_a_refused_completion_leaves_no_files_behind(config, add_user):
    add_user("student")
    with TestClient(create_app(replace(config, max_duration_seconds=1))) as client:
        _login(client)
        upload_id = _start(client).json()["id"]
        assert _put(client, upload_id, 0, _wav(2)).status_code == 200
        response = _complete(client, upload_id, 1)
        assert response.status_code == 422
        assert "limit" in response.json()["detail"]
        assert list(config.incoming_dir.iterdir()) == []
        info = client.get(f"/api/uploads/{upload_id}").json()
        assert info["state"] == "open"
        assert info["received"] == []


def test_one_user_cannot_touch_another_users_upload_or_job(client, add_user):
    add_user("student")
    add_user("other")
    _login(client, "student")
    recording = _wav(1)
    upload_id = _start(client).json()["id"]
    assert _put(client, upload_id, 0, recording).status_code == 200
    job_id = _complete(client, upload_id, 1).json()["job_id"]

    _login(client, "other")
    assert client.get(f"/api/uploads/{upload_id}").status_code == 404
    assert _put(client, upload_id, 1, b"x").status_code == 404
    assert _complete(client, upload_id, 1).status_code == 404
    assert client.get(f"/api/jobs/{job_id}").status_code == 404
    cancel = client.post(f"/api/jobs/{job_id}/cancel", headers=CSRF_HEADERS)
    assert cancel.status_code == 404
    assert client.get("/api/jobs").json() == {"jobs": []}
    unknown = "0" * 32
    assert client.get(f"/api/uploads/{unknown}").status_code == 404
    assert client.get(f"/api/jobs/{unknown}").status_code == 404


def test_open_upload_limit_is_429(client, add_user):
    add_user("student")
    _login(client)
    for _ in range(3):
        assert _start(client).status_code == 201
    assert _start(client).status_code == 429


def test_queued_job_limit_is_429(config, add_user):
    add_user("student")
    with TestClient(create_app(replace(config, max_queued_jobs=1))) as client:
        _login(client)
        recording = _wav(1)
        first = _start(client).json()["id"]
        assert _put(client, first, 0, recording).status_code == 200
        assert _complete(client, first, 1).status_code == 200

        second = _start(client).json()["id"]
        assert _put(client, second, 0, recording).status_code == 200
        assert _complete(client, second, 1).status_code == 429


def _queued_job(client):
    recording = _wav(1)
    upload_id = _start(client).json()["id"]
    assert _put(client, upload_id, 0, recording).status_code == 200
    completed = _complete(client, upload_id, 1)
    assert completed.status_code == 200, completed.text
    return upload_id, completed.json()["job_id"]


def test_cancel_queued_job_removes_audio(client, add_user, config, dbconn):
    add_user("student")
    _login(client)
    upload_id, job_id = _queued_job(client)
    audio = config.incoming_dir / f"{upload_id}.audio"
    assert audio.exists()

    response = client.post(f"/api/jobs/{job_id}/cancel", headers=CSRF_HEADERS)
    assert response.status_code == 200
    assert response.json()["state"] == "cancelled"
    assert not audio.exists()
    assert client.get(f"/api/jobs/{job_id}").json()["state"] == "cancelled"
    row = dbconn.execute(
        "SELECT audio_deleted_at FROM jobs WHERE id = ?", (job_id,)
    ).fetchone()
    assert row["audio_deleted_at"] is not None


def test_cancelling_a_running_job_sets_the_flag(client, add_user, dbconn):
    add_user("student")
    _login(client)
    _, job_id = _queued_job(client)
    row = dbconn.execute(
        "SELECT user_id FROM jobs WHERE id = ?", (job_id,)
    ).fetchone()
    db.update_job(dbconn, int(row["user_id"]), job_id, state="running")

    response = client.post(f"/api/jobs/{job_id}/cancel", headers=CSRF_HEADERS)
    assert response.status_code == 200
    assert response.json()["state"] == "cancel_requested"
    flag = dbconn.execute(
        "SELECT cancel_requested FROM jobs WHERE id = ?", (job_id,)
    ).fetchone()[0]
    assert flag == 1


def test_cancelling_a_finished_job_is_409(client, add_user, dbconn):
    add_user("student")
    _login(client)
    _, job_id = _queued_job(client)
    row = dbconn.execute(
        "SELECT user_id FROM jobs WHERE id = ?", (job_id,)
    ).fetchone()
    db.update_job(dbconn, int(row["user_id"]), job_id, state="done")

    response = client.post(f"/api/jobs/{job_id}/cancel", headers=CSRF_HEADERS)
    assert response.status_code == 409


def test_complete_twice_and_chunks_after_complete_are_409(client, add_user):
    add_user("student")
    _login(client)
    upload_id, _ = _queued_job(client)
    assert _complete(client, upload_id, 1).status_code == 409
    assert _put(client, upload_id, 0, b"x").status_code == 409


def test_abandoned_upload_cleanup(config, dbconn, add_user):
    user_id = add_user("student")
    stale = uploads.new_id()
    fresh = uploads.new_id()
    long_ago = db.to_iso(datetime.now(timezone.utc) - timedelta(hours=25))
    db.create_upload(dbconn, user_id, stale, source="file", model="m", now=long_ago)
    db.create_upload(dbconn, user_id, fresh, source="file", model="m")

    part = uploads.chunk_file(config.incoming_dir, stale, 0)
    part.parent.mkdir(parents=True, exist_ok=True)
    part.write_bytes(b"half a lecture")
    db.add_upload_chunk(dbconn, user_id, stale, 0, 14, "abc")
    db.update_upload(dbconn, user_id, stale, now=long_ago, title="Lecture")

    abandoned = uploads.cleanup_abandoned(dbconn, config.incoming_dir)
    assert abandoned == [stale]
    assert not (config.incoming_dir / stale).exists()
    states = {
        row["id"]: row["state"]
        for row in dbconn.execute("SELECT id, state FROM uploads")
    }
    assert states[stale] == "abandoned"
    assert states[fresh] == "open"


def test_client_ids_cannot_escape_the_incoming_folder(config, client, add_user):
    for bad in (
        "",
        ".",
        "..",
        "../escape",
        "..\\escape",
        "a/b",
        "a\\b",
        "C:",
        "C:\\Windows\\win.ini",
        "/etc/passwd",
        "a" * 65,
    ):
        assert not uploads.is_valid_id(bad)
        with pytest.raises(uploads.UploadPathError):
            uploads.upload_dir(config.incoming_dir, bad)
        with pytest.raises(uploads.UploadPathError):
            uploads.audio_file(config.incoming_dir, bad)
        with pytest.raises(uploads.UploadPathError):
            uploads.chunk_file(config.incoming_dir, bad, 0)

    add_user("student")
    _login(client)
    assert client.get("/api/uploads/..%5C..%5Csecret").status_code == 404
    drive = client.put(
        "/api/uploads/C%3A/chunks/0",
        content=b"x",
        headers={
            **CSRF_HEADERS,
            "X-Chunk-SHA256": hashlib.sha256(b"x").hexdigest(),
        },
    )
    assert drive.status_code == 404
    assert not (config.incoming_dir.parent / "secret").exists()


def test_upload_metadata_is_validated(client, add_user):
    add_user("student")
    _login(client)
    assert _start(client, model="tiny").status_code == 400
    assert _start(client, language="klingon").status_code == 400
    assert _start(client, model="distil-large-v3", language="de").status_code == 400
    assert (
        _start(client, model="distil-large-v3", language="auto").status_code == 400
    )
    assert _start(client, expected_speakers=21).status_code == 400
    assert _start(client, expected_speakers=-1).status_code == 400
    assert _start(client, source="webcam").status_code == 422
    accepted = _start(
        client, model="distil-large-v3", language="en", expected_speakers=4
    )
    assert accepted.status_code == 201


def test_a_bearer_token_can_start_an_upload_without_csrf(app, add_user):
    add_user("student")
    with TestClient(app) as cookie_client:
        _login(cookie_client)
        token = cookie_client.post(
            "/api/tokens", json={"name": "extension"}, headers=CSRF_HEADERS
        ).json()["token"]

    with TestClient(app) as bearer_client:
        response = bearer_client.post(
            "/api/uploads",
            json={
                "source": "tab",
                "title": "Recorded tab",
                "model": "large-v3-turbo",
                "language": "auto",
            },
            headers={"Authorization": f"Bearer {token}"},
        )
    assert response.status_code == 201


def test_startup_sweeps_abandoned_uploads(config, dbconn, add_user):
    user_id = add_user("student")
    stale = uploads.new_id()
    long_ago = db.to_iso(datetime.now(timezone.utc) - timedelta(hours=25))
    db.create_upload(dbconn, user_id, stale, source="file", model="m", now=long_ago)
    part = uploads.chunk_file(config.incoming_dir, stale, 0)
    part.parent.mkdir(parents=True, exist_ok=True)
    part.write_bytes(b"half a lecture")

    with TestClient(create_app(config)):
        pass

    state = dbconn.execute(
        "SELECT state FROM uploads WHERE id = ?", (stale,)
    ).fetchone()[0]
    assert state == "abandoned"
    assert not (config.incoming_dir / stale).exists()
def _adts(seconds=1, rate=8000):
    buffer = io.BytesIO()
    with av.open(buffer, "w", format="adts") as container:
        stream = container.add_stream("aac", rate=rate)
        stream.bit_rate = 32000
        total = 0
        while total < rate * seconds:
            frame = av.AudioFrame(format="s16", layout="mono", samples=1024)
            frame.sample_rate = rate
            frame.pts = total
            frame.planes[0].update(b"\x00" * frame.planes[0].buffer_size)
            for packet in stream.encode(frame):
                container.mux(packet)
            total += 1024
        for packet in stream.encode(None):
            container.mux(packet)
    return buffer.getvalue()

def test_probe_stops_when_the_download_is_cancelled(tmp_path):
    path = tmp_path / "cancelled.audio"
    path.write_bytes(_wav(1))
    with pytest.raises(uploads.ProbeCancelled):
        uploads.probe_media(path, 10, should_cancel=lambda: True)

def test_raw_adts_duration_is_enforced(config, add_user):
    add_user("student")
    recording = _adts(2)
    with TestClient(create_app(replace(config, max_duration_seconds=1))) as client:
        _login(client)
        upload_id = _start(client).json()["id"]
        assert _put(client, upload_id, 0, recording).status_code == 200
        response = _complete(client, upload_id, 1)
        assert response.status_code == 422
        assert "limit" in response.json()["detail"]

    with TestClient(create_app(replace(config, max_duration_seconds=10))) as client:
        _login(client)
        upload_id = _start(client).json()["id"]
        assert _put(client, upload_id, 0, recording).status_code == 200
        assert _complete(client, upload_id, 1).status_code == 200
def test_unknown_metadata_duration_is_measured(config, add_user, monkeypatch):
    add_user("student")
    monkeypatch.setattr(uploads, "_container_seconds", lambda container: None)
    with TestClient(create_app(replace(config, max_duration_seconds=1))) as client:
        _login(client)
        upload_id = _start(client).json()["id"]
        assert _put(client, upload_id, 0, _wav(2)).status_code == 200
        response = _complete(client, upload_id, 1)
        assert response.status_code == 422
        assert "limit" in response.json()["detail"]


def test_understated_header_duration_is_measured(config, add_user, monkeypatch):
    add_user("student")
    monkeypatch.setattr(uploads, "_container_seconds", lambda container: 0.2)
    with TestClient(create_app(replace(config, max_duration_seconds=1))) as client:
        _login(client)
        upload_id = _start(client).json()["id"]
        assert _put(client, upload_id, 0, _wav(2)).status_code == 200
        response = _complete(client, upload_id, 1)
        assert response.status_code == 422
        assert "limit" in response.json()["detail"]


def test_undeterminable_duration_is_refused(config, add_user, monkeypatch):
    add_user("student")
    monkeypatch.setattr(uploads, "_container_seconds", lambda container: None)
    monkeypatch.setattr(
        uploads, "_demux_seconds", lambda container, limit, deadline, should_cancel=None: None
    )
    with TestClient(create_app(config)) as client:
        _login(client)
        upload_id = _start(client).json()["id"]
        assert _put(client, upload_id, 0, _wav(1)).status_code == 200
        response = _complete(client, upload_id, 1)
        assert response.status_code == 422
        assert "could not be determined" in response.json()["detail"]
        assert not (config.incoming_dir / f"{upload_id}.audio").exists()
def test_concurrent_same_index_puts_keep_file_and_hash_in_step(
    client, add_user, config, dbconn
):
    add_user("student")
    _login(client)
    upload_id = _start(client).json()["id"]
    bodies = [b"a" * 4096, b"b" * 4096]

    def send(index):
        return _put(client, upload_id, 0, bodies[index % 2]).status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(send, range(20)))

    assert set(results) <= {200, 409}
    assert 200 in results
    row = dbconn.execute(
        "SELECT size, sha256 FROM upload_chunks WHERE upload_id = ? AND idx = 0",
        (upload_id,),
    ).fetchone()
    stored = uploads.chunk_file(config.incoming_dir, upload_id, 0).read_bytes()
    assert stored in bodies
    assert hashlib.sha256(stored).hexdigest() == row["sha256"]
    assert len(stored) == row["size"]
    assert client.get(f"/api/uploads/{upload_id}").json()["total_bytes"] == len(
        stored
    )
def test_assembly_refuses_a_chunk_that_no_longer_matches(client, add_user, config):
    add_user("student")
    _login(client)
    upload_id = _start(client).json()["id"]
    assert _put(client, upload_id, 0, _wav(1)).status_code == 200
    uploads.chunk_file(config.incoming_dir, upload_id, 0).write_bytes(b"tampered")
    response = _complete(client, upload_id, 1)
    assert response.status_code == 422
    assert "recorded hash" in response.json()["detail"]
    assert not (config.incoming_dir / f"{upload_id}.audio").exists()
    info = client.get(f"/api/uploads/{upload_id}").json()
    assert info["state"] == "open"
    assert info["received"] == []
    assert list(config.incoming_dir.iterdir()) == []


def test_stale_temp_files_are_swept(config):
    incoming = config.incoming_dir
    incoming.mkdir(parents=True, exist_ok=True)
    old = time.time() - 2 * 3600
    stale = [
        f"{uploads.new_id()}.tmp-{label}-deadbeef"
        for label in ("assemble", "chunk", "download")
    ]
    for name in stale:
        path = incoming / name
        path.write_bytes(b"x")
        os.utime(path, (old, old))
    fresh = incoming / f"{uploads.new_id()}.tmp-assemble-deadbeef"
    fresh.write_bytes(b"x")
    kept = incoming / f"{uploads.new_id()}.audio"
    kept.write_bytes(b"keep")
    outside = config.data_dir / "outside.tmp-chunk-deadbeef"
    outside.write_bytes(b"x")
    os.utime(outside, (old, old))

    removed = uploads.cleanup_stale_temps(incoming)
    assert sorted(removed) == sorted(stale)
    assert all(not (incoming / name).exists() for name in stale)
    assert fresh.exists()
    assert kept.exists()
    assert outside.exists()
def test_json_bodies_are_capped_on_every_route(client, add_user, dbconn):
    user_id = add_user("student")
    _login(client)
    upload_id = _start(client).json()["id"]
    job_id = uploads.new_id()
    db.create_job(dbconn, user_id, job_id, source="file", model="large-v3-turbo")
    big = b"x" * (9 * 1024)

    uploads_post = client.post("/api/uploads", content=big, headers=CSRF_HEADERS)
    assert uploads_post.status_code == 413
    links_post = client.post("/api/links", content=big, headers=CSRF_HEADERS)
    assert links_post.status_code == 413
    complete = client.post(
        f"/api/uploads/{upload_id}/complete", content=big, headers=CSRF_HEADERS
    )
    assert complete.status_code == 413
    cancel = client.post(
        f"/api/jobs/{job_id}/cancel", content=big, headers=CSRF_HEADERS
    )
    assert cancel.status_code == 413
    assert _put(client, upload_id, 0, b"z" * 20000).status_code == 200
def test_crashed_link_fetch_is_swept(config, dbconn, add_user):
    user_id = add_user("student")
    upload_id = uploads.new_id()
    job_id = uploads.new_id()
    long_ago = db.to_iso(datetime.now(timezone.utc) - timedelta(hours=25))
    db.create_upload(
        dbconn, user_id, upload_id, source="link", model="m", now=long_ago
    )
    db.insert_job(
        dbconn,
        user_id,
        job_id,
        source="link",
        model="m",
        upload_id=upload_id,
        state="fetching",
        now=long_ago,
    )
    fresh_upload = uploads.new_id()
    fresh_job = uploads.new_id()
    db.create_upload(dbconn, user_id, fresh_upload, source="link", model="m")
    db.insert_job(
        dbconn,
        user_id,
        fresh_job,
        source="link",
        model="m",
        upload_id=fresh_upload,
        state="fetching",
    )
    dbconn.commit()
    config.incoming_dir.mkdir(parents=True, exist_ok=True)
    stale_audio = config.incoming_dir / f"{upload_id}.audio"
    stale_audio.write_bytes(b"partial download")
    fresh_audio = config.incoming_dir / f"{fresh_upload}.audio"
    fresh_audio.write_bytes(b"partial download")

    assert uploads.cleanup_stale_fetches(dbconn, config.incoming_dir) == [
        job_id
    ]
    assert not stale_audio.exists()
    assert fresh_audio.exists()
    states = {
        row["id"]: row["state"]
        for row in dbconn.execute("SELECT id, state FROM jobs")
    }
    assert states[job_id] == "failed"
    assert states[fresh_job] == "fetching"
    uploads_states = {
        row["id"]: row["state"]
        for row in dbconn.execute("SELECT id, state FROM uploads")
    }
    assert uploads_states[upload_id] == "abandoned"
    assert uploads_states[fresh_upload] == "open"
def _mp4_with_a_lying_duration(seconds=2, rate=44100):
    buffer = io.BytesIO()
    with av.open(buffer, "w", format="mp4") as container:
        stream = container.add_stream("aac", rate=rate)
        stream.bit_rate = 64000
        total = 0
        while total < rate * seconds:
            frame = av.AudioFrame(format="s16", layout="mono", samples=1024)
            frame.sample_rate = rate
            frame.pts = total
            frame.planes[0].update(b"\x00" * frame.planes[0].buffer_size)
            for packet in stream.encode(frame):
                container.mux(packet)
            total += 1024
        for packet in stream.encode(None):
            container.mux(packet)
    data = bytearray(buffer.getvalue())
    index = data.find(b"mdhd")
    assert index > 0
    offset = index + (20 if data[index + 4] == 0 else 28)
    struct.pack_into(">I", data, offset, 100)
    return bytes(data)


def test_lying_duration_header_is_measured_not_trusted(config, add_user):
    add_user("student")
    recording = _mp4_with_a_lying_duration(2)
    with TestClient(create_app(replace(config, max_duration_seconds=1))) as client:
        _login(client)
        upload_id = _start(client).json()["id"]
        assert _put(client, upload_id, 0, recording).status_code == 200
        response = _complete(client, upload_id, 1)
        assert response.status_code == 422
        assert "limit" in response.json()["detail"]

    with TestClient(create_app(replace(config, max_duration_seconds=10))) as client:
        _login(client)
        upload_id = _start(client).json()["id"]
        assert _put(client, upload_id, 0, recording).status_code == 200
        assert _complete(client, upload_id, 1).status_code == 200

def test_unmeasurable_duration_is_refused_even_with_a_header(
    config, add_user, monkeypatch
):
    add_user("student")
    monkeypatch.setattr(uploads, "_container_seconds", lambda container: 0.2)
    monkeypatch.setattr(
        uploads, "_demux_seconds", lambda container, limit, deadline, should_cancel=None: None
    )
    with TestClient(create_app(config)) as client:
        _login(client)
        upload_id = _start(client).json()["id"]
        assert _put(client, upload_id, 0, _wav(1)).status_code == 200
        response = _complete(client, upload_id, 1)
        assert response.status_code == 422
        assert "could not be determined" in response.json()["detail"]
        assert not (config.incoming_dir / f"{upload_id}.audio").exists()


def test_concurrent_completes_have_one_winner(client, add_user):
    add_user("student")
    _login(client)
    upload_id = _start(client).json()["id"]
    assert _put(client, upload_id, 0, _wav(1)).status_code == 200

    def complete(_):
        return _complete(client, upload_id, 1).status_code

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(complete, range(4)))

    assert sorted(results) == [200, 409, 409, 409]
    assert len(client.get("/api/jobs").json()["jobs"]) == 1
    assert client.get(f"/api/uploads/{upload_id}").json()["state"] == "complete"


def test_completing_an_upload_evicts_its_chunk_lock(client, add_user):
    add_user("student")
    _login(client)
    upload_id = _start(client).json()["id"]
    assert _put(client, upload_id, 0, _wav(1)).status_code == 200
    assert upload_id in client.app.state.chunk_locks
    assert _complete(client, upload_id, 1).status_code == 200
    assert upload_id not in client.app.state.chunk_locks

def test_abandoned_uploads_are_reported_for_lock_eviction(config, dbconn, add_user):
    user_id = add_user("student")
    stale = uploads.new_id()
    long_ago = db.to_iso(datetime.now(timezone.utc) - timedelta(hours=25))
    db.create_upload(dbconn, user_id, stale, source="file", model="m", now=long_ago)

    seen = []
    cleaner = uploads.CleanupThread(config, on_abandoned=seen.append)
    cleaner.run_once()

    assert seen == [stale]


def test_startup_fails_leftover_fetches_and_removes_their_audio(
    config, dbconn, add_user
):
    user_id = add_user("student")
    upload_id = uploads.new_id()
    job_id = uploads.new_id()
    db.create_upload(dbconn, user_id, upload_id, source="link", model="m")
    db.insert_job(
        dbconn,
        user_id,
        job_id,
        source="link",
        model="m",
        upload_id=upload_id,
        state="fetching",
    )
    dbconn.commit()
    config.incoming_dir.mkdir(parents=True, exist_ok=True)
    audio = config.incoming_dir / f"{upload_id}.audio"
    audio.write_bytes(b"crashed download")

    with TestClient(create_app(config)):
        pass

    state = dbconn.execute(
        "SELECT state FROM jobs WHERE id = ?", (job_id,)
    ).fetchone()[0]
    assert state == "failed"
    assert not audio.exists()


def test_link_uploads_reject_chunk_and_complete_routes(client, add_user, dbconn):
    user_id = add_user("student")
    _login(client)
    upload_id = uploads.new_id()
    db.create_upload(
        dbconn, user_id, upload_id, source="link", model="large-v3-turbo"
    )

    assert _put(client, upload_id, 0, b"x").status_code == 409
    assert _complete(client, upload_id, 1).status_code == 409
    assert client.get(f"/api/uploads/{upload_id}").json()["state"] == "open"

def test_queued_cap_counts_fetches_in_flight(config, add_user, dbconn, monkeypatch):
    add_user("student")
    started = threading.Event()
    release = threading.Event()
    recording = _wav(1)

    def slow(url, destination, *, max_bytes, should_cancel=None, **kwargs):
        started.set()
        assert release.wait(10)
        destination.write_bytes(recording)
        return len(recording)

    monkeypatch.setattr(links, "fetch_direct_link", slow)
    tuned = replace(config, max_queued_jobs=3, max_user_link_fetches=2)
    with TestClient(create_app(tuned)) as client:
        _login(client)
        for _ in range(2):
            response = client.post(
                "/api/links",
                json={
                    "url": "http://media.test/lecture.mp3",
                    "model": "large-v3-turbo",
                    "language": "auto",
                },
                headers=CSRF_HEADERS,
            )
            assert response.status_code == 201, response.text
        assert started.wait(10)

        first = _start(client).json()["id"]
        assert _put(client, first, 0, recording).status_code == 200
        assert _complete(client, first, 1).status_code == 200

        second = _start(client).json()["id"]
        assert _put(client, second, 0, recording).status_code == 200
        assert _complete(client, second, 1).status_code == 429
        assert client.get(f"/api/uploads/{second}").json()["state"] == "open"

        release.set()
        assert client.app.state.link_fetcher.wait(20)

    queued = dbconn.execute(
        "SELECT COUNT(*) FROM jobs WHERE state = 'queued'"
    ).fetchone()[0]
    assert queued == 3


def test_stuck_completing_upload_is_swept(config, dbconn, add_user):
    user_id = add_user("student")
    stuck = uploads.new_id()
    fresh = uploads.new_id()
    long_ago = db.to_iso(datetime.now(timezone.utc) - timedelta(hours=2))
    db.create_upload(dbconn, user_id, stuck, source="file", model="m", now=long_ago)
    db.create_upload(dbconn, user_id, fresh, source="file", model="m")
    dbconn.execute(
        "UPDATE uploads SET state = 'completing', updated_at = ? WHERE id = ?",
        (long_ago, stuck),
    )
    dbconn.execute(
        "UPDATE uploads SET state = 'completing' WHERE id = ?", (fresh,)
    )
    dbconn.commit()

    part = uploads.chunk_file(config.incoming_dir, stuck, 0)
    part.parent.mkdir(parents=True, exist_ok=True)
    part.write_bytes(b"half a lecture")
    fresh_part = uploads.chunk_file(config.incoming_dir, fresh, 0)
    fresh_part.parent.mkdir(parents=True, exist_ok=True)
    fresh_part.write_bytes(b"still arriving")
    partial_audio = config.incoming_dir / f"{stuck}.audio"
    partial_audio.write_bytes(b"partial assembly")

    abandoned = uploads.cleanup_stale_completions(dbconn, config.incoming_dir)
    assert abandoned == [stuck]
    assert not (config.incoming_dir / stuck).exists()
    assert not partial_audio.exists()
    assert (config.incoming_dir / fresh).exists()
    assert fresh_part.exists()
    states = {
        row["id"]: row["state"]
        for row in dbconn.execute("SELECT id, state FROM uploads")
    }
    assert states[stuck] == "abandoned"
    assert states[fresh] == "completing"

def test_startup_sweeps_stuck_completing_uploads(config, dbconn, add_user):
    user_id = add_user("student")
    stuck = uploads.new_id()
    long_ago = db.to_iso(datetime.now(timezone.utc) - timedelta(hours=2))
    db.create_upload(dbconn, user_id, stuck, source="file", model="m", now=long_ago)
    dbconn.execute(
        "UPDATE uploads SET state = 'completing', updated_at = ? WHERE id = ?",
        (long_ago, stuck),
    )
    dbconn.commit()
    part = uploads.chunk_file(config.incoming_dir, stuck, 0)
    part.parent.mkdir(parents=True, exist_ok=True)
    part.write_bytes(b"half a lecture")
    audio = config.incoming_dir / f"{stuck}.audio"
    audio.write_bytes(b"partial assembly")

    with TestClient(create_app(config)):
        pass

    assert dbconn.execute(
        "SELECT state FROM uploads WHERE id = ?", (stuck,)
    ).fetchone()[0] == "abandoned"
    assert not (config.incoming_dir / stuck).exists()
    assert not audio.exists()


def test_completion_heartbeat_outlives_the_stale_sweep(config, dbconn, add_user):
    user_id = add_user("student")
    upload_id = uploads.new_id()
    long_ago = db.to_iso(datetime.now(timezone.utc) - timedelta(hours=2))
    db.create_upload(
        dbconn, user_id, upload_id, source="file", model="m", now=long_ago
    )
    dbconn.execute(
        "UPDATE uploads SET state = 'completing', updated_at = ? WHERE id = ?",
        (long_ago, upload_id),
    )
    dbconn.commit()

    def state():
        return dbconn.execute(
            "SELECT state FROM uploads WHERE id = ?", (upload_id,)
        ).fetchone()[0]

    with uploads.CompletionHeartbeat(
        config.db_path, user_id, upload_id, interval_seconds=0.02
    ):
        deadline = time.monotonic() + 5
        stamp = long_ago
        while time.monotonic() < deadline:
            stamp = dbconn.execute(
                "SELECT updated_at FROM uploads WHERE id = ?", (upload_id,)
            ).fetchone()[0]
            if stamp != long_ago:
                break
            time.sleep(0.01)
        assert stamp != long_ago, "the heartbeat never refreshed the upload"
        # A two-hour-old stamp would have been swept; the fresh one must not be.
        assert uploads.cleanup_stale_completions(
            dbconn, config.incoming_dir
        ) == []
        assert state() == "completing"

    dbconn.execute(
        "UPDATE uploads SET updated_at = ? WHERE id = ?",
        (long_ago, upload_id),
    )
    dbconn.commit()
    assert uploads.cleanup_stale_completions(dbconn, config.incoming_dir) == [
        upload_id
    ]
    assert state() == "abandoned"

def test_a_junction_inside_the_incoming_folder_is_refused(config):
    target = config.incoming_dir.parent / "junction-target"
    target.mkdir(parents=True, exist_ok=True)
    marker = target / "secret.txt"
    marker.write_text("not for the server", encoding="utf-8")
    config.incoming_dir.mkdir(parents=True, exist_ok=True)
    upload_id = uploads.new_id()
    junction = config.incoming_dir / upload_id
    try:
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junction), str(target)],
            capture_output=True,
            text=True,
        )
    except OSError:
        pytest.skip("this platform has no junction support")
    if result.returncode != 0:
        pytest.skip("this filesystem cannot create a junction without elevation")
    try:
        assert junction.is_dir()
        with pytest.raises(uploads.UploadPathError):
            uploads.upload_dir(config.incoming_dir, upload_id)
        with pytest.raises(uploads.UploadPathError):
            uploads.chunk_file(config.incoming_dir, upload_id, 0)
        with pytest.raises(uploads.UploadPathError):
            uploads.remove_chunks(config.incoming_dir, upload_id)
    finally:
        os.rmdir(junction)
    assert marker.read_text(encoding="utf-8") == "not for the server"
