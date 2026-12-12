from __future__ import annotations

import inspect
import sqlite3

import pytest

from server import db


def _user(conn, name="student", password_hash="x" * 20):
    uid = db.create_user(conn, name, password_hash)
    return uid


def _upload(conn, user_id, upload_id="u1", source="file", model="large-v3-turbo"):
    return db.create_upload(
        conn, user_id, upload_id, source=source, model=model, title="Lecture"
    )


def _job(conn, user_id, job_id="j1", upload_id=None, source="file"):
    return db.create_job(
        conn,
        user_id,
        job_id,
        source=source,
        model="large-v3-turbo",
        upload_id=upload_id,
        title="Lecture",
        language="en",
    )


def test_schema_version_and_tables(dbconn):
    assert db.schema_version(dbconn) == db.SCHEMA_VERSION == 5
    names = {
        row["name"]
        for row in dbconn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    assert {
        "users",
        "sessions",
        "api_tokens",
        "uploads",
        "upload_chunks",
        "jobs",
        "segments",
        "segments_fts",
    } <= names


def test_foreign_keys_are_on_and_wal_is_enabled(dbconn):
    assert dbconn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    if str(dbconn.execute("PRAGMA database_list").fetchone()["file"]):
        assert dbconn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"


def test_username_uniqueness_is_case_insensitive(dbconn):
    _user(dbconn, "Student")
    with pytest.raises(sqlite3.IntegrityError):
        _user(dbconn, "student")


def test_fts5_finds_inserted_segment_text_and_is_user_scoped(dbconn):
    alice = _user(dbconn, "alice")
    bob = _user(dbconn, "bob")
    _job(dbconn, alice, "job-a", source="room")
    assert db.add_segments(
        dbconn,
        alice,
        "job-a",
        [
            {"idx": 0, "start": 0.0, "end": 2.5, "text": "The mitochondria is the powerhouse of the cell.", "speaker": "Speaker 1"},
            {"idx": 1, "start": 2.5, "end": 4.0, "text": "Mitochondria have their own DNA.", "speaker": "Speaker 1"},
        ],
    )
    hits = db.search_segments(dbconn, alice, "mitochondria")
    assert len(hits) == 2
    assert all(hit["job_id"] == "job-a" for hit in hits)
    assert db.search_segments(dbconn, bob, "mitochondria") == []
    assert db.search_segments(dbconn, alice, "   ") == []
    assert db.search_segments(dbconn, alice, '"unbalanced') == []


def test_fts_follows_updates_and_deletes(dbconn):
    alice = _user(dbconn, "alice")
    _job(dbconn, alice)
    db.add_segments(
        dbconn,
        alice,
        "j1",
        [{"idx": 0, "start": 0, "end": 1, "text": "photosynthesis", "speaker": None}],
    )
    assert len(db.search_segments(dbconn, alice, "photosynthesis")) == 1
    db.add_segments(
        dbconn,
        alice,
        "j1",
        [{"idx": 0, "start": 0, "end": 1, "text": "respiration", "speaker": None}],
    )
    assert db.search_segments(dbconn, alice, "photosynthesis") == []
    assert len(db.search_segments(dbconn, alice, "respiration")) == 1
    dbconn.execute("DELETE FROM jobs WHERE id = 'j1'")
    dbconn.commit()
    assert db.search_segments(dbconn, alice, "respiration") == []
    assert dbconn.execute("SELECT count(*) FROM segments_fts").fetchone()[0] == 0


def test_deleting_a_user_cascades_through_every_table(dbconn):
    user = _user(dbconn, "alice")
    _upload(dbconn, user, "u1")
    db.add_upload_chunk(dbconn, user, "u1", 0, 10, "abc")
    _job(dbconn, user, "j1", upload_id="u1")
    db.add_segments(
        dbconn,
        user,
        "j1",
        [{"idx": 0, "start": 0, "end": 1, "text": "hello", "speaker": None}],
    )
    db.create_session(dbconn, user, "hash", "2999-01-01T00:00:00Z")
    db.create_api_token(dbconn, user, "ext", "token-hash")
    assert db.delete_user(dbconn, user)
    for table in (
        "users",
        "sessions",
        "api_tokens",
        "uploads",
        "upload_chunks",
        "jobs",
        "segments",
    ):
        assert dbconn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0


def test_upload_helpers_are_user_scoped(dbconn):
    alice = _user(dbconn, "alice")
    bob = _user(dbconn, "bob")
    _upload(dbconn, alice, "u1")
    assert db.get_upload(dbconn, alice, "u1") is not None
    assert db.get_upload(dbconn, bob, "u1") is None
    assert db.list_uploads(dbconn, bob) == []
    assert db.add_upload_chunk(dbconn, bob, "u1", 0, 5) is False
    assert db.add_upload_chunk(dbconn, alice, "u1", 0, 5, "abc")
    assert [chunk["idx"] for chunk in db.list_upload_chunks(dbconn, alice, "u1")] == [0]
    assert db.list_upload_chunks(dbconn, bob, "u1") == []
    assert db.update_upload(dbconn, bob, "u1", title="stolen") is False
    assert db.update_upload(dbconn, alice, "u1", title="Mine", total_bytes=12)
    assert db.get_upload(dbconn, alice, "u1")["title"] == "Mine"


def test_chunk_writes_are_idempotent(dbconn):
    alice = _user(dbconn, "alice")
    _upload(dbconn, alice, "u1")
    db.add_upload_chunk(dbconn, alice, "u1", 3, 10, "a")
    db.add_upload_chunk(dbconn, alice, "u1", 3, 10, "a")
    chunks = db.list_upload_chunks(dbconn, alice, "u1")
    assert len(chunks) == 1
    assert chunks[0]["sha256"] == "a"


def test_job_and_segment_helpers_are_user_scoped(dbconn):
    alice = _user(dbconn, "alice")
    bob = _user(dbconn, "bob")
    _upload(dbconn, alice, "u1")
    _job(dbconn, alice, "j1", upload_id="u1")
    assert db.get_job(dbconn, alice, "j1") is not None
    assert db.get_job(dbconn, bob, "j1") is None
    assert db.list_jobs(dbconn, bob) == []
    assert db.get_segments(dbconn, bob, "j1") == []
    assert db.add_segments(
        dbconn, bob, "j1", [{"idx": 0, "start": 0, "end": 1, "text": "x"}]
    ) is False
    assert db.update_job(dbconn, bob, "j1", state="done") is False
    assert db.update_job(dbconn, alice, "j1", state="running", progress=0.5)
    job = db.get_job(dbconn, alice, "j1")
    assert job["state"] == "running"
    assert job["progress"] == 0.5
    assert db.count_segments(dbconn, alice, "j1") == 0
    assert db.add_segments(
        dbconn,
        alice,
        "j1",
        [
            {"idx": 0, "start": 0.0, "end": 1.5, "text": "one", "speaker": "Speaker 1"},
            {
                "idx": 1,
                "start": 1.5,
                "end": 3.0,
                "text": "two",
                "speaker": "Speaker 2",
                "words_json": [{"word": "two", "start": 1.5}],
            },
        ],
    )
    assert db.count_segments(dbconn, alice, "j1") == 2
    rows = db.get_segments(dbconn, alice, "j1")
    assert [row["text"] for row in rows] == ["one", "two"]
    assert rows[1]["words_json"].startswith("[")


def test_state_checks_reject_unknown_values(dbconn):
    alice = _user(dbconn, "alice")
    with pytest.raises(sqlite3.IntegrityError):
        db.create_upload(dbconn, alice, "bad", source="webcam", model="m")
    with pytest.raises(sqlite3.IntegrityError):
        _job(dbconn, alice, "jbad", source="webcam")


def test_token_helpers_are_user_scoped(dbconn):
    alice = _user(dbconn, "alice")
    bob = _user(dbconn, "bob")
    token_id = db.create_api_token(dbconn, alice, "extension", "hash-a")
    listed = db.list_api_tokens(dbconn, alice)
    assert [row["id"] for row in listed] == [token_id]
    assert "token_hash" not in listed[0].keys()
    assert db.list_api_tokens(dbconn, bob) == []
    assert db.revoke_api_token(dbconn, bob, token_id) is False
    assert db.token_user(dbconn, "hash-a") is not None
    assert db.revoke_api_token(dbconn, alice, token_id)
    assert db.token_user(dbconn, "hash-a") is None
    assert db.revoke_api_token(dbconn, alice, token_id)


def test_session_helpers(dbconn):
    alice = _user(dbconn, "alice")
    db.create_session(dbconn, alice, "session-hash", "2999-01-01T00:00:00Z")
    row = db.session_user(dbconn, "session-hash")
    assert row["id"] == alice
    assert db.session_user(dbconn, "session-hash", "3000-01-01T00:00:00Z") is None
    assert db.delete_session(dbconn, "session-hash")
    assert db.session_user(dbconn, "session-hash") is None


def test_every_user_data_helper_takes_user_id():
    helpers = [
        "get_upload",
        "list_uploads",
        "update_upload",
        "add_upload_chunk",
        "list_upload_chunks",
        "create_upload",
        "get_job",
        "list_jobs",
        "create_job",
        "update_job",
        "add_segments",
        "get_segments",
        "search_segments",
        "count_segments",
        "create_api_token",
        "list_api_tokens",
        "touch_api_token",
        "revoke_api_token",
        "create_session",
    ]
    for name in helpers:
        parameters = inspect.signature(getattr(db, name)).parameters
        assert "user_id" in parameters, name


def test_unknown_update_fields_are_rejected(dbconn):
    alice = _user(dbconn, "alice")
    _upload(dbconn, alice, "u1")
    with pytest.raises(ValueError):
        db.update_upload(dbconn, alice, "u1", owner_id=99)
    _job(dbconn, alice)
    with pytest.raises(ValueError):
        db.update_job(dbconn, alice, "j1", owner_id=99)


def test_migration_from_v4_adds_a_job_attempts_column(tmp_path):
    conn = db.connect(tmp_path / "migrate5.db")
    for version in (1, 2, 3, 4):
        conn.executescript(db.MIGRATIONS[version])
        conn.execute(f"PRAGMA user_version = {version}")
    conn.execute(
        "INSERT INTO users (id, username, pw_hash, created_at)"
        " VALUES (1, 'alice', 'x', '2026-01-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT INTO jobs (id, user_id, title, source, model, state, created_at)"
        " VALUES ('j1', 1, 'Lecture', 'file', 'm', 'queued',"
        " '2026-01-01T00:00:00Z')"
    )
    conn.commit()

    assert db.init_db(conn) == 5
    row = conn.execute("SELECT attempts FROM jobs WHERE id = 'j1'").fetchone()
    assert row["attempts"] == 0
    conn.close()


def test_migration_from_v2_keeps_rows_and_accepts_fetching(tmp_path):
    conn = db.connect(tmp_path / "migrate.db")
    conn.executescript(db.MIGRATIONS[1])
    conn.execute("PRAGMA user_version = 1")
    conn.executescript(db.MIGRATIONS[2])
    conn.execute("PRAGMA user_version = 2")
    conn.execute(
        "INSERT INTO users (id, username, pw_hash, created_at)"
        " VALUES (1, 'alice', 'x', '2026-01-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT INTO jobs (id, user_id, title, source, model, language, state,"
        " created_at) VALUES ('j1', 1, 'Lecture', 'file', 'm', 'en', 'queued',"
        " '2026-01-01T00:00:00Z')"
    )
    conn.execute(
        'INSERT INTO segments (job_id, idx, "start", "end", text)'
        " VALUES ('j1', 0, 0, 1, 'hello')"
    )
    conn.commit()

    assert db.init_db(conn) == 5
    assert db.schema_version(conn) == 5
    assert conn.execute("SELECT state FROM jobs WHERE id = 'j1'").fetchone()[0] == "queued"
    assert conn.execute("SELECT text FROM segments WHERE job_id = 'j1'").fetchone()[0] == "hello"
    conn.execute("UPDATE jobs SET state = 'fetching' WHERE id = 'j1'")
    conn.commit()
    assert conn.execute("SELECT state FROM jobs WHERE id = 'j1'").fetchone()[0] == "fetching"
    conn.close()

def test_migration_from_v3_keeps_uploads_and_accepts_completing(tmp_path):
    conn = db.connect(tmp_path / "migrate4.db")
    conn.executescript(db.MIGRATIONS[1])
    conn.execute("PRAGMA user_version = 1")
    conn.executescript(db.MIGRATIONS[2])
    conn.execute("PRAGMA user_version = 2")
    conn.executescript(db.MIGRATIONS[3])
    conn.execute("PRAGMA user_version = 3")
    conn.execute(
        "INSERT INTO users (id, username, pw_hash, created_at)"
        " VALUES (1, 'alice', 'x', '2026-01-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT INTO uploads (id, user_id, source, model, state, created_at,"
        " updated_at) VALUES ('u1', 1, 'file', 'm', 'open',"
        " '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT INTO upload_chunks (upload_id, idx, size, sha256)"
        " VALUES ('u1', 0, 4, 'abc')"
    )
    conn.commit()

    assert db.init_db(conn) == 5
    conn.execute("UPDATE uploads SET state = 'completing' WHERE id = 'u1'")
    conn.commit()
    assert (
        conn.execute("SELECT state FROM uploads WHERE id = 'u1'").fetchone()[0]
        == "completing"
    )
    assert conn.execute("SELECT COUNT(*) FROM upload_chunks").fetchone()[0] == 1
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    conn.close()

def test_link_uploads_do_not_count_as_open(dbconn):
    alice = _user(dbconn, "alice")
    db.create_upload(dbconn, alice, "u" * 32, source="link", model="m")
    assert db.count_open_uploads(dbconn, alice) == 0
    _upload(dbconn, alice, "u1")
    assert db.count_open_uploads(dbconn, alice) == 1


def test_queued_count_includes_fetches_in_flight(dbconn):
    alice = _user(dbconn, "alice")
    upload_id = "u" * 32
    assert db.insert_link_fetch(
        dbconn, alice, upload_id, "j" * 32, "m", None, None, 0, 10, 2
    ) == "ok"
    assert db.count_queued_jobs(dbconn, alice) == 1


def test_link_fetch_flip_refuses_a_queue_over_the_cap(dbconn):
    alice = _user(dbconn, "alice")
    upload_id = "u" * 32
    job_id = "j" * 32
    assert db.insert_link_fetch(
        dbconn, alice, upload_id, job_id, "m", None, None, 0, 10, 2
    ) == "ok"
    for index in range(3):
        _upload(dbconn, alice, f"f{index}")
        _job(dbconn, alice, f"q{index}", upload_id=f"f{index}")
    assert (
        db.complete_fetching_job(
            dbconn, alice, upload_id, job_id, 10, max_queued_jobs=3
        )
        == "capped"
    )
    job = db.get_job(dbconn, alice, job_id)
    assert job["state"] == "failed"
    assert "queued jobs" in job["message"]
    assert db.get_upload(dbconn, alice, upload_id)["state"] == "abandoned"


def test_link_fetch_flip_keeps_the_queue_at_the_cap(dbconn):
    alice = _user(dbconn, "alice")
    upload_id = "u" * 32
    job_id = "j" * 32
    assert db.insert_link_fetch(
        dbconn, alice, upload_id, job_id, "m", None, None, 0, 10, 2
    ) == "ok"
    for index in range(2):
        _upload(dbconn, alice, f"f{index}")
        _job(dbconn, alice, f"q{index}", upload_id=f"f{index}")
    assert (
        db.complete_fetching_job(
            dbconn, alice, upload_id, job_id, 10, max_queued_jobs=3
        )
        == "queued"
    )
    assert db.count_queued_jobs(dbconn, alice) == 3
