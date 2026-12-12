"""Acceptance tests: the GPU worker, transcript and downloads (brief 05).

The tests that run real transcription need the reference GPU and are skipped
unless ``MYNA_ACCEPT_GPU=1``. The 95-minute lecture is skipped unless
``MYNA_ACCEPT_FULL=1`` as well; the planner, not QA, runs that one.
"""
from __future__ import annotations

import json
import os
import re
import time

import httpx
import pytest

from .conftest import (
    CSRF_HEADER,
    queued_upload,
    repo_root,
    run_worker,
    upload_media,
    wait_for_job_state,
    wav_bytes,
    worker_log_text,
    worker_process,
)

GPU = os.environ.get("MYNA_ACCEPT_GPU") == "1"
FULL = os.environ.get("MYNA_ACCEPT_FULL") == "1"
SPEAKER_LABEL = re.compile(r"^(?:Speaker \d+|Other speakers|Misc)$")
DOWNLOAD_FORMATS = {
    "txt": "text/plain",
    "srt": "application/x-subrip",
    "vtt": "text/vtt",
}
FULL_AUDIO_SECONDS = 5711.85
SHORT_AUDIO_SECONDS = 300.0


@pytest.fixture(scope="module")
def transcript_run(worker_server, five_minute_clip):
    """One real five-minute job, transcribed once and shared by the tests."""
    if not GPU:
        pytest.skip("real transcription needs MYNA_ACCEPT_GPU=1")
    client = worker_server.new_client("worker")
    client.timeout = httpx.Timeout(300)
    upload_id, job_id = upload_media(
        client, five_minute_clip, title="AIfBT 5 min"
    )
    audio = worker_server.audio_path(upload_id)
    assert audio.is_file(), "the server should have assembled the audio"
    result = run_worker(worker_server, timeout=900)
    log = worker_log_text(worker_server)
    assert result.returncode == 0, (
        f"worker exited {result.returncode}\n"
        f"{result.stdout[-4000:]}\n{result.stderr[-4000:]}\n{log[-4000:]}"
    )
    response = client.get(f"/api/jobs/{job_id}")
    assert response.status_code == 200, response.text
    run = {
        "server": worker_server,
        "client": client,
        "upload_id": upload_id,
        "job_id": job_id,
        "job": response.json(),
        "worker_output": result.stdout + result.stderr + log,
    }
    try:
        yield run
    finally:
        client.close()


def test_a_real_transcription_finishes_on_the_gpu_and_deletes_the_audio(
    transcript_run,
):
    job = transcript_run["job"]
    assert job["state"] == "done", job
    assert job["progress"] == 1.0
    assert job["finished_at"]
    assert job["audio_seconds"] == pytest.approx(
        SHORT_AUDIO_SECONDS, abs=5.0
    )
    assert job["language"] == "en"
    assert job["message"] is None, job["message"]
    assert "on CUDA" in transcript_run["worker_output"]
    assert "ran on CPU" not in transcript_run["worker_output"]
    server = transcript_run["server"]
    assert not server.audio_path(transcript_run["upload_id"]).exists()
    assert server.incoming_names() == set()
    response = transcript_run["client"].post(
        f"/api/jobs/{transcript_run['job_id']}/cancel"
    )
    assert response.status_code == 409


def test_transcript_shows_timed_segments_with_speakers_but_no_words(
    transcript_run,
):
    job_id = transcript_run["job_id"]
    response = transcript_run["client"].get(
        f"/api/jobs/{job_id}/transcript"
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"job", "segments"}
    assert body["job"]["id"] == job_id
    assert body["job"]["state"] == "done"
    segments = body["segments"]
    assert len(segments) >= 20
    previous = -1.0
    for segment in segments:
        assert set(segment) == {"start", "end", "text", "speaker"}
        assert isinstance(segment["start"], float)
        assert isinstance(segment["end"], float)
        assert 0 <= segment["start"] <= segment["end"] <= 305
        assert segment["start"] >= previous - 0.001
        previous = segment["start"]
        assert segment["text"].strip()
    assert segments[-1]["end"] >= 290, segments[-1]
    labels = {segment["speaker"] for segment in segments if segment["speaker"]}
    assert labels, "a real lecture clip should get speaker labels"
    assert len(labels) <= 10
    assert all(SPEAKER_LABEL.match(label) for label in labels)


def test_all_three_downloads_are_attachments_with_safe_filenames(
    transcript_run,
):
    client = transcript_run["client"]
    job_id = transcript_run["job_id"]
    segments = client.get(f"/api/jobs/{job_id}/transcript").json()["segments"]
    first = segments[0]["text"].strip()
    token = max(first.split(), key=len)
    bodies = {}
    for fmt, media_type in DOWNLOAD_FORMATS.items():
        response = client.get(f"/api/jobs/{job_id}/download.{fmt}")
        assert response.status_code == 200, (fmt, response.text)
        assert response.headers["content-type"].startswith(media_type)
        disposition = response.headers["content-disposition"]
        assert disposition.startswith('attachment; filename="')
        filename = disposition.split("filename=", 1)[1].strip().strip('"')
        assert filename == f"AIfBT 5 min.{fmt}"
        assert filename.isascii()
        for character in '/\\:*?"<>|':
            assert character not in filename
        body = response.text
        assert body.strip()
        assert token in body
        bodies[fmt] = body
    assert "-->" not in bodies["txt"]
    assert bodies["srt"].lstrip().startswith("1\n")
    assert re.search(
        r"(?m)^\d{2}:\d{2}:\d{2},\d{3} --> \d{2}:\d{2}:\d{2},\d{3}$",
        bodies["srt"],
    )
    assert bodies["vtt"].startswith("WEBVTT")
    assert re.search(
        r"(?m)^\d{2}:\d{2}:\d{2}\.\d{3} --> \d{2}:\d{2}:\d{2}\.\d{3}$",
        bodies["vtt"],
    )


def test_the_incoming_folder_is_empty_after_the_real_run(transcript_run):
    server = transcript_run["server"]
    assert server.incoming_names() == set()
    assert not server.audio_path(transcript_run["upload_id"]).exists()


def test_a_job_whose_audio_vanished_fails_and_leaves_nothing(
    worker_server, five_minute_clip
):
    client = worker_server.new_client("lost")
    upload_id, job_id = upload_media(
        client, five_minute_clip, title="lost audio"
    )
    audio = worker_server.audio_path(upload_id)
    assert audio.is_file()
    audio.unlink()
    result = run_worker(worker_server, timeout=180)
    assert result.returncode == 0, result.stdout + result.stderr
    job = client.get(f"/api/jobs/{job_id}").json()
    assert job["state"] == "failed"
    assert "audio file is missing" in (job["message"] or "")
    assert not audio.exists()
    assert worker_server.incoming_names() == set()
    transcript = client.get(f"/api/jobs/{job_id}/transcript")
    assert transcript.status_code == 200
    assert transcript.json()["segments"] == []
    for fmt in DOWNLOAD_FORMATS:
        response = client.get(f"/api/jobs/{job_id}/download.{fmt}")
        assert response.status_code == 200


def test_a_failed_transcription_says_why_and_deletes_the_audio(
    worker_server, five_minute_clip
):
    if not GPU:
        pytest.skip("real transcription needs MYNA_ACCEPT_GPU=1")
    client = worker_server.new_client("corrupt")
    client.timeout = httpx.Timeout(300)
    upload_id, job_id = upload_media(
        client, five_minute_clip, title="corrupt audio"
    )
    audio = worker_server.audio_path(upload_id)
    assert audio.is_file()
    audio.write_bytes(b"this is not the recording that was uploaded")
    result = run_worker(worker_server, timeout=600)
    assert result.returncode == 0, result.stdout + result.stderr
    job = client.get(f"/api/jobs/{job_id}").json()
    assert job["state"] == "failed"
    assert "transcription failed" in (job["message"] or "").lower()
    assert job["finished_at"]
    assert not audio.exists()
    assert worker_server.incoming_names() == set()


def test_a_running_job_can_be_cancelled_and_loses_its_audio(
    worker_server, five_minute_clip
):
    if not GPU:
        pytest.skip("real transcription needs MYNA_ACCEPT_GPU=1")
    client = worker_server.new_client("cancel")
    client.timeout = httpx.Timeout(300)
    upload_id, job_id = upload_media(
        client, five_minute_clip, title="cancel me"
    )
    audio = worker_server.audio_path(upload_id)
    assert audio.is_file()
    with worker_process(worker_server) as process:
        wait_for_job_state(client, job_id, {"running"}, timeout=180)
        response = client.post(f"/api/jobs/{job_id}/cancel")
        assert response.status_code == 200, response.text
        assert response.json() == {"ok": True, "state": "cancel_requested"}
        assert process.wait(timeout=600) == 0
    job = client.get(f"/api/jobs/{job_id}").json()
    assert job["state"] == "cancelled", job
    assert job["finished_at"]
    assert not audio.exists()
    assert worker_server.incoming_names() == set()
    response = client.get(f"/api/jobs/{job_id}/transcript")
    assert response.status_code == 200
    assert response.json()["segments"] == []


def test_transcript_and_downloads_are_scoped_to_their_owner(default_server):
    alice = default_server.new_client("alice")
    bob = default_server.new_client("bob")
    anon = default_server.anon_client()
    try:
        upload_id, job_id = queued_upload(
            bob,
            wav_bytes(0.2),
            title='Café — Lecture 1/2?: "quoted"',
        )
        paths = [f"/api/jobs/{job_id}/transcript"] + [
            f"/api/jobs/{job_id}/download.{fmt}" for fmt in DOWNLOAD_FORMATS
        ]
        for path in paths:
            response = alice.get(path)
            assert response.status_code == 404, (
                path, response.status_code, response.text
            )
            response = anon.get(path)
            assert response.status_code == 401, (
                path, response.status_code, response.text
            )
        transcript = bob.get(f"/api/jobs/{job_id}/transcript")
        assert transcript.status_code == 200, transcript.text
        assert transcript.json()["segments"] == []
        for fmt in DOWNLOAD_FORMATS:
            response = bob.get(f"/api/jobs/{job_id}/download.{fmt}")
            assert response.status_code == 200, response.text
            disposition = response.headers["content-disposition"]
            assert disposition.startswith('attachment; filename="')
            filename = disposition.split("filename=", 1)[1].strip().strip('"')
            assert filename.endswith(f".{fmt}")
            assert filename.startswith("Cafe")
            assert filename.isascii()
            for character in '/\\:*?"<>|':
                assert character not in filename
        response = bob.get(f"/api/jobs/{job_id}/download.pdf")
        assert response.status_code == 404
        response = bob.get(f"/api/jobs/{job_id}/download.")
        assert response.status_code in (404, 405)
    finally:
        alice.close()
        bob.close()
        anon.close()


def test_cancel_requires_the_csrf_header_and_authentication(default_server):
    client = default_server.new_client("csrf")
    anon = default_server.anon_client()
    try:
        _, job_id = queued_upload(client, wav_bytes(0.2))
        response = client.post(
            f"/api/jobs/{job_id}/cancel", headers={CSRF_HEADER: "0"}
        )
        assert response.status_code == 403, response.text
        assert client.get(f"/api/jobs/{job_id}").json()["state"] == "queued"
        response = anon.post(f"/api/jobs/{job_id}/cancel")
        assert response.status_code == 401, response.text
        response = client.post(f"/api/jobs/{job_id}/cancel")
        assert response.status_code == 200, response.text
    finally:
        client.close()
        anon.close()


def test_transcript_and_downloads_refuse_unknown_job_ids(default_server):
    client = default_server.new_client("ids")
    try:
        for job_id in (
            "does-not-exist",
            "..",
            "C:",
            "a" * 65,
            "%2e%2e",
            "x" * 64 + "!",
        ):
            paths = [f"/api/jobs/{job_id}/transcript"] + [
                f"/api/jobs/{job_id}/download.{fmt}"
                for fmt in DOWNLOAD_FORMATS
            ]
            for path in paths:
                response = client.get(path)
                assert response.status_code in (404, 405), (
                    path, response.status_code
                )
    finally:
        client.close()


@pytest.mark.skipif(
    not (FULL and GPU),
    reason="the full lecture needs MYNA_ACCEPT_FULL=1 (and MYNA_ACCEPT_GPU=1)",
)


def test_the_full_lecture_run_matches_the_measured_limits(worker_server):
    source = repo_root() / "audio_samples" / "AIfBT.mp3"
    if not source.is_file():
        pytest.skip("audio_samples/AIfBT.mp3 is not available")
    client = worker_server.new_client("full")
    client.timeout = httpx.Timeout(1800)
    upload_id, job_id = upload_media(client, source, title="AIfBT")
    assert worker_server.audio_path(upload_id).is_file()
    started = time.monotonic()
    result = run_worker(worker_server, timeout=2400)
    wall_seconds = time.monotonic() - started
    log = worker_log_text(worker_server)
    assert result.returncode == 0, (
        f"worker exited {result.returncode}\n"
        f"{result.stdout[-4000:]}\n{result.stderr[-4000:]}\n{log[-4000:]}"
    )
    job = client.get(f"/api/jobs/{job_id}").json()
    assert job["state"] == "done", job
    assert job["progress"] == 1.0
    assert job["audio_seconds"] == pytest.approx(
        FULL_AUDIO_SECONDS, abs=15.0
    )
    assert job["message"] is None, job["message"]
    assert "on CUDA" in log
    assert "ran on CPU" not in log
    transcript = client.get(f"/api/jobs/{job_id}/transcript").json()
    segments = transcript["segments"]
    assert len(segments) >= 1600
    assert segments[-1]["end"] >= 5600, segments[-1]
    speaking = {}
    for segment in segments:
        label = segment["speaker"]
        speaking[label] = speaking.get(label, 0.0) + (
            segment["end"] - segment["start"]
        )
    total = sum(speaking.values())
    assert total > 0
    labels = [label for label in speaking if label]
    assert labels, "the full run should have speaker labels"
    assert len(labels) <= 10
    assert all(SPEAKER_LABEL.match(label) for label in labels)
    top_share = max(speaking.values()) / total
    assert top_share >= 0.85
    for fmt, media_type in DOWNLOAD_FORMATS.items():
        response = client.get(f"/api/jobs/{job_id}/download.{fmt}")
        assert response.status_code == 200, (fmt, response.text)
        assert response.headers["content-type"].startswith(media_type)
        assert response.text.strip()
    assert worker_server.incoming_names() == set()
    scratch = repo_root() / "data" / "tmp" / "qa" / "full-run-05.json"
    scratch.parent.mkdir(parents=True, exist_ok=True)
    scratch.write_text(
        json.dumps(
            {
                "wall_seconds": round(wall_seconds, 1),
                "segments": len(segments),
                "labels": sorted(labels),
                "top_share": round(top_share, 4),
                "audio_seconds": job["audio_seconds"],
                "upload_id": upload_id,
                "job_id": job_id,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
