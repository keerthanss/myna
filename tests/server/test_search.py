from __future__ import annotations

from conftest import PASSWORD
from server import db

XSS = '<img src=x onerror="alert(1)">'


def _login(client, username="student"):
    response = client.post(
        "/api/login", json={"username": username, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text


def _job_with_segments(dbconn, user_id, job_id, title, segments):
    db.create_job(
        dbconn,
        user_id,
        job_id,
        source="file",
        model="large-v3-turbo",
        title=title,
        language="en",
    )
    dbconn.execute("UPDATE jobs SET state = 'done' WHERE id = ?", (job_id,))
    dbconn.commit()
    db.add_segments(dbconn, user_id, job_id, segments)


def _lecture(dbconn, user_id, job_id="a" * 32, title="Cell biology"):
    _job_with_segments(
        dbconn,
        user_id,
        job_id,
        title,
        [
            {
                "idx": 0,
                "start": 12.5,
                "end": 15.0,
                "text": "The mitochondria is the powerhouse of the cell.",
                "speaker": "Speaker 1",
            },
            {
                "idx": 1,
                "start": 15.0,
                "end": 18.0,
                "text": "Photosynthesis happens in chloroplasts.",
                "speaker": "Speaker 2",
            },
        ],
    )


def test_search_returns_title_timestamp_speaker_and_text(
    client, add_user, dbconn
):
    user_id = add_user("student")
    _lecture(dbconn, user_id)
    _login(client)

    response = client.get("/api/search", params={"q": "mitochondria"})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["query"] == "mitochondria"
    assert len(body["results"]) == 1
    result = body["results"][0]
    assert result["job_id"] == "a" * 32
    assert result["title"] == "Cell biology"
    assert result["speaker"] == "Speaker 1"
    assert result["start"] == 12.5
    assert "mitochondria" in result["text"].lower()
    assert result["idx"] == 0
def test_search_never_returns_another_users_transcript(
    client, add_user, dbconn
):
    owner = add_user("owner")
    _lecture(dbconn, owner, title="Owner's lecture")
    add_user("student")
    _login(client)

    body = client.get("/api/search", params={"q": "mitochondria"}).json()
    assert body["results"] == []


def test_malformed_fts_queries_are_never_a_server_error(
    client, add_user, dbconn
):
    user_id = add_user("student")
    _job_with_segments(
        dbconn,
        user_id,
        "b" * 32,
        "Plain",
        [
            {
                "idx": 0,
                "start": 0.0,
                "end": 1.0,
                "text": "hello world",
                "speaker": None,
            }
        ],
    )
    _login(client)

    queries = [
        '"',
        '""',
        "AND",
        "NEAR(",
        "NEAR(a b)",
        "*",
        "-",
        "hello AND",
        "a:b",
        '"unbalanced',
        "foo OR bar",
        "(",
        ")",
        "^",
        "hello*",
        "x'y",
        "\\\\",
        "100%",
        "col:umn",
        "{a}",
    ]
    for query in queries:
        response = client.get("/api/search", params={"q": query})
        assert response.status_code == 200, query
        assert isinstance(response.json()["results"], list), query

    for query in ('"', '""', "NEAR(", "cell OR biology"):
        response = client.get("/api/search", params={"q": query})
        assert response.status_code == 200, query
        assert response.json()["results"] == [], query
def test_empty_query_returns_no_results(client, add_user):
    add_user("student")
    _login(client)

    response = client.get("/api/search", params={"q": "   "})
    assert response.status_code == 200
    assert response.json() == {"query": "", "results": []}


def test_search_rejects_overlong_and_null_queries(client, add_user):
    add_user("student")
    _login(client)

    assert client.get("/api/search", params={"q": "x" * 201}).status_code == 400
    assert client.get("/api/search", params={"q": "a\x00b"}).status_code == 400


def test_search_limit_is_bounded(client, add_user, dbconn):
    user_id = add_user("student")
    _job_with_segments(
        dbconn,
        user_id,
        "d" * 32,
        "Many cells",
        [
            {"idx": 0, "start": 0.0, "end": 1.0, "text": "cell one",
             "speaker": None},
            {"idx": 1, "start": 1.0, "end": 2.0, "text": "cell two",
             "speaker": None},
            {"idx": 2, "start": 2.0, "end": 3.0, "text": "cell three",
             "speaker": None},
        ],
    )
    _login(client)

    def count(limit):
        response = client.get(
            "/api/search", params={"q": "cell", "limit": limit}
        )
        assert response.status_code == 200, limit
        return len(response.json()["results"])

    assert count(1) == 1
    assert count(2) == 2
    assert count(50) == 3

    for limit in (0, 101):
        response = client.get(
            "/api/search", params={"q": "cell", "limit": limit}
        )
        assert response.status_code == 422, limit
    assert (
        client.get(
            "/api/search", params={"q": "cell", "limit": "lots"}
        ).status_code
        == 422
    )


def test_search_requires_authentication(client):
    assert client.get("/api/search", params={"q": "cell"}).status_code == 401


def test_search_keeps_hostile_text_as_data(client, add_user, dbconn):
    user_id = add_user("student")
    _job_with_segments(
        dbconn,
        user_id,
        "c" * 32,
        XSS,
        [{"idx": 0, "start": 0.0, "end": 1.0, "text": XSS, "speaker": None}],
    )
    _login(client)

    results = client.get("/api/search", params={"q": "img"}).json()["results"]
    assert results[0]["text"] == XSS
    assert results[0]["title"] == XSS