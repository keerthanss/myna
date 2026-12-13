"""Bounded background pool that turns a direct link into a queued job.

A fetch never runs inside a request thread. The pool has a small, fixed number
of workers, so a slow host cannot exhaust the API's threadpool; links beyond the
global limit simply wait in the ``fetching`` state. Every fetch is bounded by an
overall wall-clock deadline and a minimum average throughput, and a cancelled
job breaks its connection promptly while it is resolving the host, connecting,
in the TLS handshake, waiting for headers or reading the body.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

from . import db, links, uploads

logger = logging.getLogger(__name__)

GENERIC_FAILURE = "the download failed"
CANCEL_CHECK_SECONDS = 0.5


def _failure_text(exc: BaseException) -> str:
    """An exception's text with any URL query string stripped, for logs."""

    return links.safe_url(str(exc))


class LinkFetchPool:
    """Runs link fetches on fixed threads and can be drained on shutdown."""

    def __init__(self, config) -> None:
        self.config = config
        self._executor = ThreadPoolExecutor(
            max_workers=max(1, config.max_link_fetches),
            thread_name_prefix="myna-link",
        )
        self._condition = threading.Condition()
        self._pending = 0
        self._closed = False
        self._stop = threading.Event()

    def submit(self, user_id: int, upload_id: str, job_id: str, url: str) -> None:
        with self._condition:
            if self._closed:
                raise RuntimeError("the link fetch pool is shutting down")
            self._pending += 1
            try:
                # Submitting while holding the lock means a concurrent shutdown
                # cannot close the executor between the check above and the
                # submit below, which would strand the pending counter.
                self._executor.submit(
                    self._run, user_id, upload_id, job_id, url
                )
            except RuntimeError:
                self._pending -= 1
                self._closed = True
                raise

    def _run(self, user_id: int, upload_id: str, job_id: str, url: str) -> None:
        try:
            process_link(
                self.config,
                user_id,
                upload_id,
                job_id,
                url,
                should_stop=self._stop.is_set,
            )
        except Exception as exc:
            logger.error(
                "link fetch for job %s failed: %s",
                job_id,
                type(exc).__name__,
            )
        finally:
            with self._condition:
                self._pending -= 1
                self._condition.notify_all()

    def wait(self, timeout: float | None = None) -> bool:
        """Block until every submitted fetch has finished; used by tests."""

        with self._condition:
            return self._condition.wait_for(lambda: self._pending == 0, timeout)

    def shutdown(self) -> None:
        """Stop every fetch promptly, including one blocked on a slow host.

        In-flight fetches are aborted through the same cancel path a student's
        cancel uses, so shutdown waits for a cancel poll (at most a socket
        timeout), not for the link deadline (thirty minutes by default).
        """

        with self._condition:
            self._closed = True
            self._stop.set()
        self._executor.shutdown(wait=True)


def _connect(config):
    return db.connect(config.db_path)


def _cancel_probe(config, user_id: int, job_id: str):
    """A cheap check the download loop can call to see if it is still wanted."""

    state = {"checked": 0.0, "cancelled": False}

    def cancelled() -> bool:
        moment = time.monotonic()
        if moment - state["checked"] < CANCEL_CHECK_SECONDS:
            return state["cancelled"]
        conn = _connect(config)
        try:
            state["cancelled"] = not db.is_fetching(conn, user_id, job_id)
        finally:
            conn.close()
        state["checked"] = moment
        return state["cancelled"]

    return cancelled


def _fail(config, user_id, upload_id, job_id, message):
    conn = _connect(config)
    try:
        db.fail_fetching_job(conn, user_id, job_id, message)
        db.mark_upload_abandoned(conn, user_id, upload_id)
        conn.commit()
    finally:
        conn.close()


def _safe_fail(config, user_id, upload_id, job_id, message):
    try:
        _fail(config, user_id, upload_id, job_id, message)
    except Exception as exc:
        logger.error(
            "could not record the failed fetch for job %s: %s",
            job_id,
            _failure_text(exc),
        )


def _discard(paths: list[Path]) -> None:
    for path in paths:
        uploads.unlink(path)


def process_link(
    config,
    user_id: int,
    upload_id: str,
    job_id: str,
    url: str,
    should_stop: Callable[[], bool] | None = None,
) -> None:
    """Fetch ``url`` into the upload's audio file and queue its job.

    Nothing becomes claimable until the file is in place and has been probed;
    any failure, including an unexpected one, marks the job failed, closes the
    upload and removes every partial file. A failure while recording that
    bookkeeping is logged; the leftover row and audio are then left to the
    stale-fetch sweep. ``should_stop`` ends a fetch when the pool is shutting
    down, through the same path a cancel takes.
    """

    probe = _cancel_probe(config, user_id, job_id)

    def should_cancel() -> bool:
        return (should_stop is not None and should_stop()) or probe()

    total = 0
    paths: list[Path] = []
    try:
        temporary = uploads.temp_file(config.incoming_dir, upload_id, "download")
        paths.append(temporary)
        destination = uploads.audio_file(config.incoming_dir, upload_id)
        paths.append(destination)
        total = links.fetch_direct_link(
            url,
            temporary,
            max_bytes=config.max_file_bytes,
            deadline_seconds=config.link_deadline_seconds,
            min_bytes_per_second=config.link_min_bytes_per_second,
            grace_seconds=config.link_throughput_grace_seconds,
            should_cancel=should_cancel,
        )
        os.replace(temporary, destination)
        seconds = uploads.probe_media(
            destination,
            config.max_duration_seconds,
            should_cancel=should_cancel,
        )
    except uploads.ProbeCancelled:
        _discard(paths)
        _safe_fail(
            config, user_id, upload_id, job_id, "the download was cancelled"
        )
        logger.info("link check for job %s was cancelled", job_id)
        return
    except (
        links.LinkRefused,
        links.LinkCancelled,
        uploads.MediaInvalid,
        uploads.DurationTooLong,
    ) as exc:
        _discard(paths)
        _safe_fail(config, user_id, upload_id, job_id, str(exc))
        logger.info("link fetch refused: %s", _failure_text(exc))
        return
    except Exception as exc:
        _discard(paths)
        _safe_fail(config, user_id, upload_id, job_id, GENERIC_FAILURE)
        logger.error(
            "link fetch failed: %s: %s", type(exc).__name__, _failure_text(exc)
        )
        return

    conn = _connect(config)
    try:
        outcome = db.complete_fetching_job(
            conn,
            user_id,
            upload_id,
            job_id,
            total,
            max_queued_jobs=config.max_queued_jobs,
            audio_seconds=seconds,
        )
    except Exception as exc:
        uploads.unlink(destination)
        _safe_fail(config, user_id, upload_id, job_id, GENERIC_FAILURE)
        logger.error(
            "could not queue link job %s: %s: %s",
            job_id,
            type(exc).__name__,
            _failure_text(exc),
        )
        return
    finally:
        conn.close()

    if outcome == "cancelled":
        removed = uploads.unlink(destination)
        conn = _connect(config)
        try:
            if removed:
                db.update_job(
                    conn, user_id, job_id, audio_deleted_at=db.utcnow_iso()
                )
            db.mark_upload_abandoned(conn, user_id, upload_id)
            conn.commit()
        finally:
            conn.close()
        logger.info("link job %s was cancelled before it finished", job_id)
        return
    if outcome == "capped":
        uploads.unlink(destination)
        logger.info("link job %s was over the queue cap", job_id)
        return
    logger.info("queued link job %s (%d bytes)", job_id, total)
