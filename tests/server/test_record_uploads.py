from __future__ import annotations

import hashlib
import io

import av
import pytest

from conftest import CSRF_HEADERS, PASSWORD


def _login(client):
    response = client.post(
        "/api/login", json={"username": "student", "password": PASSWORD}
    )
    assert response.status_code == 200, response.text


def _webm_opus(seconds=2.0, rate=48000):
    """A WebM MediaRecorder would produce: Opus, no duration in the header."""

    buffer = io.BytesIO()
    with av.open(buffer, "w", format="webm", options={"live": "1"}) as container:
        stream = container.add_stream("libopus", rate=rate)
        stream.bit_rate = 64000
        total = 0
        while total < int(rate * seconds):
            frame = av.AudioFrame(format="s16", layout="mono", samples=960)
            frame.sample_rate = rate
            frame.pts = total
            frame.planes[0].update(b"\x00" * frame.planes[0].buffer_size)
            for packet in stream.encode(frame):
                container.mux(packet)
            total += 960
        for packet in stream.encode(None):
            container.mux(packet)
    return buffer.getvalue()


def _mp4_aac(seconds=2.0, rate=44100):
    buffer = io.BytesIO()
    with av.open(buffer, "w", format="mp4") as container:
        stream = container.add_stream("aac", rate=rate)
        stream.bit_rate = 64000
        total = 0
        while total < int(rate * seconds):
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
def _split(data, count):
    step = len(data) // count
    pieces = [data[index * step:(index + 1) * step] for index in range(count - 1)]
    pieces.append(data[(count - 1) * step:])
    return pieces


def _start(client):
    return client.post(
        "/api/uploads",
        json={
            "source": "room",
            "title": "Lecture recording",
            "model": "large-v3-turbo",
            "language": "auto",
        },
        headers=CSRF_HEADERS,
    )


def _put(client, upload_id, index, data):
    return client.put(
        f"/api/uploads/{upload_id}/chunks/{index}",
        content=data,
        headers={
            **CSRF_HEADERS,
            "X-Chunk-SHA256": hashlib.sha256(data).hexdigest(),
        },
    )


def _complete(client, upload_id, chunks):
    return client.post(
        f"/api/uploads/{upload_id}/complete",
        json={"chunks": chunks},
        headers=CSRF_HEADERS,
    )


def _upload(client, recording, pieces=4):
    upload_id = _start(client).json()["id"]
    for index, piece in enumerate(_split(recording, pieces)):
        response = _put(client, upload_id, index, piece)
        assert response.status_code == 200, response.text
    response = _complete(client, upload_id, pieces)
    assert response.status_code == 200, response.text
    return upload_id, response.json()["job_id"]
def test_webm_opus_without_a_duration_header_becomes_a_queued_job(
    client, add_user, config
):
    recording = _webm_opus(2.0)
    with av.open(io.BytesIO(recording), options={"protocol_whitelist": "file"}) as c:
        assert c.duration is None, "the fixture must have no duration header"

    add_user("student")
    _login(client)
    upload_id, job_id = _upload(client, recording)

    job = client.get(f"/api/jobs/{job_id}").json()
    assert job["state"] == "queued"
    assert job["source"] == "room"
    assert job["audio_seconds"] == pytest.approx(2.0, abs=0.2)
    audio = config.incoming_dir / f"{upload_id}.audio"
    assert audio.read_bytes() == recording
    assert job["title"] == "Lecture recording"


def test_mp4_aac_recording_becomes_a_queued_job(client, add_user, config):
    recording = _mp4_aac(2.0)
    add_user("student")
    _login(client)
    upload_id, job_id = _upload(client, recording)

    job = client.get(f"/api/jobs/{job_id}").json()
    assert job["state"] == "queued"
    assert job["source"] == "room"
    assert job["audio_seconds"] == pytest.approx(2.0, abs=0.25)
    assert (config.incoming_dir / f"{upload_id}.audio").read_bytes() == recording


def test_chunks_may_arrive_out_of_order_and_report_progress(client, add_user):
    recording = _webm_opus(1.0)
    pieces = _split(recording, 4)
    add_user("student")
    _login(client)
    upload_id = _start(client).json()["id"]

    for index in (0, 3):
        assert _put(client, upload_id, index, pieces[index]).status_code == 200
    info = client.get(f"/api/uploads/{upload_id}").json()
    assert info["received"] == [0, 3]
    assert "job_id" not in info
    for index in (1, 2):
        assert _put(client, upload_id, index, pieces[index]).status_code == 200

    completed = _complete(client, upload_id, 4)
    assert completed.status_code == 200, completed.text
    job = client.get(f"/api/jobs/{completed.json()['job_id']}").json()
    assert job["state"] == "queued"


def test_read_upload_reports_the_job_after_completion(client, add_user):
    recording = _webm_opus(1.0)
    add_user("student")
    _login(client)
    upload_id, job_id = _upload(client, recording)

    info = client.get(f"/api/uploads/{upload_id}").json()
    assert info["state"] == "complete"
    assert info["job_id"] == job_id
