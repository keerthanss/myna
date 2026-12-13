"""Offline tests for optional Groq overflow (brief 09).

Every HTTP call is mocked with ``httpx.MockTransport``; no network is used and
no real key exists anywhere in this file.
"""

from __future__ import annotations

import hashlib
import io
import logging
import shutil
import struct
import wave
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path

import av
import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient

from conftest import CSRF_HEADERS, PASSWORD
from app.core.subtitles import Segment, Word
from server import db, overflow, queue, uploads
from server.app import create_app
from server.config import load_config
from server.groq import GroqCancelled, GroqClient, GroqError
from server.worker import GROQ_FALLBACK_MESSAGE, GROQ_NOTE, Worker

FAKE_KEY = "gsk_test_key_must_never_leak_123"

def _login(client, username="student"):
    response = client.post(
        "/api/login", json={"username": username, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text


def _wav(seconds=1, rate=8000):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(struct.pack("<h", 0) * int(rate * seconds))
    return buffer.getvalue()


def _payloaded(text="hello", duration=1.0, language="en"):
    return {
        "language": language,
        "duration": duration,
        "segments": [{"start": 0.0, "end": duration, "text": text}],
        "words": [{"word": f" {text}", "start": 0.0, "end": duration}],
    }


def _enable(config, key=FAKE_KEY):
    (config.data_dir / "secrets.env").write_text(
        f"# local secrets\nGROQ_API_KEY={key}\n", encoding="utf-8"
    )
    return replace(config, overflow_enabled=True)


def _start(client, **overrides):
    body = {
        "source": "file",
        "title": "Lecture",
        "model": "large-v3-turbo",
        "language": "en",
    }
    body.update(overrides)
    return client.post("/api/uploads", json=body, headers=CSRF_HEADERS)


def _put(client, upload_id, index, data):
    headers = dict(CSRF_HEADERS)
    headers["X-Chunk-SHA256"] = hashlib.sha256(data).hexdigest()
    return client.put(
        f"/api/uploads/{upload_id}/chunks/{index}",
        content=data,
        headers=headers,
    )


def _complete(client, upload_id, chunks):
    return client.post(
        f"/api/uploads/{upload_id}/complete",
        json={"chunks": chunks},
        headers=CSRF_HEADERS,
    )

class FakeGroq:
    def __init__(self, payload=None, error=None):
        self.payload = payload if payload is not None else _payloaded()
        self.error = error
        self.calls = []

    def transcribe(
        self, path, *, language=None, on_retry=None, should_cancel=None
    ):
        self.calls.append((Path(path), language))
        if should_cancel is not None and should_cancel():
            raise GroqCancelled("cancelled")
        if self.error is not None:
            raise self.error
        return self.payload


def _user(dbconn, name="student"):
    return db.create_user(dbconn, name, "x" * 20)


def _job(
    dbconn,
    user_id,
    job_id,
    *,
    model="large-v3-turbo",
    seconds=None,
    allow_overflow=False,
    source="file",
    upload_id=None,
):
    db.create_job(
        dbconn,
        user_id,
        job_id,
        source=source,
        model=model,
        upload_id=upload_id,
        title="Lecture",
        language="en",
        allow_overflow=allow_overflow,
    )
    if seconds is not None:
        dbconn.execute(
            "UPDATE jobs SET audio_seconds = ? WHERE id = ?",
            (seconds, job_id),
        )
    dbconn.commit()


def _queued_media_job(
    config,
    dbconn,
    user_id,
    job_id,
    *,
    allow_overflow,
    seconds=3600.0,
    model="large-v3-turbo",
    audio=None,
):
    upload_id = uploads.new_id()
    db.create_upload(
        dbconn,
        user_id,
        upload_id,
        source="file",
        model=model,
        title="Lecture",
        language="en",
        allow_overflow=allow_overflow,
    )
    path = uploads.audio_file(config.incoming_dir, upload_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(audio if audio is not None else _wav(1))
    db.create_job(
        dbconn,
        user_id,
        job_id,
        source="file",
        model=model,
        upload_id=upload_id,
        title="Lecture",
        language="en",
        allow_overflow=allow_overflow,
    )
    dbconn.execute(
        "UPDATE jobs SET audio_seconds = ? WHERE id = ?", (seconds, job_id)
    )
    dbconn.commit()
    return upload_id, path

def test_overflow_is_off_by_default(config, client, add_user, dbconn):
    assert config.overflow_enabled is False
    assert config.overflow_provider == "groq"
    assert config.overflow_model == "whisper-large-v3-turbo"
    assert config.overflow_wait_minutes == 20.0
    assert config.overflow_max_upload_bytes == 19 * 1024**2
    assert overflow.available(config) is False

    assert client.get("/api/overflow").status_code == 401
    add_user("student")
    _login(client)
    assert client.get("/api/overflow").json() == {"available": False}

    started = _start(client, allow_overflow=True)
    assert started.status_code == 201, started.text
    row = dbconn.execute(
        "SELECT allow_overflow FROM uploads WHERE id = ?",
        (started.json()["id"],),
    ).fetchone()
    assert row["allow_overflow"] == 0


def test_config_json_parses_the_overflow_settings(tmp_path, monkeypatch):
    (tmp_path / "config.json").write_text(
        '{"overflow": {"enabled": true, "model": "whisper-x",'
        ' "wait_minutes": 5, "max_upload_bytes": 12345}}',
        encoding="utf-8",
    )
    monkeypatch.setenv("MYNA_HOSTED_DATA", str(tmp_path))
    config = load_config()
    assert config.overflow_enabled is True
    assert config.overflow_model == "whisper-x"
    assert config.overflow_wait_minutes == 5.0
    assert config.overflow_max_upload_bytes == 12345

def test_config_json_can_never_supply_the_groq_key(tmp_path, monkeypatch):
    (tmp_path / "config.json").write_text(
        '{"overflow": {"enabled": true}, "groq_api_key": "' + FAKE_KEY + '"}',
        encoding="utf-8",
    )
    monkeypatch.setenv("MYNA_HOSTED_DATA", str(tmp_path))
    config = load_config()
    assert not hasattr(config, "groq_api_key")
    assert FAKE_KEY not in repr(config)
    assert overflow.read_api_key(config.data_dir) is None
    assert overflow.available(config) is False

    (tmp_path / "secrets.env").write_text(
        f'GROQ_API_KEY="{FAKE_KEY}"\n', encoding="utf-8"
    )
    assert overflow.read_api_key(config.data_dir) == FAKE_KEY
    assert overflow.available(config) is True


def test_enabled_without_a_key_warns_once_and_stays_off(
    config, add_user, dbconn, caplog
):
    add_user("student")
    tuned = replace(config, overflow_enabled=True)
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        app = create_app(tuned)
    assert overflow.MISSING_KEY_WARNING in caplog.text

    with TestClient(app) as client:
        _login(client)
        assert client.get("/api/overflow").json() == {"available": False}
        started = _start(client, allow_overflow=True)
        assert started.status_code == 201
        row = dbconn.execute(
            "SELECT allow_overflow FROM uploads WHERE id = ?",
            (started.json()["id"],),
        ).fetchone()
        assert row["allow_overflow"] == 0

    caplog.clear()
    worker = Worker(tuned)
    with caplog.at_level(logging.WARNING):
        worker.startup()
    messages = [
        record.getMessage()
        for record in caplog.records
        if record.name == "myna.worker"
    ]
    assert messages.count(overflow.MISSING_KEY_WARNING) == 1
    assert worker._overflow_active is False

class LocalTranscriber:
    """A stand-in for the desktop transcriber, with no GPU work."""

    def __init__(self, device="cuda", error=None):
        self.device = device
        self.error = error
        self.calls = 0

    def load(self, options, log=lambda message: None, **kwargs):
        return (self.device, "int8_float16" if self.device == "cuda" else "int8")

    def unload(self):
        pass

    def transcribe(
        self,
        media_path,
        options,
        on_progress=lambda fraction: None,
        should_cancel=lambda: False,
        log=lambda message: None,
        **kwargs,
    ):
        self.calls += 1
        if self.error is not None:
            raise self.error
        on_progress(1.0)
        return type(
            "Result",
            (),
            {
                "segments": [
                    Segment(
                        0.0,
                        1.0,
                        "gpu text",
                        [Word(0.0, 0.5, "gpu"), Word(0.5, 1.0, " text")],
                    )
                ],
                "duration": 1.0,
                "language": "en",
            },
        )()


def _no_diarize(
    path,
    expected_speakers=0,
    threshold=0.5,
    on_progress=lambda fraction: None,
    should_cancel=lambda: False,
    log=lambda message: None,
):
    return []

def test_a_consenting_upload_is_stored_on_the_upload_and_job(
    config, add_user, dbconn
):
    add_user("student")
    tuned = _enable(config)
    with TestClient(create_app(tuned)) as client:
        _login(client)
        assert client.get("/api/overflow").json() == {"available": True}

        data = _wav(1)
        started = _start(client, allow_overflow=True)
        assert started.status_code == 201, started.text
        upload_id = started.json()["id"]
        row = dbconn.execute(
            "SELECT allow_overflow FROM uploads WHERE id = ?", (upload_id,)
        ).fetchone()
        assert row["allow_overflow"] == 1
        assert _put(client, upload_id, 0, data).status_code == 200
        done = _complete(client, upload_id, 1)
        assert done.status_code == 200, done.text
        job = dbconn.execute(
            "SELECT allow_overflow FROM jobs WHERE id = ?",
            (done.json()["job_id"],),
        ).fetchone()
        assert job["allow_overflow"] == 1

        plain = _start(client, allow_overflow=False)
        plain_id = plain.json()["id"]
        assert _put(client, plain_id, 0, data).status_code == 200
        plain_done = _complete(client, plain_id, 1)
        job = dbconn.execute(
            "SELECT allow_overflow FROM jobs WHERE id = ?",
            (plain_done.json()["job_id"],),
        ).fetchone()
        assert job["allow_overflow"] == 0

def test_a_consenting_link_is_stored_on_the_job(
    config, add_user, dbconn, monkeypatch
):
    from server import links as links_module

    add_user("student")
    tuned = _enable(config)

    def fetch(url, destination, *, max_bytes, **kwargs):
        body = _wav(1)
        Path(destination).write_bytes(body)
        return len(body)

    monkeypatch.setattr(links_module, "fetch_direct_link", fetch)
    with TestClient(create_app(tuned)) as client:
        _login(client)
        response = client.post(
            "/api/links",
            json={
                "url": "http://media.test/lecture.mp3",
                "title": "Linked",
                "model": "large-v3-turbo",
                "language": "auto",
                "allow_overflow": True,
            },
            headers=CSRF_HEADERS,
        )
        assert response.status_code == 201, response.text
        job_id = response.json()["job_id"]
        assert client.app.state.link_fetcher.wait(10)
        job = dbconn.execute(
            "SELECT allow_overflow FROM jobs WHERE id = ?", (job_id,)
        ).fetchone()
        assert job["allow_overflow"] == 1
        upload = dbconn.execute(
            "SELECT allow_overflow FROM uploads WHERE id ="
            " (SELECT upload_id FROM jobs WHERE id = ?)",
            (job_id,),
        ).fetchone()
        assert upload["allow_overflow"] == 1


def test_the_static_pages_never_mention_groq():
    root = Path(__file__).resolve().parents[2] / "server" / "web"
    for name in ("index.html", "record.html", "job.html"):
        assert "Groq" not in (root / name).read_text(encoding="utf-8")
    module = (root / "js" / "overflow-consent.js").read_text(
        encoding="utf-8"
    )
    assert "If the queue is long, I allow sending this audio to Groq" in module
    assert "/api/overflow" in module
    assert "allow_overflow" in (root / "js" / "jobs.js").read_text(
        encoding="utf-8"
    )
    assert "allow_overflow" in (root / "js" / "record.js").read_text(
        encoding="utf-8"
    )

def test_routing_maths_use_the_measured_rates():
    turbo = {"audio_seconds": 3600.0, "model": "large-v3-turbo"}
    large = {"audio_seconds": 3600.0, "model": "large-v3"}
    distil = {"audio_seconds": 3600.0, "model": "distil-large-v3"}
    assert queue.estimate_wait_minutes([turbo], 1) == pytest.approx(4.03)
    assert queue.estimate_wait_minutes([large], 1) == pytest.approx(9.37)
    assert queue.estimate_wait_minutes([distil], 1) == pytest.approx(3.55)
    assert queue.estimate_wait_minutes([turbo, large], 2) == pytest.approx(
        13.40
    )
    assert queue.estimate_wait_minutes([turbo], 0) == 0.0


def test_non_consenting_jobs_are_never_routed_to_overflow(config, dbconn):
    user_id = _user(dbconn)
    _job(dbconn, user_id, "a" * 32, seconds=36000.0)
    _job(dbconn, user_id, "b" * 32, seconds=36000.0)
    # The second job would wait over an hour, but neither job consented.
    assert (
        queue.claim_next_job(overflow=True, overflow_after_minutes=20) is None
    )
    claimed = queue.claim_next_job(overflow_after_minutes=20)
    assert claimed is not None and claimed["id"] == "a" * 32


def test_a_consenting_job_over_the_limit_is_claimed_by_overflow(config, dbconn):
    user_id = _user(dbconn)
    _job(dbconn, user_id, "a" * 32, seconds=3600.0)
    _job(
        dbconn,
        user_id,
        "b" * 32,
        seconds=3600.0,
        allow_overflow=True,
    )
    claimed = queue.claim_next_job(overflow=True, overflow_after_minutes=4)
    assert claimed is not None
    assert claimed["id"] == "b" * 32
    assert claimed["allow_overflow"] == 1


def test_the_gpu_skips_a_job_that_overflow_will_take(config, dbconn):
    user_id = _user(dbconn)
    _job(
        dbconn,
        user_id,
        "a" * 32,
        seconds=3600.0,
        allow_overflow=True,
    )
    _job(dbconn, user_id, "b" * 32, seconds=3600.0)
    # A negative limit makes the consenting front job a candidate, so the GPU
    # has to skip it and take the plain job behind it.
    first = queue.claim_next_job(overflow_after_minutes=-1)
    assert first["id"] == "b" * 32
    overflow_claimed = queue.claim_next_job(
        overflow=True, overflow_after_minutes=-1
    )
    assert overflow_claimed["id"] == "a" * 32


def test_overflow_does_not_run_below_the_threshold(config, dbconn):
    user_id = _user(dbconn)
    _job(dbconn, user_id, "a" * 32, seconds=60.0)
    _job(dbconn, user_id, "b" * 32, seconds=60.0, allow_overflow=True)
    # The consenting job waits behind one short job: about 0.07 minutes.
    assert (
        queue.claim_next_job(overflow=True, overflow_after_minutes=20) is None
    )
    claimed = queue.claim_next_job(overflow_after_minutes=20)
    assert claimed["id"] == "a" * 32

def _noise_wav(path: Path, seconds=6, rate=8000) -> Path:
    rng = np.random.default_rng(11)
    samples = (rng.standard_normal(int(rate * seconds)) * 8000).astype(np.int16)
    with av.open(str(path), "w", format="wav") as output:
        stream = output.add_stream("pcm_s16le", rate=rate, layout="mono")
        frame = av.AudioFrame.from_ndarray(
            samples.reshape(1, -1), format="s16", layout="mono"
        )
        frame.sample_rate = rate
        frame.pts = 0
        for packet in stream.encode(frame):
            output.mux(packet)
        for packet in stream.encode(None):
            output.mux(packet)
    return path


def test_stitching_offsets_and_drops_the_overlap():
    first = {
        "language": "English",
        "duration": 2.5,
        "segments": [
            {"start": 0.0, "end": 1.0, "text": "alpha"},
            {"start": 1.0, "end": 1.5, "text": "beta"},
            {"start": 1.5, "end": 2.5, "text": "overlap"},
        ],
        "words": [
            {"word": " alpha", "start": 0.0, "end": 0.5},
            {"word": " beta", "start": 1.0, "end": 1.5},
            {"word": " overlap", "start": 1.5, "end": 2.0},
        ],
    }
    second = {
        "language": "English",
        "duration": 1.0,
        "segments": [
            {"start": 0.0, "end": 1.0, "text": "overlap delta"}
        ],
        "words": [
            {"word": " overlap", "start": 0.0, "end": 0.5},
            {"word": " delta", "start": 0.5, "end": 1.0},
        ],
    }
    result = overflow.stitch(
        [
            (overflow.AudioPiece(Path("a"), 0.0, 1.5), first),
            (overflow.AudioPiece(Path("b"), 1.5, None), second),
        ]
    )
    assert [segment.text for segment in result.segments] == [
        "alpha",
        "beta",
        "overlap delta",
    ]
    assert result.segments[0].words[0].start == 0.0
    assert result.segments[-1].words[0].start == 1.5
    assert result.segments[-1].words[-1].start == 2.0
    assert result.duration == 2.5
    assert result.language == "en"

def test_split_keeps_every_piece_under_the_cap_and_offsets_it(tmp_path):
    source = _noise_wav(tmp_path / "noise.wav")
    encoded = tmp_path / "encoded.flac"
    overflow.reencode(source, encoded)
    with av.open(str(encoded)) as container:
        stream = container.streams.audio[0]
        assert stream.rate == overflow.SAMPLE_RATE
        assert stream.channels == 1

    cap = 100_000
    assert encoded.stat().st_size > cap
    pieces = overflow.split_file(encoded, tmp_path, cap)
    assert len(pieces) > 1
    assert all(piece.path.stat().st_size <= cap for piece in pieces)
    assert pieces[0].start == 0.0
    for before, after in zip(pieces, pieces[1:]):
        assert before.join == pytest.approx(after.start)
        assert after.start > before.start
    assert pieces[-1].join is None

    payload = _payloaded("part", duration=1.0)

    class Client:
        def transcribe(
            self, path, *, language=None, on_retry=None, should_cancel=None
        ):
            return payload

    result = overflow.transcribe(
        source,
        client=Client(),
        language="en",
        max_upload_bytes=cap,
        tmp_dir=tmp_path,
    )
    assert len(result.segments) == len(pieces)
    for segment, piece in zip(result.segments, pieces):
        assert segment.start == pytest.approx(piece.start)
        assert segment.text == "part"

def test_a_429_with_retry_after_is_retried_then_succeeds(tmp_path):
    audio = tmp_path / "piece.flac"
    audio.write_bytes(b"not really audio")
    seen = []

    def handler(request):
        seen.append(request)
        if len(seen) == 1:
            return httpx.Response(429, headers={"retry-after": "2"})
        return httpx.Response(200, json=_payloaded("answered"))

    delays = []
    client = GroqClient(
        FAKE_KEY,
        transport=httpx.MockTransport(handler),
        sleep=delays.append,
    )
    payload = client.transcribe(audio, language="en")
    assert payload["segments"][0]["text"] == "answered"
    assert delays == [2.0]
    assert len(seen) == 2
    assert seen[0].headers["authorization"] == f"Bearer {FAKE_KEY}"
    assert seen[0].url.path.endswith("/audio/transcriptions")


def test_a_persistent_5xx_raises_without_leaking_the_key(tmp_path):
    audio = tmp_path / "piece.flac"
    audio.write_bytes(b"not really audio")
    delays = []

    def handler(request):
        return httpx.Response(501)

    client = GroqClient(
        FAKE_KEY,
        transport=httpx.MockTransport(handler),
        sleep=delays.append,
    )
    with pytest.raises(GroqError) as caught:
        client.transcribe(audio)
    assert "HTTP 501" in str(caught.value)
    assert FAKE_KEY not in str(caught.value)
    assert len(delays) == 2

def test_overflow_off_never_calls_groq(config, dbconn):
    user_id = _user(dbconn)
    _uid, audio = _queued_media_job(
        config, dbconn, user_id, "a" * 32, allow_overflow=True
    )
    fake = FakeGroq()
    worker = Worker(
        config,
        transcriber=LocalTranscriber(),
        diarize=_no_diarize,
        groq_client=fake,
    )
    worker.run(once=True)
    assert fake.calls == []
    row = dbconn.execute(
        "SELECT * FROM jobs WHERE id = ?", ("a" * 32,)
    ).fetchone()
    assert row["state"] == "done"
    assert row["device_used"] == "cuda"
    assert GROQ_NOTE not in (row["message"] or "")
    assert not audio.exists()


def test_overflow_success_stores_the_note_and_deletes_the_audio(
    config, dbconn
):
    user_id = _user(dbconn)
    tuned = _enable(config)
    _uid, audio = _queued_media_job(
        config, dbconn, user_id, "b" * 32, allow_overflow=True
    )
    fake = FakeGroq(payload=_payloaded("hello", duration=1.0))
    worker = Worker(tuned, diarize=_no_diarize, groq_client=fake)
    worker.startup()

    job = queue.claim_next_job(overflow=True, overflow_after_minutes=-1)
    assert job is not None and job["id"] == "b" * 32
    item = worker._overflow_transcribe(job)
    assert item is not None
    assert item.device_used == "groq"
    assert item.notes == [GROQ_NOTE]

    worker._finish(item)

    row = dbconn.execute(
        "SELECT * FROM jobs WHERE id = ?", ("b" * 32,)
    ).fetchone()
    assert row["state"] == "done"
    assert row["device_used"] == "groq"
    assert GROQ_NOTE in row["message"]
    assert row["audio_deleted_at"] is not None
    assert not audio.exists()
    segments = db.get_segments(dbconn, user_id, "b" * 32)
    assert [segment["text"] for segment in segments] == ["hello"]
    assert fake.calls

def test_a_groq_failure_falls_back_to_the_gpu_queue(config, dbconn):
    user_id = _user(dbconn)
    tuned = _enable(config)
    _uid, audio = _queued_media_job(
        config, dbconn, user_id, "c" * 32, allow_overflow=True
    )
    failing = FakeGroq(error=GroqError("Groq returned HTTP 503"))
    worker = Worker(
        tuned,
        transcriber=LocalTranscriber(),
        diarize=_no_diarize,
        groq_client=failing,
    )
    worker.startup()
    job = queue.claim_next_job(overflow=True, overflow_after_minutes=-1)
    assert job is not None and job["id"] == "c" * 32

    assert worker._overflow_transcribe(job) is None

    row = dbconn.execute(
        "SELECT * FROM jobs WHERE id = ?", ("c" * 32,)
    ).fetchone()
    assert row["state"] == "queued"
    assert row["allow_overflow"] == 0
    assert row["overflow_attempted"] == 1
    assert row["message"] == GROQ_FALLBACK_MESSAGE
    assert audio.exists()

    worker.run(once=True)

    row = dbconn.execute(
        "SELECT * FROM jobs WHERE id = ?", ("c" * 32,)
    ).fetchone()
    assert row["state"] == "done"
    assert row["device_used"] == "cuda"
    assert GROQ_FALLBACK_MESSAGE in row["message"]
    assert not audio.exists()


def test_a_total_failure_still_deletes_the_audio(config, dbconn):
    user_id = _user(dbconn)
    tuned = _enable(config)
    _uid, audio = _queued_media_job(
        config, dbconn, user_id, "d" * 32, allow_overflow=True
    )
    worker = Worker(
        tuned,
        transcriber=LocalTranscriber(error=RuntimeError("the GPU fell over")),
        diarize=_no_diarize,
        groq_client=FakeGroq(error=GroqError("Groq returned HTTP 500")),
    )
    worker.startup()
    job = queue.claim_next_job(overflow=True, overflow_after_minutes=-1)
    assert worker._overflow_transcribe(job) is None

    worker.run(once=True)

    row = dbconn.execute(
        "SELECT * FROM jobs WHERE id = ?", ("d" * 32,)
    ).fetchone()
    assert row["state"] == "failed"
    assert GROQ_FALLBACK_MESSAGE in row["message"]
    assert row["audio_deleted_at"] is not None
    assert not audio.exists()

def test_the_key_never_appears_in_logs_responses_or_job_messages(
    config, add_user, dbconn, caplog
):
    tuned = _enable(config)
    user_id = add_user("student")
    _uid, _audio = _queued_media_job(
        config, dbconn, user_id, "e" * 32, allow_overflow=True
    )
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        app = create_app(tuned)
        worker = Worker(
            tuned,
            transcriber=LocalTranscriber(),
            diarize=_no_diarize,
            groq_client=FakeGroq(
                error=GroqError("Groq returned HTTP 500")
            ),
        )
        worker.startup()
        job = queue.claim_next_job(
            overflow=True, overflow_after_minutes=-1
        )
        assert job is not None
        worker._overflow_transcribe(job)
    assert FAKE_KEY not in caplog.text

    with TestClient(app) as client:
        _login(client)
        for path in (
            "/api/overflow",
            "/api/jobs",
            f"/api/jobs/{'e' * 32}",
        ):
            response = client.get(path)
            assert response.status_code == 200, path
            assert FAKE_KEY not in response.text, path

    row = dbconn.execute(
        "SELECT message FROM jobs WHERE id = ?", ("e" * 32,)
    ).fetchone()
    assert FAKE_KEY not in (row["message"] or "")
    assert GROQ_FALLBACK_MESSAGE in row["message"]

def test_a_queued_link_job_counts_towards_the_wait(
    config, add_user, dbconn, monkeypatch
):
    from server import links as links_module

    add_user("student")
    tuned = replace(_enable(config), overflow_wait_minutes=0.05)

    def fetch(url, destination, *, max_bytes, **kwargs):
        body = _wav(60)
        Path(destination).write_bytes(body)
        return len(body)

    monkeypatch.setattr(links_module, "fetch_direct_link", fetch)
    with TestClient(create_app(tuned)) as client:
        _login(client)
        response = client.post(
            "/api/links",
            json={
                "url": "http://media.test/lecture.wav",
                "title": "Linked",
                "model": "large-v3-turbo",
                "language": "auto",
                "allow_overflow": False,
            },
            headers=CSRF_HEADERS,
        )
        assert response.status_code == 201, response.text
        ahead_id = response.json()["job_id"]
        assert client.app.state.link_fetcher.wait(10)
        row = dbconn.execute(
            "SELECT * FROM jobs WHERE id = ?", (ahead_id,)
        ).fetchone()
        assert row["state"] == "queued"
        assert row["audio_seconds"] == pytest.approx(60.0, abs=0.5)

        _job(
            dbconn,
            row["user_id"],
            "f" * 32,
            seconds=60.0,
            allow_overflow=True,
        )
        queued = [
            dict(item)
            for item in dbconn.execute(
                "SELECT * FROM jobs WHERE state = 'queued'"
                " ORDER BY created_at, rowid"
            ).fetchall()
        ]
        assert len(queued) == 2
        assert queue.estimate_wait_minutes(queued, 1) > 0.05
        claimed = queue.claim_next_job(
            overflow=True, overflow_after_minutes=0.05
        )
        assert claimed is not None and claimed["id"] == "f" * 32
def test_an_enabled_run_once_carries_the_candidate_through_overflow(
    config, dbconn, caplog
):
    user_id = _user(dbconn)
    tuned = replace(_enable(config), overflow_wait_minutes=1.0)
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=_payloaded("from groq", duration=1.0))

    client = GroqClient(
        FAKE_KEY,
        transport=httpx.MockTransport(handler),
        sleep=lambda seconds: None,
    )
    _uid1, ahead1 = _queued_media_job(
        config, dbconn, user_id, "a" * 32, allow_overflow=False
    )
    _uid2, middle = _queued_media_job(
        config, dbconn, user_id, "b" * 32, allow_overflow=False
    )
    _uid3, candidate = _queued_media_job(
        config, dbconn, user_id, "c" * 32, allow_overflow=True
    )
    worker = Worker(
        tuned,
        transcriber=LocalTranscriber(),
        diarize=_no_diarize,
        groq_client=client,
    )
    assert worker.run(once=True) == 0

    rows = {
        row["id"]: dict(row)
        for row in dbconn.execute(
            "SELECT * FROM jobs WHERE id IN (?, ?, ?)",
            ("a" * 32, "b" * 32, "c" * 32),
        ).fetchall()
    }
    assert rows["c" * 32]["state"] == "done"
    assert rows["c" * 32]["device_used"] == "groq"
    assert GROQ_NOTE in rows["c" * 32]["message"]
    assert rows["a" * 32]["state"] == "done"
    assert rows["a" * 32]["device_used"] == "cuda"
    assert rows["b" * 32]["state"] == "queued"
    assert middle.exists()
    assert seen
    assert seen[0].headers["authorization"] == f"Bearer {FAKE_KEY}"
    assert not candidate.exists()
    assert not ahead1.exists()
    assert FAKE_KEY not in caplog.text
def test_an_enabled_5xx_run_falls_back_to_the_gpu(config, dbconn):
    user_id = _user(dbconn)
    tuned = replace(_enable(config), overflow_wait_minutes=1.0)
    attempts = []

    def handler(request):
        attempts.append(request)
        return httpx.Response(503)

    client = GroqClient(
        FAKE_KEY,
        transport=httpx.MockTransport(handler),
        sleep=lambda seconds: None,
        max_attempts=2,
    )
    _queued_media_job(config, dbconn, user_id, "a" * 32, allow_overflow=False)
    _queued_media_job(config, dbconn, user_id, "b" * 32, allow_overflow=False)
    _uid, candidate = _queued_media_job(
        config, dbconn, user_id, "c" * 32, allow_overflow=True
    )
    worker = Worker(
        tuned,
        transcriber=LocalTranscriber(),
        diarize=_no_diarize,
        groq_client=client,
    )
    assert worker.run(once=True) == 0

    row = dbconn.execute(
        "SELECT * FROM jobs WHERE id = ?", ("c" * 32,)
    ).fetchone()
    assert row["state"] == "queued"
    assert row["allow_overflow"] == 0
    assert row["overflow_attempted"] == 1
    assert row["message"] == GROQ_FALLBACK_MESSAGE
    assert len(attempts) == 2
    assert candidate.exists()
    offline = GroqClient(
        FAKE_KEY,
        transport=httpx.MockTransport(
            lambda request: pytest.fail("Groq must not be called again")
        ),
    )
    for _ in range(2):
        worker = Worker(
            tuned,
            transcriber=LocalTranscriber(),
            diarize=_no_diarize,
            groq_client=offline,
        )
        assert worker.run(once=True) == 0

    row = dbconn.execute(
        "SELECT * FROM jobs WHERE id = ?", ("c" * 32,)
    ).fetchone()
    assert row["state"] == "done"
    assert row["device_used"] == "cuda"
    assert GROQ_FALLBACK_MESSAGE in row["message"]
    assert not candidate.exists()
def test_startup_sweeps_crash_leftover_overflow_temps(config, dbconn):
    tmp = config.tmp_dir
    tmp.mkdir(parents=True, exist_ok=True)
    leftover = tmp / f"{overflow.TEMP_PREFIX}sweep-test"
    (leftover / "nested").mkdir(parents=True, exist_ok=True)
    (leftover / "audio.flac").write_bytes(b"leftover")
    (leftover / "nested" / "part-000.flac").write_bytes(b"piece")
    keep = tmp / "not-an-overflow-folder"
    keep.mkdir(parents=True, exist_ok=True)
    try:
        Worker(config).startup()
        assert not leftover.exists()
        assert keep.is_dir()
    finally:
        shutil.rmtree(leftover, ignore_errors=True)
        shutil.rmtree(keep, ignore_errors=True)


def test_a_segment_only_payload_keeps_the_complete_word():
    first = {
        "language": "en",
        "duration": 2.5,
        "segments": [
            {"start": 0.0, "end": 1.0, "text": "alpha"},
            {"start": 1.5, "end": 2.5, "text": "straddles"},
        ],
    }
    second = {
        "language": "en",
        "duration": 1.0,
        "segments": [
            {"start": 0.0, "end": 1.0, "text": "straddles delta"},
        ],
    }
    result = overflow.stitch(
        [
            (overflow.AudioPiece(Path("a"), 0.0, 2.0), first),
            (overflow.AudioPiece(Path("b"), 2.0, None), second),
        ]
    )
    assert [segment.text for segment in result.segments] == [
        "alpha",
        "straddles",
        "delta",
    ]
def test_a_word_crossing_the_join_is_not_duplicated():
    first = {
        "language": "en",
        "duration": 2.0,
        "segments": [{"start": 1.0, "end": 1.8, "text": "straddle"}],
        "words": [{"word": " straddle", "start": 1.0, "end": 1.8}],
    }
    second = {
        "language": "en",
        "duration": 0.5,
        "segments": [{"start": 0.0, "end": 0.3, "text": "ddle"}],
        "words": [{"word": " ddle", "start": 0.0, "end": 0.3}],
    }
    result = overflow.stitch(
        [
            (overflow.AudioPiece(Path("a"), 0.0, 1.5), first),
            (overflow.AudioPiece(Path("b"), 1.5, None), second),
        ]
    )
    assert [segment.text for segment in result.segments] == ["straddle"]


def test_a_fragment_and_new_word_after_the_join_keep_the_new_word():
    first = {
        "language": "en",
        "duration": 2.0,
        "segments": [{"start": 1.0, "end": 1.8, "text": "straddle"}],
        "words": [{"word": " straddle", "start": 1.0, "end": 1.8}],
    }
    second = {
        "language": "en",
        "duration": 1.0,
        "segments": [{"start": 0.0, "end": 0.8, "text": "ddle delta"}],
        "words": [
            {"word": " ddle", "start": 0.0, "end": 0.3},
            {"word": " delta", "start": 0.3, "end": 0.8},
        ],
    }
    result = overflow.stitch(
        [
            (overflow.AudioPiece(Path("a"), 0.0, 1.5), first),
            (overflow.AudioPiece(Path("b"), 1.5, None), second),
        ]
    )
    assert [segment.text for segment in result.segments] == [
        "straddle",
        "delta",
    ]


def test_a_malformed_200_payload_is_an_error(tmp_path):
    audio = tmp_path / "piece.flac"
    audio.write_bytes(b"not really audio")
    client = GroqClient(
        FAKE_KEY,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"unexpected": 1})
        ),
        sleep=lambda seconds: None,
    )
    with pytest.raises(GroqError) as caught:
        client.transcribe(audio)
    assert "malformed" in str(caught.value)
    assert FAKE_KEY not in str(caught.value)

    silent = GroqClient(
        FAKE_KEY,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"segments": []})
        ),
        sleep=lambda seconds: None,
    )
    assert silent.transcribe(audio) == {"segments": []}


def test_retry_after_accepts_an_http_date(tmp_path):
    audio = tmp_path / "piece.flac"
    audio.write_bytes(b"not really audio")
    future = format_datetime(
        datetime.now(timezone.utc) + timedelta(seconds=10), usegmt=True
    )
    seen = []

    def handler(request):
        seen.append(request)
        if len(seen) == 1:
            return httpx.Response(429, headers={"retry-after": future})
        return httpx.Response(200, json=_payloaded("late"))

    delays = []
    client = GroqClient(
        FAKE_KEY,
        transport=httpx.MockTransport(handler),
        sleep=delays.append,
    )
    assert client.transcribe(audio)["segments"][0]["text"] == "late"
    assert len(seen) == 2
    assert 1.0 < delays[0] <= 10.0
def test_read_api_key_survives_bad_bytes_and_empty_lines(tmp_path):
    (tmp_path / "secrets.env").write_bytes(b"GROQ_API_KEY=\xff\xfe\n")
    assert overflow.read_api_key(tmp_path) is None

    (tmp_path / "secrets.env").write_text(
        "GROQ_API_KEY=\nGROQ_API_KEY=good-key\n", encoding="utf-8"
    )
    assert overflow.read_api_key(tmp_path) == "good-key"


def test_reencode_keeps_the_final_samples(tmp_path):
    source = _noise_wav(tmp_path / "short.wav", seconds=0.25, rate=8000)
    encoded = tmp_path / "short.flac"
    overflow.reencode(source, encoded)
    count = 0
    with av.open(str(encoded)) as container:
        for frame in container.decode(audio=0):
            count += frame.samples
    assert count == pytest.approx(4000, rel=0.1)


def test_an_unknown_provider_with_a_key_stays_off(
    config, dbconn, caplog
):
    tuned = replace(_enable(config), overflow_provider="other")
    assert overflow.available(tuned) is False
    fake = FakeGroq()
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        worker = Worker(tuned, groq_client=fake)
        worker.startup()
    assert worker._overflow_active is False
    assert fake.calls == []
    assert "not supported" in caplog.text