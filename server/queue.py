"""Worker-side job queue over SQLite.

These functions serve every user: the GPU worker is one process for the whole
server, so none of them takes a ``user_id`` and no HTTP route may call them.
Claiming runs inside ``BEGIN IMMEDIATE``, which makes two workers, or two
threads, take different jobs even when they poll at the same moment.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Iterable, Mapping

from . import db, uploads
from .config import load_config

REQUEUED_MESSAGE = "re-queued after the worker restarted"

# Unbatched desktop speeds from SPEC §23: minutes per audio hour.
MODEL_MINUTES_PER_AUDIO_HOUR = {
    "large-v3": 9.37,
    "large-v3-turbo": 4.03,
    "distil-large-v3": 3.55,
}
DEFAULT_MINUTES_PER_AUDIO_HOUR = 9.37


def estimate_wait_minutes(jobs: list[dict[str, Any]], index: int) -> float:
    """Minutes of GPU work queued ahead of ``jobs[index]`` (SPEC §23 rates)."""

    total = 0.0
    for ahead in jobs[:index]:
        try:
            seconds = max(0.0, float(ahead.get("audio_seconds") or 0.0))
        except (TypeError, ValueError):
            seconds = 0.0
        rate = MODEL_MINUTES_PER_AUDIO_HOUR.get(
            str(ahead.get("model") or ""), DEFAULT_MINUTES_PER_AUDIO_HOUR
        )
        total += (seconds / 3600.0) * rate
    return total


def is_overflow_candidate(
    job: Mapping[str, Any], wait_minutes: float, after_minutes: float
) -> bool:
    """A consenting job whose projected wait is over the configured limit."""

    return (
        bool(int(job.get("allow_overflow") or 0))
        and not int(job.get("overflow_attempted") or 0)
        and wait_minutes > after_minutes
    )


def _connect() -> sqlite3.Connection:
    """A connection in explicit-transaction mode, using this machine's config."""

    config = load_config()
    conn = db.connect(config.db_path)
    conn.isolation_level = None
    return conn


def _rollback(conn: sqlite3.Connection) -> None:
    try:
        conn.execute("ROLLBACK")
    except sqlite3.OperationalError:
        pass


def claim_next_job(
    overflow: bool = False,
    overflow_after_minutes: float | None = None,
) -> dict[str, Any] | None:
    """Atomically move a queued job to running and return it.

    With ``overflow_after_minutes`` set, a job is only chosen when it belongs
    on the requested route: ``overflow=True`` claims a consenting job whose
    projected wait is over the limit; ``overflow=False`` claims the first job
    that is *not* such a candidate. Without either argument the oldest queued
    job is claimed, which is what the GPU worker did before overflow existed.
    """

    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        rows = [
            dict(row)
            for row in conn.execute(
                "SELECT j.*, COALESCE(u.expected_speakers, 0) AS"
                " expected_speakers"
                " FROM jobs j LEFT JOIN uploads u ON u.id = j.upload_id"
                " WHERE j.state = 'queued'"
                " ORDER BY j.created_at, j.rowid"
            ).fetchall()
        ]
        chosen = None
        if overflow_after_minutes is None:
            chosen = rows[0] if rows else None
        else:
            for index, candidate in enumerate(rows):
                candidate_is_overflow = is_overflow_candidate(
                    candidate,
                    estimate_wait_minutes(rows, index),
                    overflow_after_minutes,
                )
                if candidate_is_overflow == overflow:
                    chosen = candidate
                    break
        if chosen is None:
            _rollback(conn)
            return None
        started_at = db.utcnow_iso()
        changed = conn.execute(
            "UPDATE jobs SET state = 'running', started_at = ?"
            " WHERE id = ? AND state = 'queued'",
            (started_at, chosen["id"]),
        ).rowcount
        if changed != 1:
            _rollback(conn)
            return None
        conn.execute("COMMIT")
        chosen["state"] = "running"
        chosen["started_at"] = started_at
        return chosen
    except BaseException:
        _rollback(conn)
        raise
    finally:
        conn.close()


def update_progress(
    job_id: str, fraction: float, message: str | None = None
) -> None:
    """Record a worker's progress on a job, clamped to 0..1."""

    clamped = max(0.0, min(1.0, float(fraction)))
    conn = _connect()
    try:
        conn.execute(
            "UPDATE jobs SET progress = ?, message = ?"
            " WHERE id = ? AND state = 'running'",
            (clamped, message, job_id),
        )
    finally:
        conn.close()


def _segment_rows(
    job_id: str, segments: Iterable[Mapping[str, Any]]
) -> list[tuple]:
    rows = []
    for segment in segments:
        words = segment.get("words_json")
        if words is not None and not isinstance(words, str):
            words = json.dumps(words, ensure_ascii=False)
        rows.append(
            (
                job_id,
                int(segment["idx"]),
                float(segment["start"]),
                float(segment["end"]),
                str(segment.get("text", "")),
                segment.get("speaker"),
                words,
            )
        )
    return rows


def finish_job(
    job_id: str,
    segments: Iterable[Mapping[str, Any]],
    language: str | None,
    audio_seconds: float | None,
    device_used: str | None,
    message: str | None = None,
) -> bool:
    """Store the transcript and mark the job done, in one transaction."""

    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        rows = _segment_rows(job_id, segments)
        conn.execute("DELETE FROM segments WHERE job_id = ?", (job_id,))
        conn.executemany(
            'INSERT INTO segments (job_id, idx, "start", "end", text,'
            " speaker, words_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        changed = conn.execute(
            "UPDATE jobs SET state = 'done', progress = 1,"
            " language = COALESCE(?, language), audio_seconds = ?,"
            " device_used = ?, message = ?, finished_at = ?"
            " WHERE id = ? AND state = 'running'",
            (language, audio_seconds, device_used, message, db.utcnow_iso(), job_id),
        ).rowcount
        if changed != 1:
            _rollback(conn)
            return False
        conn.execute("COMMIT")
        return True
    except BaseException:
        _rollback(conn)
        raise
    finally:
        conn.close()


def fail_job(job_id: str, message: str) -> bool:
    conn = _connect()
    try:
        changed = conn.execute(
            "UPDATE jobs SET state = 'failed', message = ?, finished_at = ?"
            " WHERE id = ? AND state IN ('queued', 'running')",
            (str(message)[:2000], db.utcnow_iso(), job_id),
        ).rowcount
        return changed == 1
    finally:
        conn.close()


def is_cancel_requested(job_id: str) -> bool:
    """True when the owner asked to stop, or the job no longer exists."""

    conn = _connect()
    try:
        row = conn.execute(
            "SELECT cancel_requested FROM jobs WHERE id = ?", (job_id,)
        ).fetchone()
        return row is None or bool(row[0])
    finally:
        conn.close()


def audio_path(job_id: str) -> Path | None:
    """The assembled audio file for a job, or None when it has no upload."""

    conn = _connect()
    try:
        row = conn.execute(
            "SELECT upload_id FROM jobs WHERE id = ?", (job_id,)
        ).fetchone()
    finally:
        conn.close()
    if row is None or not row[0]:
        return None
    try:
        return uploads.audio_file(load_config().incoming_dir, str(row[0]))
    except uploads.UploadPathError:
        return None


def mark_audio_deleted(job_id: str) -> None:
    conn = _connect()
    try:
        conn.execute(
            "UPDATE jobs SET audio_deleted_at = ? WHERE id = ?",
            (db.utcnow_iso(), job_id),
        )
    finally:
        conn.close()


def running_jobs() -> list[dict[str, Any]]:
    """Every job a previous worker left running (startup recovery)."""

    conn = _connect()
    try:
        rows = conn.execute("SELECT * FROM jobs WHERE state = 'running'").fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def requeue_job(job_id: str) -> bool:
    """Return a crashed job to the queue once, clearing its stale progress."""

    conn = _connect()
    try:
        changed = conn.execute(
            "UPDATE jobs SET state = 'queued', progress = 0, started_at = NULL,"
            " cancel_requested = 0, attempts = attempts + 1, message = ?"
            " WHERE id = ? AND state = 'running'",
            (REQUEUED_MESSAGE, job_id),
        ).rowcount
        return changed == 1
    finally:
        conn.close()


def requeue_for_gpu(job_id: str, message: str) -> bool:
    """Send a failed overflow job back to the GPU queue, never to Groq again."""

    conn = _connect()
    try:
        changed = conn.execute(
            "UPDATE jobs SET state = 'queued', progress = 0,"
            " started_at = NULL, allow_overflow = 0, overflow_attempted = 1,"
            " message = ? WHERE id = ? AND state = 'running'",
            (str(message)[:2000], job_id),
        ).rowcount
        return changed == 1
    finally:
        conn.close()


def cancel_running_job(job_id: str) -> bool:
    """Mark a running job cancelled after the worker saw the request."""

    conn = _connect()
    try:
        changed = conn.execute(
            "UPDATE jobs SET state = 'cancelled', message = NULL, finished_at = ?"
            " WHERE id = ? AND state = 'running'",
            (db.utcnow_iso(), job_id),
        ).rowcount
        return changed == 1
    finally:
        conn.close()


def referenced_upload_ids() -> set[str]:
    """Upload ids whose audio or chunks must not be swept as orphans."""

    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT upload_id FROM jobs"
            " WHERE upload_id IS NOT NULL"
            " AND state IN ('queued', 'running', 'fetching')"
            " UNION"
            " SELECT id FROM uploads WHERE state IN ('open', 'completing')"
        ).fetchall()
        return {str(row[0]) for row in rows if row[0]}
    finally:
        conn.close()
