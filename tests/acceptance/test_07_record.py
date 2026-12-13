"""Acceptance tests: recording in the room (brief 07).

Black box over HTTP: the real server in a subprocess, its own data folder,
accounts made with ``python -m server.manage`` and recordings generated with
PyAV under ``data/tmp/qa`` (a WebM/Opus file whose header has no duration, and
an MP4/AAC file). Real transcription needs ``MYNA_ACCEPT_GPU=1``.
"""
from __future__ import annotations

import io
import os
import re
import socket
import subprocess
import time
import uuid

import av
import httpx
import pytest

from .conftest import (
    CSRF_HEADER,
    PASSWORD,
    Server,
    complete,
    put_chunk,
    repo_root,
    run_worker,
    sha,
    split,
    venv_python,
    wait_for_job_state,
    worker_log_text,
)

GPU = os.environ.get("MYNA_ACCEPT_GPU") == "1"
MEDIA_SECONDS = 60.0

EXPECTED_CSP = {
    "default-src": "'self'",
    "frame-ancestors": "'none'",
    "base-uri": "'none'",
    "form-action": "'self'",
}
INLINE_STYLE = re.compile(r"\sstyle\s*=", re.IGNORECASE)
INLINE_HANDLER = re.compile(r"\son[a-z]+\s*=", re.IGNORECASE)
SCRIPT_TAG = re.compile(r"<script\b[^>]*>", re.IGNORECASE)
STYLE_TAG = re.compile(r"<style\b", re.IGNORECASE)


@pytest.fixture(scope="module")
def record_server():
    """A real server whose data folder also gets this PC's certificates."""
    server = Server("record07")
    server.start()
    try:
        result = subprocess.run(
            [venv_python(), "-m", "server.certs", "init"],
            cwd=str(repo_root()),
            env=server.env,
            capture_output=True,
            text=True,
            timeout=180,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        yield server
    finally:
        server.stop()
def _encode(source, destination, container_format, codec, rate, live=False):
    """Encode the first minute of ``source`` with PyAV, no network."""
    buffer = io.BytesIO()
    options = {"live": "1"} if live else {}
    with av.open(str(source)) as incoming:
        stream_in = incoming.streams.audio[0]
        resampler = av.AudioResampler(format="s16", layout="mono", rate=rate)
        with av.open(
            buffer, "w", format=container_format, options=options
        ) as outgoing:
            stream = outgoing.add_stream(codec, rate=rate)
            stream.bit_rate = 64000
            total = 0
            stop = int(rate * MEDIA_SECONDS)
            done = False
            for frame in incoming.decode(stream_in):
                for part in resampler.resample(frame):
                    if part is None:
                        continue
                    data = part.to_ndarray()
                    out = av.AudioFrame(
                        format="s16", layout="mono", samples=part.samples
                    )
                    out.sample_rate = rate
                    out.planes[0].update(data.tobytes())
                    out.pts = total
                    total += part.samples
                    for packet in stream.encode(out):
                        outgoing.mux(packet)
                    if total >= stop:
                        done = True
                        break
                if done:
                    break
            for packet in stream.encode(None):
                outgoing.mux(packet)
    destination.write_bytes(buffer.getvalue())
    return destination

@pytest.fixture(scope="module")
def room_media(five_minute_clip):
    """A WebM/Opus recording with no duration header and an MP4/AAC one."""
    directory = repo_root() / "data" / "tmp" / "qa" / "brief07"
    directory.mkdir(parents=True, exist_ok=True)
    webm = directory / "room-60s.webm"
    mp4 = directory / "room-60s.m4a"
    if not webm.is_file():
        _encode(five_minute_clip, webm, "webm", "libopus", 48000, live=True)
    if not mp4.is_file():
        _encode(five_minute_clip, mp4, "mp4", "aac", 44100)
    with av.open(str(webm)) as container:
        assert container.duration is None, "the fixture must have no duration"
    return {"webm": webm, "mp4": mp4}


def start_room(client, **overrides):
    body = {
        "source": "room",
        "title": "Lecture recording",
        "model": "large-v3-turbo",
        "language": "auto",
        "expected_speakers": 0,
    }
    body.update(overrides)
    response = client.post("/api/uploads", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def upload_recording(client, data, parts=4, **overrides):
    upload_id = start_room(client, **overrides)["id"]
    pieces = split(data, parts)
    for index, piece in enumerate(pieces):
        response = put_chunk(client, upload_id, index, piece)
        assert response.status_code == 200, (index, response.text)
    response = complete(client, upload_id, len(pieces))
    assert response.status_code == 200, response.text
    return upload_id, response.json()["job_id"]

def _page_security(response):
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/html")
    header = response.headers.get("content-security-policy", "")
    directives = {}
    for piece in header.split(";"):
        piece = piece.strip()
        if not piece:
            continue
        name, _, value = piece.partition(" ")
        directives[name] = value.strip()
    assert directives == EXPECTED_CSP, header
    assert "unsafe-inline" not in header
    assert "unsafe-eval" not in header
    assert response.headers.get("x-content-type-options") == "nosniff"
    assert response.headers.get("referrer-policy") == "no-referrer"
    assert response.headers.get("cache-control") == "no-store"

def test_the_record_page_is_signed_in_only(record_server):
    anon = record_server.anon_client()
    try:
        response = anon.get("/record")
        assert response.status_code == 302
        assert response.headers["location"] == "/login"
        setup = anon.get("/setup-phone")
        _page_security(setup)
        body = setup.text
        for needle in (
            "Android",
            "iPhone",
            "Certificate Trust Settings",
            "/ca.crt",
            "firewall",
        ):
            assert needle.lower() in body.lower(), needle
        assert "javascript:" not in body.lower()
    finally:
        anon.close()

def test_ca_certificate_is_public_and_private_keys_are_not_routed(record_server):
    folder = record_server.data_dir / "certs"
    ca_bytes = (folder / "ca.crt").read_bytes()
    anon = record_server.anon_client()
    try:
        response = anon.get("/ca.crt")
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "application/x-x509-ca-cert"
        assert "attachment" in response.headers.get("content-disposition", "")
        assert response.content == ca_bytes
        assert b"BEGIN CERTIFICATE" in response.content
        assert b"PRIVATE KEY" not in response.content
        for route in (
            "/ca.key",
            "/server.key",
            "/certs/ca.key",
            "/certs/server.key",
            "/static/%2e%2e/certs/ca.key",
            "/static/..%2fcerts%2fserver.key",
            "/data/hosted/certs/ca.key",
        ):
            response = anon.get(route)
            assert response.status_code in (404, 405), (route, response.status_code)
            assert b"PRIVATE KEY" not in response.content, route
        keys = [
            path
            for path in record_server.data_dir.rglob("*")
            if path.is_file() and b"BEGIN PRIVATE KEY" in path.read_bytes()
        ]
        assert {path.name for path in keys} == {"ca.key", "server.key"}
        assert all(path.parent == folder for path in keys)
    finally:
        anon.close()

def test_signed_in_student_gets_the_recorder_with_no_inline_code(record_server):
    client = record_server.new_client("recpage")
    try:
        response = client.get("/record")
        _page_security(response)
        body = response.text
        for needle in (
            "Start recording",
            "Stop recording",
            "Save a copy on this device",
            "recording policy",
            "Expected speakers",
            "Detect automatically",
            "Microphone level",
            "Recordings kept on this device",
        ):
            assert needle in body, needle
        tags = SCRIPT_TAG.findall(body)
        assert tags
        for tag in tags:
            assert re.search(r"\bsrc\s*=", tag), tag
        assert STYLE_TAG.search(body) is None
        assert INLINE_STYLE.search(body) is None
        assert INLINE_HANDLER.search(body) is None
        assert 'type="module"' in body
        assert "/static/js/record.js" in body
        for asset in (
            "/static/js/record.js",
            "/static/js/record-queue.js",
            "/static/js/record-plan.js",
            "/static/js/record-store.js",
            "/static/js/setup-phone.js",
        ):
            response = client.get(asset)
            assert response.status_code == 200, (asset, response.status_code)
            assert response.headers["content-type"].startswith("text/javascript")
            assert len(response.content) > 100, asset
    finally:
        client.close()

def test_generated_webm_opus_without_a_duration_header_queues_a_job(
    record_server, room_media
):
    client = record_server.new_client("roomwebm")
    try:
        data = room_media["webm"].read_bytes()
        upload_id, job_id = upload_recording(
            client, data, title="Room WebM lecture"
        )
        job = client.get(f"/api/jobs/{job_id}").json()
        assert job["state"] == "queued"
        assert job["source"] == "room"
        assert job["audio_seconds"] == pytest.approx(MEDIA_SECONDS, abs=2.0)
        assert job["title"] == "Room WebM lecture"
        assert record_server.audio_path(upload_id).read_bytes() == data
        info = client.get(f"/api/uploads/{upload_id}").json()
        assert info["state"] == "complete"
        assert info["job_id"] == job_id
        incoming = record_server.incoming_root()
        assert not (incoming / upload_id).exists()
        assert not list(incoming.glob(upload_id + ".tmp-*"))
    finally:
        client.close()


def test_generated_mp4_aac_recording_queues_a_job(record_server, room_media):
    client = record_server.new_client("roommp4")
    try:
        data = room_media["mp4"].read_bytes()
        upload_id, job_id = upload_recording(
            client, data, title="Room MP4 lecture"
        )
        job = client.get(f"/api/jobs/{job_id}").json()
        assert job["state"] == "queued"
        assert job["source"] == "room"
        assert job["audio_seconds"] == pytest.approx(MEDIA_SECONDS, abs=2.0)
        assert record_server.audio_path(upload_id).read_bytes() == data
        incoming = record_server.incoming_root()
        assert not (incoming / upload_id).exists()
        assert not list(incoming.glob(upload_id + ".tmp-*"))
    finally:
        client.close()

def _drop_mid_chunk(server, client, upload_id, index, piece, sent):
    """Send only the start of a chunk, then close the connection mid-body."""
    session = client.cookies.get("myna_session")
    assert session
    head = (
        "PUT /api/uploads/%s/chunks/%s HTTP/1.1\r\n"
        "Host: 127.0.0.1:%s\r\n"
        "%s: 1\r\n"
        "Cookie: myna_session=%s\r\n"
        "X-Chunk-SHA256: %s\r\n"
        "Content-Type: application/octet-stream\r\n"
        "Content-Length: %s\r\n"
        "Connection: close\r\n\r\n"
    ) % (
        upload_id,
        index,
        server.port,
        CSRF_HEADER,
        session,
        sha(piece),
        len(piece),
    )
    with socket.create_connection(("127.0.0.1", server.port), timeout=10) as sock:
        sock.sendall(head.encode("ascii") + piece[:sent])


def _wait_until(check, message, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.05)
    raise AssertionError(message)


def _no_dropped_temp(server, upload_id):
    return not any(
        ".tmp-" in path.name for path in server.files_for(upload_id)
    )

def test_a_dropped_connection_mid_recording_resumes_and_completes(
    record_server, room_media
):
    username = "dropped_" + uuid.uuid4().hex[:10]
    record_server.create_user(username)
    first = record_server.login(username)
    data = room_media["webm"].read_bytes()
    pieces = split(data, 4)
    upload_id = start_room(first, title="Resumed lecture")["id"]
    assert put_chunk(first, upload_id, 0, pieces[0]).status_code == 200

    _drop_mid_chunk(
        record_server, first, upload_id, 1, pieces[1], len(pieces[1]) // 2
    )
    first.close()
    _wait_until(
        lambda: _no_dropped_temp(record_server, upload_id),
        "the dropped chunk left a temporary file behind",
    )
    chunk_dir = record_server.incoming_root() / upload_id
    assert not (chunk_dir / "1.part").exists()
    assert (chunk_dir / "0.part").is_file()

    second = record_server.login(username)
    other = record_server.new_client("nosyroom")
    try:
        info = second.get(f"/api/uploads/{upload_id}").json()
        assert info["state"] == "open"
        assert info["received"] == [0]
        assert info["total_bytes"] == len(pieces[0])
        assert other.get(f"/api/uploads/{upload_id}").status_code == 404
        assert complete(other, upload_id, 4).status_code == 404

        missing = complete(second, upload_id, 4)
        assert missing.status_code == 400, missing.text
        assert "missing chunks" in missing.text.lower()
        assert "1" in missing.text
        assert second.get(f"/api/uploads/{upload_id}").json()["state"] == "open"
        for index in (2, 3, 1):
            response = put_chunk(second, upload_id, index, pieces[index])
            assert response.status_code == 200, (index, response.text)
        assert put_chunk(second, upload_id, 0, pieces[0]).status_code == 200
        response = complete(second, upload_id, 4)
        assert response.status_code == 200, response.text
        job_id = response.json()["job_id"]

        job = second.get(f"/api/jobs/{job_id}").json()
        assert job["state"] == "queued"
        assert job["source"] == "room"
        assert job["audio_seconds"] == pytest.approx(MEDIA_SECONDS, abs=2.0)
        assert record_server.audio_path(upload_id).read_bytes() == data
        incoming = record_server.incoming_root()
        assert not (incoming / upload_id).exists()
        assert not list(incoming.glob(upload_id + ".tmp-*"))
        assert second.get(f"/jobs/{job_id}").status_code == 200
        assert other.get(f"/jobs/{job_id}").status_code == 404
        anon = record_server.anon_client()
        try:
            assert anon.get(f"/jobs/{job_id}").status_code == 302
        finally:
            anon.close()
    finally:
        other.close()
        second.close()

@pytest.fixture(scope="module")
def room_transcripts(worker_server, room_media):
    """One real transcription per generated recording, GPU only."""
    if not GPU:
        pytest.skip("real transcription needs MYNA_ACCEPT_GPU=1")
    client = worker_server.new_client("roomworker")
    client.timeout = httpx.Timeout(600)
    entries = []
    try:
        for label in ("webm", "mp4"):
            data = room_media[label].read_bytes()
            upload_id, job_id = upload_recording(
                client, data, parts=20, title="Room " + label
            )
            audio = worker_server.audio_path(upload_id)
            assert audio.is_file(), "the server should have assembled the audio"
            assert audio.read_bytes() == data
            result = run_worker(worker_server, timeout=900)
            log = worker_log_text(worker_server)
            output = result.stdout + result.stderr + log
            assert result.returncode == 0, (
                "worker exited %s\n%s" % (result.returncode, output[-6000:])
            )
            job = wait_for_job_state(
                client, job_id, {"done", "failed"}, timeout=300
            )
            entries.append(
                {
                    "label": label,
                    "upload_id": upload_id,
                    "job_id": job_id,
                    "job": job,
                    "output": output,
                }
            )
        yield {"server": worker_server, "client": client, "entries": entries}
    finally:
        client.close()

def test_room_recordings_become_transcripts_on_the_gpu(room_transcripts):
    server = room_transcripts["server"]
    client = room_transcripts["client"]
    assert len(room_transcripts["entries"]) == 2
    for entry in room_transcripts["entries"]:
        job = client.get(f"/api/jobs/{entry['job_id']}").json()
        assert job["state"] == "done", (entry["label"], job)
        assert job["progress"] == 1.0
        assert job["source"] == "room"
        assert job["audio_seconds"] == pytest.approx(MEDIA_SECONDS, abs=3.0)
        assert job["finished_at"]
        assert job["message"] is None, job["message"]
        assert "on CUDA" in entry["output"]
        assert "ran on CPU" not in entry["output"]
        assert not server.audio_path(entry["upload_id"]).exists()
        assert server.files_for(entry["upload_id"]) == []

        response = client.get(
            f"/api/jobs/{entry['job_id']}/transcript"
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["job"]["id"] == entry["job_id"]
        segments = body["segments"]
        assert segments, entry["label"]
        previous = -1.0
        for segment in segments:
            assert set(segment) == {"start", "end", "text", "speaker"}
            assert isinstance(segment["start"], float)
            assert isinstance(segment["end"], float)
            assert 0 <= segment["start"] <= segment["end"]
            assert segment["end"] <= MEDIA_SECONDS + 3.0
            assert segment["start"] >= previous - 0.001
            previous = segment["start"]
            assert segment["text"].strip()
        assert segments[-1]["end"] >= MEDIA_SECONDS * 0.5