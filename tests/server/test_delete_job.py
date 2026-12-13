from __future__ import annotations

from conftest import CSRF_HEADERS, PASSWORD
from server import db

SEGMENTS = [
    {
        "idx": 0,
        "start": 0.0,
        "end": 1.0,
        "text": "mitochondria",
        "speaker": "Speaker 1",
    }
]


def _login(client, username="student"):
    response = client.post(
        "/api/login", json={"username": username, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text


def _uploaded_job(
    dbconn,
    user_id,
    upload_id="u" * 32,
    job_id="a" * 32,
    state="done",
    title="Lecture",
):
    db.create_upload(
        dbconn,
        user_id,
        upload_id,
        source="file",
        model="large-v3-turbo",
        language="en",
        title=title,
    )
    db.create_job(
        dbconn,
        user_id,
        job_id,
        source="file",
        model="large-v3-turbo",
        upload_id=upload_id,
        title=title,
        language="en",
    )
    dbconn.execute("UPDATE jobs SET state = ? WHERE id = ?", (state, job_id))
    dbconn.commit()
    db.add_segments(dbconn, user_id, job_id, SEGMENTS)
    return upload_id, job_id


def _audio(config, upload_id):
    return config.incoming_dir / f"{upload_id}.audio"


def test_deleting_a_job_removes_its_rows_transcript_and_audio(
    client, add_user, dbconn, config
):
    user_id = add_user("student")
    upload_id, job_id = _uploaded_job(dbconn, user_id)
    _audio(config, upload_id).write_bytes(b"pretend audio")
    _login(client)

    response = client.delete(
        f"/api/jobs/{job_id}", headers=CSRF_HEADERS
    )

    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True}
    assert db.get_job(dbconn, user_id, job_id) is None
    assert db.get_upload(dbconn, user_id, upload_id) is None
    segments = dbconn.execute(
        "SELECT COUNT(*) FROM segments WHERE job_id = ?", (job_id,)
    ).fetchone()[0]
    assert segments == 0
    assert dbconn.execute("SELECT COUNT(*) FROM segments_fts").fetchone()[0] == 0
    assert not _audio(config, upload_id).exists()
    assert client.get(f"/api/jobs/{job_id}").status_code == 404
    hits = client.get("/api/search", params={"q": "mitochondria"}).json()
    assert hits["results"] == []
def test_another_users_job_cannot_be_deleted(
    client, add_user, dbconn, config
):
    owner = add_user("owner")
    upload_id, job_id = _uploaded_job(dbconn, owner)
    _audio(config, upload_id).write_bytes(b"pretend audio")
    add_user("student")
    _login(client)

    response = client.delete(f"/api/jobs/{job_id}", headers=CSRF_HEADERS)

    assert response.status_code == 404
    assert db.get_job(dbconn, owner, job_id) is not None
    assert _audio(config, upload_id).exists()


def test_delete_requires_authentication_and_the_csrf_header(
    client, add_user, dbconn
):
    user_id = add_user("student")
    _, job_id = _uploaded_job(dbconn, user_id)

    assert client.delete(f"/api/jobs/{job_id}").status_code == 401

    _login(client)
    assert client.delete(f"/api/jobs/{job_id}").status_code == 403
    assert db.get_job(dbconn, user_id, job_id) is not None
    assert (
        client.delete(f"/api/jobs/{job_id}", headers=CSRF_HEADERS).status_code
        == 200
    )


def test_queued_and_running_jobs_can_be_deleted(client, add_user, dbconn):
    user_id = add_user("student")
    _uploaded_job(
        dbconn, user_id, upload_id="q" * 32, job_id="b" * 32, state="queued"
    )
    _uploaded_job(
        dbconn, user_id, upload_id="r" * 32, job_id="c" * 32, state="running"
    )
    _login(client)

    for job_id in ("b" * 32, "c" * 32):
        response = client.delete(f"/api/jobs/{job_id}", headers=CSRF_HEADERS)
        assert response.status_code == 200, job_id
        assert db.get_job(dbconn, user_id, job_id) is None


def test_missing_and_hostile_job_ids_are_404(client, add_user):
    add_user("student")
    _login(client)

    for job_id in ("d" * 32, "C%3A", "..%5C..%5Csecret"):
        response = client.delete(
            f"/api/jobs/{job_id}", headers=CSRF_HEADERS
        )
        assert response.status_code == 404, job_id


def test_delete_touches_only_the_incoming_folder(
    client, add_user, dbconn, config
):
    user_id = add_user("student")
    upload_id, job_id = _uploaded_job(dbconn, user_id)
    outside = config.data_dir / f"{upload_id}.audio"
    outside.write_bytes(b"not ours")
    _login(client)

    response = client.delete(f"/api/jobs/{job_id}", headers=CSRF_HEADERS)

    assert response.status_code == 200
    assert outside.exists()