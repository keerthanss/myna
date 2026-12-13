from __future__ import annotations

from conftest import PASSWORD
from server import db, exports

SEGMENTS = [
    {
        "idx": 0,
        "start": 0.0,
        "end": 1.5,
        "text": "hello there",
        "speaker": "Speaker 1",
        "words_json": [
            {"start": 0.0, "end": 1.5, "text": "hello there"}
        ],
    },
    {
        "idx": 1,
        "start": 1.5,
        "end": 3.0,
        "text": "world",
        "speaker": None,
        "words_json": None,
    },
]


def _login(client, username="student"):
    response = client.post(
        "/api/login", json={"username": username, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text


def _done_job(dbconn, user_id, job_id, title="Lecture", state="done"):
    db.create_job(
        dbconn,
        user_id,
        job_id,
        source="file",
        model="large-v3-turbo",
        title=title,
        language="en",
    )
    dbconn.execute(
        "UPDATE jobs SET state = ?, device_used = 'cuda' WHERE id = ?",
        (state, job_id),
    )
    dbconn.commit()
    db.add_segments(dbconn, user_id, job_id, SEGMENTS)

def test_transcript_returns_the_job_and_segments_without_words(
    client, add_user, dbconn
):
    user_id = add_user("student")
    _done_job(dbconn, user_id, "a" * 32)
    _login(client)

    response = client.get(f"/api/jobs/{'a' * 32}/transcript")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["job"]["id"] == "a" * 32
    assert body["job"]["state"] == "done"
    assert body["segments"] == [
        {
            "start": 0.0,
            "end": 1.5,
            "text": "hello there",
            "speaker": "Speaker 1",
        },
        {"start": 1.5, "end": 3.0, "text": "world", "speaker": None},
    ]
    assert "words" not in body["segments"][0]


def test_every_download_matches_the_desktop_formatter(client, add_user, dbconn):
    user_id = add_user("student")
    _done_job(dbconn, user_id, "b" * 32, title="Lecture 1")
    _login(client)
    rows = db.get_segments(dbconn, user_id, "b" * 32)

    for fmt, media_type in (
        ("txt", "text/plain"),
        ("srt", "application/x-subrip"),
        ("vtt", "text/vtt"),
    ):
        response = client.get(
            f"/api/jobs/{'b' * 32}/download.{fmt}"
        )
        assert response.status_code == 200, response.text
        assert response.text == exports.render(rows, fmt)[0]
        assert response.headers["content-type"].startswith(media_type)
        assert response.headers["content-disposition"] == (
            f'attachment; filename="Lecture 1.{fmt}"'
        )

def test_another_users_transcript_and_downloads_are_404(
    client, add_user, dbconn
):
    owner_id = add_user("owner")
    _done_job(dbconn, owner_id, "c" * 32)
    add_user("student")
    _login(client, "student")

    assert client.get(f"/api/jobs/{'c' * 32}/transcript").status_code == 404
    for fmt in ("txt", "srt", "vtt"):
        assert (
            client.get(f"/api/jobs/{'c' * 32}/download.{fmt}").status_code
            == 404
        )


def test_transcript_endpoints_require_authentication(client, add_user, dbconn):
    user_id = add_user("student")
    _done_job(dbconn, user_id, "d" * 32)

    assert client.get(f"/api/jobs/{'d' * 32}/transcript").status_code == 401
    assert client.get(f"/api/jobs/{'d' * 32}/download.txt").status_code == 401


def test_an_unknown_download_format_is_404(client, add_user, dbconn):
    user_id = add_user("student")
    _done_job(dbconn, user_id, "e" * 32)
    _login(client)

    assert client.get(f"/api/jobs/{'e' * 32}/download.pdf").status_code == 404


def test_the_download_filename_is_sanitised(client, add_user, dbconn):
    user_id = add_user("student")
    _done_job(dbconn, user_id, "f" * 32, title='Lecture: 1/2 "quoted"?')
    _login(client)

    response = client.get(f"/api/jobs/{'f' * 32}/download.srt")

    disposition = response.headers["content-disposition"]
    filename = disposition.split("filename=", 1)[1].strip('"')
    assert filename.isascii()
    for character in '/\\\\:*?"<>|':
        assert character not in filename
    assert filename.endswith(".srt")


def test_an_untitled_job_downloads_as_transcript(client, add_user, dbconn):
    user_id = add_user("student")
    _done_job(dbconn, user_id, "g" * 32, title=None)
    _login(client)

    response = client.get(f"/api/jobs/{'g' * 32}/download.txt")

    assert response.status_code == 200
    assert (
        response.headers["content-disposition"]
        == 'attachment; filename="transcript.txt"'
    )