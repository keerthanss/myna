from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

from server import db, queue, uploads


def _user(dbconn, name="student"):
    return db.create_user(dbconn, name, "x" * 20)


def _queued(dbconn, user_id, job_id, upload_id=None):
    db.create_job(
        dbconn,
        user_id,
        job_id,
        source="file",
        model="large-v3-turbo",
        upload_id=upload_id,
        title="Lecture",
        language="en",
    )


def test_claim_next_job_is_fifo_and_marks_running(config, dbconn):
    user_id = _user(dbconn)
    _queued(dbconn, user_id, "a" * 32)
    _queued(dbconn, user_id, "b" * 32)

    first = queue.claim_next_job()
    assert first["id"] == "a" * 32
    assert first["state"] == "running"
    assert first["started_at"] is not None
    assert first["model"] == "large-v3-turbo"

    second = queue.claim_next_job()
    assert second["id"] == "b" * 32
    assert queue.claim_next_job() is None


def test_two_threads_never_claim_the_same_job(config, dbconn):
    user_id = _user(dbconn)
    ids = [f"{index:032x}" for index in range(40)]
    for job_id in ids:
        _queued(dbconn, user_id, job_id)

    claimed: list[str] = []
    lock = threading.Lock()

    def worker():
        while True:
            job = queue.claim_next_job()
            if job is None:
                return
            with lock:
                claimed.append(job["id"])

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: worker(), range(4)))

    assert sorted(claimed) == sorted(ids)
    assert len(set(claimed)) == len(ids)
    states = {
        row[0] for row in dbconn.execute("SELECT DISTINCT state FROM jobs")
    }
    assert states == {"running"}


def test_progress_finish_and_fail(config, dbconn):
    user_id = _user(dbconn)
    _queued(dbconn, user_id, "1" * 32)
    assert queue.claim_next_job()["id"] == "1" * 32

    queue.update_progress("1" * 32, 0.5, "half way")
    row = dbconn.execute(
        "SELECT progress, message FROM jobs WHERE id = ?", ("1" * 32,)
    ).fetchone()
    assert row["progress"] == 0.5
    assert row["message"] == "half way"
    queue.update_progress("1" * 32, 2.0, None)
    assert (
        dbconn.execute(
            "SELECT progress FROM jobs WHERE id = ?", ("1" * 32,)
        ).fetchone()[0]
        == 1.0
    )

    finished = queue.finish_job(
        "1" * 32,
        [
            {"idx": 0, "start": 0.0, "end": 1.5, "text": "hello", "speaker": "Speaker 1"},
            {
                "idx": 1,
                "start": 1.5,
                "end": 3.0,
                "text": "world",
                "speaker": None,
                "words_json": [{"word": "world", "start": 1.5}],
            },
        ],
        "en",
        3.0,
        "cuda",
    )
    assert finished is True
    job = dbconn.execute(
        "SELECT * FROM jobs WHERE id = ?", ("1" * 32,)
    ).fetchone()
    assert job["state"] == "done"
    assert job["progress"] == 1.0
    assert job["audio_seconds"] == 3.0
    assert job["device_used"] == "cuda"
    assert job["finished_at"] is not None
    segments = dbconn.execute(
        "SELECT idx, text, words_json FROM segments ORDER BY idx"
    ).fetchall()
    assert [row["text"] for row in segments] == ["hello", "world"]
    assert segments[1]["words_json"].startswith("[")

    _queued(dbconn, user_id, "2" * 32)
    assert queue.claim_next_job()["id"] == "2" * 32
    assert queue.fail_job("2" * 32, "the GPU fell over") is True
    failed = dbconn.execute(
        "SELECT state, message, finished_at FROM jobs WHERE id = ?", ("2" * 32,)
    ).fetchone()
    assert failed["state"] == "failed"
    assert failed["message"] == "the GPU fell over"
    assert failed["finished_at"] is not None


def test_finish_only_applies_to_a_running_job(config, dbconn):
    user_id = _user(dbconn)
    _queued(dbconn, user_id, "3" * 32)
    assert (
        queue.finish_job("3" * 32, [], "en", 1.0, "cpu") is False
    )
    row = dbconn.execute(
        "SELECT state, progress FROM jobs WHERE id = ?", ("3" * 32,)
    ).fetchone()
    assert row["state"] == "queued"


def test_cancel_flag_audio_path_and_mark_deleted(config, dbconn):
    user_id = _user(dbconn)
    upload_id = uploads.new_id()
    db.create_upload(dbconn, user_id, upload_id, source="file", model="m")
    audio = uploads.audio_file(config.incoming_dir, upload_id)
    audio.parent.mkdir(parents=True, exist_ok=True)
    audio.write_bytes(b"pretend audio")
    _queued(dbconn, user_id, "4" * 32, upload_id=upload_id)

    assert queue.audio_path("4" * 32) == audio
    assert queue.is_cancel_requested("4" * 32) is False
    dbconn.execute(
        "UPDATE jobs SET cancel_requested = 1 WHERE id = ?", ("4" * 32,)
    )
    dbconn.commit()
    assert queue.is_cancel_requested("4" * 32) is True

    queue.mark_audio_deleted("4" * 32)
    row = dbconn.execute(
        "SELECT audio_deleted_at FROM jobs WHERE id = ?", ("4" * 32,)
    ).fetchone()
    assert row["audio_deleted_at"] is not None
    assert queue.audio_path("9" * 32) is None
    assert queue.is_cancel_requested("9" * 32) is True


def test_claim_returns_the_expected_speaker_count(config, dbconn):
    user_id = _user(dbconn)
    upload_id = uploads.new_id()
    db.create_upload(
        dbconn,
        user_id,
        upload_id,
        source="file",
        model="m",
        expected_speakers=4,
    )
    _queued(dbconn, user_id, "5" * 32, upload_id=upload_id)
    job = queue.claim_next_job()
    assert job["id"] == "5" * 32
    assert job["expected_speakers"] == 4
def test_fail_cannot_overwrite_a_finished_job(config, dbconn):
    user_id = _user(dbconn)
    _queued(dbconn, user_id, "6" * 32)
    assert queue.claim_next_job()["id"] == "6" * 32
    assert queue.finish_job("6" * 32, [], "en", 1.0, "cpu") is True
    assert queue.fail_job("6" * 32, "late failure") is False
    row = dbconn.execute(
        "SELECT state, message FROM jobs WHERE id = ?", ("6" * 32,)
    ).fetchone()
    assert row["state"] == "done"
    assert row["message"] is None


def test_progress_only_applies_to_a_running_job(config, dbconn):
    user_id = _user(dbconn)
    _queued(dbconn, user_id, "7" * 32)
    queue.update_progress("7" * 32, 0.5, "not started")
    row = dbconn.execute(
        "SELECT progress, message FROM jobs WHERE id = ?", ("7" * 32,)
    ).fetchone()
    assert row["progress"] == 0
    assert row["message"] is None

    assert queue.claim_next_job()["id"] == "7" * 32
    queue.update_progress("7" * 32, 0.5, "half way")
    row = dbconn.execute(
        "SELECT progress, message FROM jobs WHERE id = ?", ("7" * 32,)
    ).fetchone()
    assert row["progress"] == 0.5
    assert row["message"] == "half way"


def test_claim_returns_expected_speakers_for_a_link_job(config, dbconn):
    user_id = _user(dbconn, "linker")
    upload_id = uploads.new_id()
    db.create_upload(
        dbconn, user_id, upload_id, source="link", model="m", expected_speakers=3
    )
    db.create_job(
        dbconn, user_id, "8" * 32, source="link", model="m", upload_id=upload_id
    )
    job = queue.claim_next_job()
    assert job["id"] == "8" * 32
    assert job["expected_speakers"] == 3

    db.create_job(dbconn, user_id, "9" * 32, source="file", model="m")
    job = queue.claim_next_job()
    assert job["id"] == "9" * 32
    assert job["expected_speakers"] == 0