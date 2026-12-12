"""Acceptance tests: job listing, cancel and per-user caps (brief 04/04e)."""
import time

from .conftest import (
    complete,
    create_upload,
    put_chunk,
    queued_upload,
    wav_bytes,
)

REQUIRED_JOB_FIELDS = {
    "id",
    "title",
    "source",
    "model",
    "language",
    "state",
    "progress",
    "message",
    "created_at",
    "finished_at",
    "audio_seconds",
}


def test_job_listing_shape_and_order(default_server):
    client = default_server.new_client()
    empty = client.get("/api/jobs")
    assert empty.status_code == 200
    assert empty.json() == {"jobs": []}

    _, first_job = queued_upload(client, wav_bytes(0.1))
    time.sleep(1.1)
    _, second_job = queued_upload(client, wav_bytes(0.1))

    response = client.get("/api/jobs")
    assert response.status_code == 200
    jobs = response.json()["jobs"]
    assert [job["id"] for job in jobs[:2]] == [second_job, first_job]
    for job in jobs[:2]:
        assert REQUIRED_JOB_FIELDS <= set(job)
        assert job["state"] == "queued"
        assert job["source"] == "file"
        assert job["model"] == "large-v3-turbo"
        assert job["progress"] == 0.0

    detail = client.get(f"/api/jobs/{first_job}")
    assert detail.status_code == 200
    assert detail.json()["id"] == first_job
def test_cancel_queued_job_removes_audio(default_server):
    client = default_server.new_client()
    upload_id, job_id = queued_upload(client, wav_bytes(0.1))
    audio = default_server.audio_path(upload_id)
    assert audio.is_file()

    response = client.post(f"/api/jobs/{job_id}/cancel")
    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True, "state": "cancelled"}
    assert not audio.exists()
    job = client.get(f"/api/jobs/{job_id}").json()
    assert job["state"] == "cancelled"
    assert job["finished_at"]
    assert client.post(f"/api/jobs/{job_id}/cancel").status_code == 409


def test_empty_title_is_stored_as_null(default_server):
    client = default_server.new_client()
    _, job_id = queued_upload(client, wav_bytes(0.1), title="   ")
    assert client.get(f"/api/jobs/{job_id}").json()["title"] is None
def test_per_user_queued_cap_is_exactly_the_limit(queue_server):
    client = queue_server.new_client()
    first_upload, first_job = queued_upload(client, wav_bytes(0.1))
    _, second_job = queued_upload(client, wav_bytes(0.1))

    third_upload = create_upload(client)["id"]
    data = wav_bytes(0.1)
    assert put_chunk(client, third_upload, 0, data).status_code == 200
    response = complete(client, third_upload, 1)
    assert response.status_code == 429, response.text
    assert response.json()["detail"]
    assert len(client.get("/api/jobs").json()["jobs"]) == 2

    info = client.get(f"/api/uploads/{third_upload}").json()
    assert info["state"] == "open"
    assert info["received"] == [0]
    assert info["total_bytes"] == len(data)

    response = client.post(f"/api/jobs/{first_job}/cancel")
    assert response.status_code == 200, response.text
    assert not queue_server.audio_path(first_upload).exists()

    response = complete(client, third_upload, 1)
    assert response.status_code == 200, response.text
    third_job = response.json()["job_id"]
    jobs = {job["id"]: job for job in client.get("/api/jobs").json()["jobs"]}
    assert jobs[first_job]["state"] == "cancelled"
    assert jobs[second_job]["state"] == "queued"
    assert jobs[third_job]["state"] == "queued"


def test_per_user_open_upload_cap_is_three(queue_server):
    client = queue_server.new_client()
    body = {"source": "file", "title": "open", "model": "large-v3-turbo"}
    for index in range(3):
        response = client.post("/api/uploads", json=body)
        assert response.status_code == 201, (index, response.text)
    response = client.post("/api/uploads", json=body)
    assert response.status_code == 429, response.text
def test_jobs_are_scoped_to_their_owner(default_server):
    bob = default_server.new_client("bob")
    alice = default_server.new_client("alice")
    _, job_id = queued_upload(bob, wav_bytes(0.1))

    listed = [job["id"] for job in alice.get("/api/jobs").json()["jobs"]]
    assert job_id not in listed
    assert alice.get(f"/api/jobs/{job_id}").status_code == 404
    assert alice.post(f"/api/jobs/{job_id}/cancel").status_code == 404


def test_unknown_and_bad_job_ids_are_404(client):
    for job_id in ("does-not-exist", "..", "C:", "a" * 65, "%2e%2e"):
        response = client.get(f"/api/jobs/{job_id}")
        assert response.status_code in (404, 405), (job_id, response.status_code)
        response = client.post(f"/api/jobs/{job_id}/cancel")
        assert response.status_code in (404, 405), (job_id, response.status_code)