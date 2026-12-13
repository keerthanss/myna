"""Chunked upload storage, assembly, media probing and abandoned cleanup.

Every path here is built from a server-generated id and then resolved back
inside ``data\\hosted\\incoming`` before a file is touched, so a client-supplied
name can never escape the folder, not even through a symlink or a junction.
Chunk bodies are streamed to a temporary file, hashed, and only then renamed
into place, so a dropped request never leaves a half chunk recorded.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import AsyncIterable, Callable, Iterable

import av

from . import db

logger = logging.getLogger(__name__)

ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
LABEL_PATTERN = re.compile(r"^[a-z]{1,16}$")
AUDIO_SUFFIX = ".audio"
TEMP_INFIX = ".tmp-"
COPY_BLOCK_BYTES = 1024 * 1024
ABANDONED_AFTER = timedelta(hours=24)
COMPLETING_AFTER = timedelta(hours=1)
STALE_TEMP_AFTER = timedelta(hours=1)
STALE_TEMP_LABELS = ("assemble", "chunk", "download")
PROBE_DEADLINE_SECONDS = 15 * 60
COMPLETING_HEARTBEAT_SECONDS = 60


class UploadPathError(ValueError):
    """A path built from an id would leave the incoming folder."""


class MissingChunks(ValueError):
    def __init__(self, missing: Iterable[int]) -> None:
        self.missing = tuple(missing)
        shown = ", ".join(str(index) for index in self.missing[:10])
        super().__init__(f"missing chunks: {shown}")


class ChunkTooLarge(ValueError):
    pass


class FileTooLarge(ValueError):
    pass


class MediaInvalid(ValueError):
    pass


class ChunkCorrupt(ValueError):
    def __init__(self, index: int) -> None:
        self.index = index
        super().__init__(
            f"stored chunk {index} does not match its recorded hash;"
            " please upload it again"
        )


class DurationTooLong(ValueError):
    def __init__(self, seconds: float, limit: int) -> None:
        self.seconds = seconds
        self.limit = limit
        super().__init__(
            f"the recording is {seconds:.0f} seconds long; the limit is"
            f" {limit} seconds"
        )


class ProbeCancelled(ValueError):
    """The media check stopped because its download was cancelled."""


def new_id() -> str:
    """A server-generated id that is safe to use as a single path component."""

    return secrets.token_hex(16)


def is_valid_id(value: object) -> bool:
    return isinstance(value, str) and bool(ID_PATTERN.fullmatch(value))


def _contained(base: Path, candidate: Path) -> Path:
    """Resolve ``candidate`` and refuse it unless it stays inside ``base``."""

    resolved_base = base.resolve()
    resolved = candidate.resolve()
    try:
        resolved.relative_to(resolved_base)
    except ValueError as exc:
        raise UploadPathError("path leaves the incoming folder") from exc
    return resolved


def upload_dir(incoming_dir: Path, upload_id: str) -> Path:
    if not is_valid_id(upload_id):
        raise UploadPathError("invalid upload id")
    return _contained(Path(incoming_dir), Path(incoming_dir) / upload_id)


def audio_file(incoming_dir: Path, upload_id: str) -> Path:
    if not is_valid_id(upload_id):
        raise UploadPathError("invalid upload id")
    return _contained(
        Path(incoming_dir), Path(incoming_dir) / f"{upload_id}{AUDIO_SUFFIX}"
    )


def _index_text(index: object) -> str:
    if isinstance(index, bool) or not isinstance(index, int) or index < 0:
        raise UploadPathError("invalid chunk index")
    return str(index)


def chunk_file(incoming_dir: Path, upload_id: str, index: int) -> Path:
    directory = upload_dir(incoming_dir, upload_id)
    return _contained(directory, directory / f"{_index_text(index)}.part")


def temp_file(incoming_dir: Path, upload_id: str, label: str) -> Path:
    """A unique temporary name the server chose, never the client."""

    if not LABEL_PATTERN.fullmatch(label):
        raise UploadPathError("invalid temporary label")
    if not is_valid_id(upload_id):
        raise UploadPathError("invalid upload id")
    name = f"{upload_id}{TEMP_INFIX}{label}-{secrets.token_hex(8)}"
    return _contained(Path(incoming_dir), Path(incoming_dir) / name)


def unlink(path: Path) -> bool:
    """Remove a file; True when it is gone, False when removal failed."""

    try:
        path.unlink()
    except FileNotFoundError:
        return True
    except OSError:
        logger.warning("could not remove %s", path)
        return False
    return True


class CompletionHeartbeat:
    """Keep a ``completing`` upload fresh while it is assembled and probed.

    Assembly and the media probe can legitimately outlast ``COMPLETING_AFTER``
    on a very large recording. Without a heartbeat the stale-completion sweep
    would abandon the upload mid-flight and delete the chunks being read, so the
    request refreshes ``updated_at`` from a small background thread until it
    finishes.
    """

    def __init__(
        self,
        db_path,
        user_id: int,
        upload_id: str,
        interval_seconds: float = COMPLETING_HEARTBEAT_SECONDS,
    ) -> None:
        self.db_path = db_path
        self.user_id = user_id
        self.upload_id = upload_id
        self.interval_seconds = interval_seconds
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name="myna-upload-heartbeat", daemon=True
        )

    def __enter__(self) -> "CompletionHeartbeat":
        self._thread.start()
        return self

    def __exit__(self, *exc_info) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _beat(self) -> None:
        conn = db.connect(self.db_path)
        try:
            conn.execute(
                "UPDATE uploads SET updated_at = ?"
                " WHERE id = ? AND user_id = ? AND state = 'completing'",
                (db.utcnow_iso(), self.upload_id, self.user_id),
            )
            conn.commit()
        except sqlite3.Error:
            logger.warning("could not refresh upload %s", self.upload_id)
        finally:
            conn.close()

    def _run(self) -> None:
        while not self._stop.wait(self.interval_seconds):
            self._beat()


async def write_chunk(
    stream: AsyncIterable[bytes], destination: Path, max_bytes: int
) -> tuple[int, str]:
    """Stream one chunk to a temporary file, returning its size and SHA-256."""

    destination.parent.mkdir(parents=True, exist_ok=True)
    hasher = hashlib.sha256()
    size = 0
    try:
        with destination.open("wb") as handle:
            async for block in stream:
                if not block:
                    continue
                size += len(block)
                if size > max_bytes:
                    raise ChunkTooLarge(
                        f"chunk must not exceed {max_bytes} bytes"
                    )
                hasher.update(block)
                handle.write(block)
    except BaseException:
        unlink(destination)
        raise
    return size, hasher.hexdigest()


def install_chunk(
    temporary: Path, incoming_dir: Path, upload_id: str, index: int
) -> Path:
    """Rename a finished temporary chunk into place, retrying briefly.

    Windows can refuse the rename while another handle still has the file open;
    a few short retries turn that transient error into a success.
    """

    destination = chunk_file(incoming_dir, upload_id, index)
    destination.parent.mkdir(parents=True, exist_ok=True)
    last_error: OSError | None = None
    for attempt in range(6):
        try:
            os.replace(temporary, destination)
            return destination
        except OSError as exc:
            last_error = exc
            time.sleep(0.05 * (attempt + 1))
    assert last_error is not None
    raise last_error


def assemble(
    incoming_dir: Path,
    upload_id: str,
    chunk_count: int,
    max_file_bytes: int,
    expected_hashes: dict[int, str] | None = None,
) -> tuple[Path, int]:
    """Concatenate chunks 0..count-1 into the upload's audio file, streamed.

    Each chunk is hashed while it is copied; a chunk whose bytes differ from the
    digest recorded when it arrived aborts the assembly instead of producing a
    silently corrupt file.
    """

    paths = [chunk_file(incoming_dir, upload_id, index) for index in range(chunk_count)]
    expected = expected_hashes or {}
    missing = [index for index, path in enumerate(paths) if not path.is_file()]
    if missing:
        raise MissingChunks(missing)

    destination = audio_file(incoming_dir, upload_id)
    temporary = temp_file(incoming_dir, upload_id, "assemble")
    total = 0
    try:
        with temporary.open("wb") as output:
            for index, path in enumerate(paths):
                hasher = hashlib.sha256()
                with path.open("rb") as source:
                    while True:
                        block = source.read(COPY_BLOCK_BYTES)
                        if not block:
                            break
                        total += len(block)
                        if total > max_file_bytes:
                            raise FileTooLarge(
                                f"file must not exceed {max_file_bytes} bytes"
                            )
                        hasher.update(block)
                        output.write(block)
                wanted = expected.get(index)
                if wanted is not None and hasher.hexdigest() != wanted:
                    raise ChunkCorrupt(index)
        os.replace(temporary, destination)
    except BaseException:
        unlink(temporary)
        raise
    return destination, total


def _container_seconds(container: av.container.InputContainer) -> float | None:
    """The longest duration any header claims; any could understate the real one."""

    values: list[float] = []
    if container.duration is not None:
        values.append(float(container.duration) / av.time_base)
    for stream in container.streams:
        if stream.duration is not None and stream.time_base is not None:
            values.append(float(stream.duration * stream.time_base))
    return max(values) if values else None


def _demux_seconds(
    container: av.container.InputContainer,
    limit: float,
    deadline: float | None,
    should_cancel: Callable[[], bool] | None = None,
) -> float | None:
    """Measure the real end time by reading packet timestamps, without decoding."""

    longest = 0.0
    seen = False
    for packet in container.demux():
        # Checked before the packet filters so a stream of packets without
        # timestamps cannot spin here past the deadline or a cancel.
        if deadline is not None and time.monotonic() > deadline:
            raise MediaInvalid(
                "this recording is too long to verify in reasonable time"
            )
        if should_cancel is not None and should_cancel():
            raise ProbeCancelled("the media check was cancelled")
        if packet.stream.type not in ("audio", "video") or packet.time_base is None:
            continue
        if packet.pts is None:
            continue
        start = float(packet.pts * packet.time_base)
        end = start + float((packet.duration or 0) * packet.time_base)
        seen = True
        if end > longest:
            longest = end
        if longest > limit:
            return longest
    return longest if seen else None


def probe_media(
    path: Path,
    max_duration_seconds: int,
    deadline_seconds: float = PROBE_DEADLINE_SECONDS,
    should_cancel: Callable[[], bool] | None = None,
) -> float:
    """Check PyAV can read ``path`` and return its measured duration.

    Header durations are trusted only when the packet timestamps agree; a file
    whose duration cannot be measured at all is refused, so a raw or lying
    header cannot slip past the duration cap. ``should_cancel`` stops the
    packet walk promptly when the download is cancelled or the pool shuts down.
    """

    deadline = time.monotonic() + deadline_seconds
    try:
        with av.open(str(path), options={"protocol_whitelist": "file"}) as container:
            if not any(
                stream.type in ("audio", "video") for stream in container.streams
            ):
                raise MediaInvalid("the file has no audio or video stream")
            metadata = _container_seconds(container)
            if metadata is not None and metadata > max_duration_seconds:
                raise DurationTooLong(metadata, max_duration_seconds)
            measured = _demux_seconds(
                container, max_duration_seconds, deadline, should_cancel
            )
    except MediaInvalid:
        raise
    except DurationTooLong:
        raise
    except (av.error.FFmpegError, OSError, EOFError) as exc:
        raise MediaInvalid(
            "the file is not audio or video this server can read"
        ) from exc
    if measured is None:
        raise MediaInvalid(
            "the recording's duration could not be determined; refusing it"
        )
    seconds = max(metadata or 0.0, measured or 0.0)
    if seconds > max_duration_seconds:
        raise DurationTooLong(seconds, max_duration_seconds)
    return seconds


def remove_chunks(incoming_dir: Path, upload_id: str) -> None:
    directory = upload_dir(incoming_dir, upload_id)
    if directory.is_dir():
        shutil.rmtree(directory)


def remove_upload_files(incoming_dir: Path, upload_id: str) -> None:
    """Remove every file an upload owns: its chunk folder and temp files.

    Only this upload's server-generated name is matched, and every path goes
    through the same containment checks as the rest of this module.
    """

    remove_chunks(incoming_dir, upload_id)
    root = _contained(Path(incoming_dir), Path(incoming_dir))
    prefix = f"{upload_id}{TEMP_INFIX}"
    for entry in root.iterdir():
        if entry.name.startswith(prefix):
            unlink(entry)


def cleanup_abandoned(
    conn, incoming_dir: Path, now: datetime | None = None
) -> list[str]:
    """Mark untouched open uploads abandoned and drop their chunk folders."""

    moment = now or datetime.now(timezone.utc)
    cutoff = db.to_iso(moment - ABANDONED_AFTER)
    stamp = db.to_iso(moment)
    rows = conn.execute(
        "SELECT id FROM uploads WHERE state = 'open' AND updated_at < ?",
        (cutoff,),
    ).fetchall()
    abandoned: list[str] = []
    for row in rows:
        upload_id = str(row["id"])
        with db.transaction(conn):
            # Claim the row before touching its files, and re-check its age
            # under the write lock, so an upload that a request touched or
            # claimed between the scan and now keeps its chunks.
            cursor = conn.execute(
                "UPDATE uploads SET state = 'abandoned', updated_at = ?"
                " WHERE id = ? AND state = 'open' AND updated_at < ?",
                (stamp, upload_id, cutoff),
            )
            if cursor.rowcount != 1:
                continue
        # The row is abandoned now, so no request can touch its files; removing
        # them outside the transaction keeps other writers off the file I/O.
        try:
            remove_chunks(incoming_dir, upload_id)
        except (UploadPathError, OSError):
            logger.warning("could not remove chunks for upload %s", upload_id)
        abandoned.append(upload_id)
    return abandoned


def cleanup_stale_completions(
    conn, incoming_dir: Path, now: datetime | None = None
) -> list[str]:
    """Abandon uploads stuck in ``completing`` and remove their files.

    The ``open`` to ``completing`` transition happens before assembly and media
    probing, so a process death there leaves an upload that no route can ever
    finish again. Once it has been stuck longer than ``COMPLETING_AFTER`` the
    sweep abandons it and drops the chunk folder and any partial assembled
    file, so the upload's state tells the student what happened. A live
    completion refreshes ``updated_at`` through ``CompletionHeartbeat``, so a
    legitimately slow assembly is not mistaken for a crash.
    """

    moment = now or datetime.now(timezone.utc)
    cutoff = db.to_iso(moment - COMPLETING_AFTER)
    stamp = db.to_iso(moment)
    rows = conn.execute(
        "SELECT id FROM uploads WHERE state = 'completing' AND updated_at < ?",
        (cutoff,),
    ).fetchall()
    abandoned: list[str] = []
    for row in rows:
        upload_id = str(row["id"])
        with db.transaction(conn):
            # Claim the row before touching its files, and re-check its age
            # under the write lock: a completion that is still running keeps
            # the stamp fresh through ``CompletionHeartbeat``, so refusing to
            # claim it here is what stops a slow assembly from being gutted.
            cursor = conn.execute(
                "UPDATE uploads SET state = 'abandoned', updated_at = ?"
                " WHERE id = ? AND state = 'completing' AND updated_at < ?",
                (stamp, upload_id, cutoff),
            )
            if cursor.rowcount != 1:
                continue
        # The row is abandoned now, so no request can touch its files; removing
        # them outside the transaction keeps other writers off the file I/O.
        try:
            remove_chunks(incoming_dir, upload_id)
        except (UploadPathError, OSError):
            logger.warning("could not remove chunks for upload %s", upload_id)
        try:
            unlink(audio_file(incoming_dir, upload_id))
        except UploadPathError:
            pass
        abandoned.append(upload_id)
    return abandoned


def cleanup_stale_fetches(
    conn,
    incoming_dir: Path | None = None,
    now: datetime | None = None,
    older_than: timedelta | None = ABANDONED_AFTER,
) -> list[str]:
    """Fail link jobs left ``fetching`` and remove their half-written audio.

    ``older_than=None`` fails every fetching job, whatever its age; the
    startup sweep uses that because no fetch can survive a restart.
    """

    moment = now or datetime.now(timezone.utc)
    stamp = db.to_iso(moment)
    if older_than is None:
        rows = conn.execute(
            "SELECT id, upload_id FROM jobs WHERE state = 'fetching'"
        ).fetchall()
    else:
        cutoff = db.to_iso(moment - older_than)
        rows = conn.execute(
            "SELECT id, upload_id FROM jobs"
            " WHERE state = 'fetching' AND created_at < ?",
            (cutoff,),
        ).fetchall()
    failed: list[str] = []
    for row in rows:
        job_id = str(row["id"])
        with db.transaction(conn):
            # Only the sweep that actually fails the job may remove its audio:
            # a fetch that finished its download while the rows were being
            # scanned must keep the file its queued job now owns.
            cursor = conn.execute(
                "UPDATE jobs SET state = 'failed', message = ?, finished_at = ?"
                " WHERE id = ? AND state = 'fetching'",
                ("the download did not finish", stamp, job_id),
            )
            if cursor.rowcount != 1:
                continue
            upload_id = row["upload_id"]
            if upload_id:
                conn.execute(
                    "UPDATE uploads SET state = 'abandoned', updated_at = ?"
                    " WHERE id = ? AND state = 'open'",
                    (stamp, str(upload_id)),
                )
        # The row is failed now, so no fetch can claim the file again; removing
        # it outside the transaction keeps other writers off the file I/O.
        if upload_id and incoming_dir is not None:
            try:
                unlink(audio_file(Path(incoming_dir), str(upload_id)))
            except UploadPathError:
                pass
        failed.append(job_id)
    return failed


def cleanup_stale_temps(
    incoming_dir: Path,
    now: datetime | None = None,
    older_than: timedelta = STALE_TEMP_AFTER,
) -> list[str]:
    """Remove crash-leftover temporary files directly inside the incoming root."""

    moment = now or datetime.now(timezone.utc)
    cutoff = (moment - older_than).timestamp()
    removed: list[str] = []
    try:
        entries = list(Path(incoming_dir).iterdir())
    except FileNotFoundError:
        return removed
    for entry in entries:
        name = entry.name
        if not any(f"{TEMP_INFIX}{label}-" in name for label in STALE_TEMP_LABELS):
            continue
        try:
            if not entry.is_file() or entry.stat().st_mtime > cutoff:
                continue
        except OSError:
            continue
        unlink(entry)
        removed.append(name)
    return removed


class CleanupThread:
    """Runs the abandoned-upload and stale-temp sweeps every interval."""

    def __init__(
        self, config, interval_seconds: float = 3600, on_abandoned=None
    ) -> None:
        self.config = config
        self.interval_seconds = interval_seconds
        self.on_abandoned = on_abandoned
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name="myna-upload-cleanup", daemon=True
        )

    def start(self) -> "CleanupThread":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stop.wait(self.interval_seconds):
            self.run_once()

    def run_once(self, fail_all_fetches: bool = False) -> None:
        try:
            conn = db.connect(self.config.db_path)
            try:
                abandoned = cleanup_abandoned(conn, self.config.incoming_dir)
                abandoned += cleanup_stale_completions(
                    conn, self.config.incoming_dir
                )
                if self.on_abandoned is not None:
                    for upload_id in abandoned:
                        self.on_abandoned(upload_id)
                cleanup_stale_temps(self.config.incoming_dir)
                cleanup_stale_fetches(
                    conn,
                    self.config.incoming_dir,
                    older_than=None if fail_all_fetches else ABANDONED_AFTER,
                )
            finally:
                conn.close()
        except Exception:
            logger.exception("upload cleanup failed")
