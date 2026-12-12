from __future__ import annotations

from conftest import CSRF_HEADERS, PASSWORD
from server import db


def _login(client, username="student"):
    response = client.post(
        "/api/login", json={"username": username, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text


def _job(dbconn, user_id, job_id, **kwargs):
    return db.create_job(
        dbconn,
        user_id,
        job_id,
        source=kwargs.pop("source", "file"),
        model="large-v3-turbo",
        **kwargs,
    )


def test_jobs_are_newest_first_with_the_documented_fields(client, add_user, dbconn):
    user_id = add_user("student")
    _job(dbconn, user_id, "a" * 32, title="first", now="2026-01-01T00:00:00Z")
    _job(dbconn, user_id, "b" * 32, title="second", now="2026-01-02T00:00:00Z")
    _login(client)

    body = client.get("/api/jobs").json()
    assert [job["id"] for job in body["jobs"]] == ["b" * 32, "a" * 32]
    assert set(body["jobs"][0]) == {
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


def test_job_detail_and_hostile_ids_are_404(client, add_user, dbconn):
    user_id = add_user("student")
    _job(dbconn, user_id, "c" * 32, title="Detail", language="en")
    _login(client)

    job = client.get(f"/api/jobs/{'c' * 32}").json()
    assert job["title"] == "Detail"
    assert job["state"] == "queued"
    assert client.get(f"/api/jobs/{'d' * 32}").status_code == 404
    assert client.get("/api/jobs/C%3A").status_code == 404
    assert client.get("/api/jobs/..%5C..%5Csecret").status_code == 404


def test_jobs_require_authentication(client):
    assert client.get("/api/jobs").status_code == 401
    assert client.get(f"/api/jobs/{'a' * 32}").status_code == 401
    cancel = client.post(f"/api/jobs/{'a' * 32}/cancel", headers=CSRF_HEADERS)
    assert cancel.status_code == 401
