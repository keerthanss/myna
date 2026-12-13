"""Acceptance tests: the whole student flow the pages drive (brief 06).

Sign in, the page's chunked upload, the queue, the real GPU worker, the
transcript, search across two transcripts, the three downloads, a personal
token and deletion. Everything that reads a transcript needs
``MYNA_ACCEPT_GPU=1``; without it the module skips.
"""
from __future__ import annotations

import hashlib
import os
import re

import httpx
import pytest

from .conftest import (
    Server,
    run_worker,
    wait_for_job_state,
    worker_log_text,
    worker_process,
)

GPU = os.environ.get("MYNA_ACCEPT_GPU") == "1"
PAGE_CHUNK_LIMIT = 4 * 1024 * 1024
SPEAKER = re.compile(r"^(?:Speaker \d+|Other speakers|Misc)$")
WORD = re.compile(r"[A-Za-z]{5,}")
FORMATS = {
    "txt": "text/plain",
    "srt": "application/x-subrip",
    "vtt": "text/vtt",
}
@pytest.fixture(scope="module")
def web_server():
    server = Server(
        "web",
        {
            "max_chunk_bytes": 1_000_000,
            "max_file_bytes": 8_000_000,
            "max_chunks": 20,
            "max_duration_seconds": 360,
        },
    )
    server.start()
    try:
        yield server
    finally:
        server.stop()


def page_upload(client, path, title):
    data = path.read_bytes()
    response = client.post(
        "/api/uploads",
        json={
            "source": "file",
            "title": title,
            "model": "large-v3-turbo",
            "language": "auto",
            "expected_speakers": 0,
        },
    )
    assert response.status_code == 201, response.text
    info = response.json()
    chunk_size = min(info["max_chunk_bytes"], PAGE_CHUNK_LIMIT)
    total = -(-len(data) // chunk_size)
    assert total >= 2
    for index in range(total):
        piece = data[index * chunk_size:(index + 1) * chunk_size]
        digest = hashlib.sha256(piece).hexdigest()
        put = client.put(
            f"/api/uploads/{info['id']}/chunks/{index}",
            content=piece,
            headers={
                "X-Chunk-SHA256": digest,
                "Content-Type": "application/octet-stream",
            },
        )
        assert put.status_code == 200, (index, put.text)
    done = client.post(
        f"/api/uploads/{info['id']}/complete", json={"chunks": total}
    )
    assert done.status_code == 200, done.text
    return info["id"], done.json()["job_id"]
@pytest.fixture(scope="module")
def student(web_server, five_minute_clip):
    if not GPU:
        pytest.skip("real transcription needs MYNA_ACCEPT_GPU=1")
    client = web_server.new_client("student")
    client.timeout = httpx.Timeout(600)
    jobs = []
    try:
        for title in ("Biology lecture", "Biology lecture again"):
            upload_id, job_id = page_upload(
                client, five_minute_clip, title
            )
            audio = web_server.audio_path(upload_id)
            assert audio.is_file(), "the server should have assembled audio"
            result = run_worker(web_server, timeout=900)
            log = worker_log_text(web_server)
            assert result.returncode == 0, (
                f"worker exited {result.returncode}\n"
                f"{result.stdout[-4000:]}\n{result.stderr[-4000:]}"
                f"\n{log[-4000:]}"
            )
            job = wait_for_job_state(
                client, job_id, {"done", "failed"}
            )
            assert job["state"] == "done", (job, log[-2000:])
            jobs.append(
                {"upload_id": upload_id, "job_id": job_id, "title": title}
            )
        yield {"server": web_server, "client": client, "jobs": jobs}
    finally:
        client.close()

def test_the_page_upload_flow_produces_two_finished_transcripts(student):
    server = student["server"]
    client = student["client"]
    for entry in student["jobs"]:
        job = client.get(f"/api/jobs/{entry['job_id']}").json()
        assert job["state"] == "done"
        assert job["progress"] == 1.0
        assert job["title"] == entry["title"]
        assert job["language"] == "en"
        assert job["audio_seconds"] == pytest.approx(300.0, abs=5.0)
        assert job["finished_at"]
        assert job["message"] is None
        assert not server.audio_path(entry["upload_id"]).exists()
        assert server.files_for(entry["upload_id"]) == []
    listed = client.get("/api/jobs").json()["jobs"]
    ids = [job["id"] for job in listed]
    assert ids[0] == student["jobs"][1]["job_id"]
    assert ids[1] == student["jobs"][0]["job_id"]
    log = worker_log_text(server)
    assert "on CUDA" in log
    assert "ran on CPU" not in log
def test_transcript_data_matches_the_page_contract(student):
    client = student["client"]
    for entry in student["jobs"]:
        response = client.get(
            f"/api/jobs/{entry['job_id']}/transcript"
        )
        assert response.status_code == 200
        assert response.headers["content-type"].startswith(
            "application/json"
        )
        body = response.json()
        assert set(body) == {"job", "segments"}
        assert body["job"]["id"] == entry["job_id"]
        assert body["job"]["title"] == entry["title"]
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
            if segment["speaker"]:
                assert SPEAKER.match(segment["speaker"]), segment
        assert segments[-1]["end"] >= 290
        page = client.get(f"/jobs/{entry['job_id']}")
        assert page.status_code == 200
        assert page.headers["content-type"].startswith("text/html")
        assert entry["title"] not in page.text
def shared_word(client, job_ids):
    segments = client.get(
        f"/api/jobs/{job_ids[0]}/transcript"
    ).json()["segments"]
    counts = {}
    for segment in segments:
        for word in set(WORD.findall(segment["text"])):
            counts[word.lower()] = counts.get(word.lower(), 0) + 1
    for word, _ in sorted(counts.items(), key=lambda item: -item[1])[:20]:
        data = client.get(
            "/api/search", params={"q": word, "limit": 100}
        ).json()
        found = {result["job_id"] for result in data["results"]}
        if set(job_ids) <= found and len(data["results"]) >= 3:
            return word, data["results"]
    pytest.fail("no shared word was found in both transcripts")
def test_search_finds_matches_in_both_transcripts_at_exact_starts(student):
    client = student["client"]
    job_ids = [entry["job_id"] for entry in student["jobs"]]
    word, results = shared_word(client, job_ids)
    assert {result["job_id"] for result in results} >= set(job_ids)
    titles = {
        entry["job_id"]: entry["title"] for entry in student["jobs"]
    }
    starts = {}
    texts = {}
    for entry in student["jobs"]:
        segments = client.get(
            f"/api/jobs/{entry['job_id']}/transcript"
        ).json()["segments"]
        starts[entry["job_id"]] = {segment["start"] for segment in segments}
        texts[entry["job_id"]] = {segment["text"] for segment in segments}
    for result in results:
        assert set(result) == {
            "job_id", "title", "idx", "start", "end", "text", "speaker",
        }
        assert result["job_id"] in job_ids
        assert result["title"] == titles[result["job_id"]]
        assert isinstance(result["start"], float)
        assert result["start"] in starts[result["job_id"]]
        assert result["text"] in texts[result["job_id"]]
        assert word in result["text"].lower()
    one = client.get(
        "/api/search", params={"q": word, "limit": 1}
    ).json()["results"]
    assert len(one) == 1
    three = client.get(
        "/api/search", params={"q": word, "limit": 3}
    ).json()["results"]
    assert len(three) == 3
    again = client.get(
        "/api/search", params={"q": word.upper(), "limit": 100}
    ).json()["results"]
    assert len(again) == len(results)
    assert all(result["job_id"] in job_ids for result in again)
    for limit in (0, 101):
        response = client.get(
            "/api/search", params={"q": word, "limit": limit}
        )
        assert response.status_code == 422, limit
def test_search_and_transcripts_are_scoped_to_their_owner(student):
    server = student["server"]
    client = student["client"]
    job_ids = [entry["job_id"] for entry in student["jobs"]]
    word, _ = shared_word(client, job_ids)
    other = server.new_client("nosy")
    anon = server.anon_client()
    try:
        payload = other.get(
            "/api/search", params={"q": word, "limit": 100}
        ).json()
        assert payload["results"] == []
        assert other.get(
            "/api/search", params={"q": "the"}
        ).json()["results"] == []
        for job_id in job_ids:
            assert other.get(f"/api/jobs/{job_id}").status_code == 404
            response = other.get(f"/api/jobs/{job_id}/transcript")
            assert response.status_code == 404
            for fmt in FORMATS:
                response = other.get(
                    f"/api/jobs/{job_id}/download.{fmt}"
                )
                assert response.status_code == 404
            assert other.get(f"/jobs/{job_id}").status_code == 404
        assert anon.get(
            "/api/search", params={"q": word}
        ).status_code == 401
        assert anon.get(
            f"/api/jobs/{job_ids[0]}/transcript"
        ).status_code == 401
    finally:
        anon.close()
        other.close()
def test_the_three_downloads_carry_the_transcript(student):
    client = student["client"]
    entry = student["jobs"][0]
    segments = client.get(
        f"/api/jobs/{entry['job_id']}/transcript"
    ).json()["segments"]
    token = None
    for segment in segments[:10]:
        match = WORD.search(segment["text"])
        if match:
            token = match.group(0)
            break
    assert token, "the transcript should contain words"
    bodies = {}
    for fmt, media in FORMATS.items():
        response = client.get(
            f"/api/jobs/{entry['job_id']}/download.{fmt}"
        )
        assert response.status_code == 200, (fmt, response.text)
        assert response.headers["content-type"].startswith(media), fmt
        disposition = response.headers["content-disposition"]
        assert disposition.startswith('attachment; filename="')
        filename = disposition.split("filename=", 1)[1].strip().strip('"')
        assert filename == f"{entry['title']}.{fmt}", filename
        assert token in response.text, fmt
        bodies[fmt] = response.text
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
def test_a_settings_token_can_be_used_and_revoked(student):
    server = student["server"]
    client = student["client"]
    job_ids = {entry["job_id"] for entry in student["jobs"]}
    created = client.post("/api/tokens", json={"name": "QA extension"})
    assert created.status_code == 201, created.text
    token = created.json()["token"]
    token_id = created.json()["id"]
    bearer = httpx.Client(
        base_url=server.url,
        headers={"Authorization": f"Bearer {token}"},
        follow_redirects=False,
        timeout=httpx.Timeout(60),
        trust_env=False,
    )
    try:
        listed = bearer.get("/api/jobs").json()["jobs"]
        assert {job["id"] for job in listed} >= job_ids
        response = bearer.get(
            f"/api/jobs/{student['jobs'][0]['job_id']}/transcript"
        )
        assert response.status_code == 200
        assert response.json()["segments"]
        entry = client.get("/api/tokens").json()["tokens"][0]
        assert entry["last_used_at"] is not None
        revoked = client.delete(f"/api/tokens/{token_id}")
        assert revoked.status_code == 200, revoked.text
        assert bearer.get("/api/jobs").status_code == 401
    finally:
        bearer.close()
def test_another_users_delete_is_a_404_and_leaves_the_job(student):
    server = student["server"]
    client = student["client"]
    target = student["jobs"][0]
    other = server.new_client("vandal")
    try:
        response = other.delete(f"/api/jobs/{target['job_id']}")
        assert response.status_code == 404, response.text
        assert client.get(f"/api/jobs/{target['job_id']}").status_code == 200
        response = client.get(
            f"/api/jobs/{target['job_id']}/transcript"
        )
        assert response.status_code == 200
        assert response.json()["segments"]
    finally:
        other.close()
def test_deleting_a_finished_job_removes_transcript_search_hits_and_audio(
    student,
):
    client = student["client"]
    server = student["server"]
    target = student["jobs"][0]
    survivor = student["jobs"][1]
    word, results = shared_word(
        client, [target["job_id"], survivor["job_id"]]
    )
    assert any(result["job_id"] == target["job_id"] for result in results)
    response = client.delete(f"/api/jobs/{target['job_id']}")
    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True}
    assert client.get(f"/api/jobs/{target['job_id']}").status_code == 404
    response = client.get(f"/api/jobs/{target['job_id']}/transcript")
    assert response.status_code == 404
    assert client.get(f"/jobs/{target['job_id']}").status_code == 404
    for fmt in FORMATS:
        response = client.get(
            f"/api/jobs/{target['job_id']}/download.{fmt}"
        )
        assert response.status_code == 404
    after = client.get(
        "/api/search", params={"q": word, "limit": 100}
    ).json()["results"]
    assert all(
        result["job_id"] != target["job_id"] for result in after
    )
    assert any(
        result["job_id"] == survivor["job_id"] for result in after
    )
    listed = [job["id"] for job in client.get("/api/jobs").json()["jobs"]]
    assert target["job_id"] not in listed
    assert survivor["job_id"] in listed
    assert server.files_for(target["upload_id"]) == []
    assert server.files_for(survivor["upload_id"]) == []
    assert client.delete(f"/api/jobs/{survivor['job_id']}").status_code == 200
    assert client.get(f"/api/jobs/{survivor['job_id']}").status_code == 404


def test_deleting_a_running_job_stops_the_worker_and_leaves_nothing(
    web_server, five_minute_clip
):
    client = web_server.new_client("delete-running")
    client.timeout = httpx.Timeout(600)
    try:
        upload_id, job_id = page_upload(
            client, five_minute_clip, "Delete while running"
        )
        audio = web_server.audio_path(upload_id)
        assert audio.is_file()
        with worker_process(web_server) as process:
            wait_for_job_state(client, job_id, {"running"}, timeout=180)
            response = client.delete(f"/api/jobs/{job_id}")
            assert response.status_code == 200, response.text
            assert response.json() == {"ok": True}
            code = process.wait(timeout=600)
            assert code == 0, (
                f"worker exited {code}\n"
                f"{worker_log_text(web_server)[-4000:]}"
            )
        assert client.get(f"/api/jobs/{job_id}").status_code == 404
        assert client.get(f"/api/jobs/{job_id}/transcript").status_code == 404
        for fmt in FORMATS:
            response = client.get(f"/api/jobs/{job_id}/download.{fmt}")
            assert response.status_code == 404
        assert client.get(f"/jobs/{job_id}").status_code == 404
        listed = [job["id"] for job in client.get("/api/jobs").json()["jobs"]]
        assert job_id not in listed
        assert not audio.exists()
        assert web_server.files_for(upload_id) == []
        assert web_server.incoming_names() == set()
    finally:
        client.close()
