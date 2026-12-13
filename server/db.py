"""SQLite storage for the hosted server.

The schema covers the whole MVP so later milestones only add code. Every table
that holds user data is reachable from a ``user_id`` and cascades on user
deletion. Query helpers take the owner's ``user_id`` and filter by it; no
helper fetches a job, upload, segment or token by id alone.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

SCHEMA_VERSION = 5

QUEUE_FULL_MESSAGE = "Too many queued jobs. Wait for one to finish."

SCHEMA_SQL = """
CREATE TABLE users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL COLLATE NOCASE UNIQUE,
    pw_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE INDEX sessions_user_id ON sessions(user_id);

CREATE TABLE api_tokens (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at TEXT
);
CREATE INDEX api_tokens_user_id ON api_tokens(user_id);

CREATE TABLE uploads (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    source TEXT NOT NULL CHECK (source IN ('file', 'link', 'room', 'tab')),
    model TEXT NOT NULL,
    language TEXT,
    title TEXT,
    state TEXT NOT NULL DEFAULT 'open'
        CHECK (state IN ('open', 'completing', 'complete', 'abandoned')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    total_bytes INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX uploads_user_id ON uploads(user_id, created_at);

CREATE TABLE upload_chunks (
    upload_id TEXT NOT NULL REFERENCES uploads(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,
    size INTEGER NOT NULL,
    sha256 TEXT,
    PRIMARY KEY (upload_id, idx)
);

CREATE TABLE jobs (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    upload_id TEXT REFERENCES uploads(id) ON DELETE CASCADE,
    title TEXT,
    source TEXT NOT NULL CHECK (source IN ('file', 'link', 'room', 'tab')),
    model TEXT NOT NULL,
    language TEXT,
    state TEXT NOT NULL DEFAULT 'queued'
        CHECK (state IN (
            'queued', 'fetching', 'running', 'done', 'failed', 'cancelled')),
    progress REAL NOT NULL DEFAULT 0,
    message TEXT,
    device_used TEXT,
    audio_seconds REAL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    audio_deleted_at TEXT
);
CREATE INDEX jobs_user_id ON jobs(user_id, created_at);
CREATE INDEX jobs_state ON jobs(state, created_at);

CREATE TABLE segments (
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,
    "start" REAL NOT NULL,
    "end" REAL NOT NULL,
    text TEXT NOT NULL,
    speaker TEXT,
    words_json TEXT,
    PRIMARY KEY (job_id, idx)
);

CREATE VIRTUAL TABLE segments_fts USING fts5(
    text,
    content='segments',
    content_rowid='rowid',
    tokenize='unicode61'
);

CREATE TRIGGER segments_ai AFTER INSERT ON segments BEGIN
    INSERT INTO segments_fts(rowid, text) VALUES (new.rowid, new.text);
END;

CREATE TRIGGER segments_ad AFTER DELETE ON segments BEGIN
    INSERT INTO segments_fts(segments_fts, rowid, text)
        VALUES ('delete', old.rowid, old.text);
END;

CREATE TRIGGER segments_au AFTER UPDATE ON segments BEGIN
    INSERT INTO segments_fts(segments_fts, rowid, text)
        VALUES ('delete', old.rowid, old.text);
    INSERT INTO segments_fts(rowid, text) VALUES (new.rowid, new.text);
END;
"""

MIGRATIONS: dict[int, str] = {
    1: SCHEMA_SQL,
    2: """
ALTER TABLE uploads ADD COLUMN expected_speakers INTEGER NOT NULL DEFAULT 0;
ALTER TABLE jobs ADD COLUMN cancel_requested INTEGER NOT NULL DEFAULT 0;
""",
    3: """
CREATE TABLE jobs_new (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    upload_id TEXT REFERENCES uploads(id) ON DELETE CASCADE,
    title TEXT,
    source TEXT NOT NULL CHECK (source IN ('file', 'link', 'room', 'tab')),
    model TEXT NOT NULL,
    language TEXT,
    state TEXT NOT NULL DEFAULT 'queued' CHECK (state IN (
        'queued', 'fetching', 'running', 'done', 'failed', 'cancelled')),
    progress REAL NOT NULL DEFAULT 0,
    message TEXT,
    device_used TEXT,
    audio_seconds REAL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    audio_deleted_at TEXT,
    cancel_requested INTEGER NOT NULL DEFAULT 0
);
INSERT INTO jobs_new SELECT id, user_id, upload_id, title, source, model,
    language, state, progress, message, device_used, audio_seconds, created_at,
    started_at, finished_at, audio_deleted_at, cancel_requested FROM jobs;
DROP TABLE jobs;
ALTER TABLE jobs_new RENAME TO jobs;
CREATE INDEX jobs_user_id ON jobs(user_id, created_at);
CREATE INDEX jobs_state ON jobs(state, created_at);
""",
    4: """
CREATE TABLE uploads_new (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    source TEXT NOT NULL CHECK (source IN ('file', 'link', 'room', 'tab')),
    model TEXT NOT NULL,
    language TEXT,
    title TEXT,
    expected_speakers INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'open'
        CHECK (state IN ('open', 'completing', 'complete', 'abandoned')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    total_bytes INTEGER NOT NULL DEFAULT 0
);
INSERT INTO uploads_new (id, user_id, source, model, language, title,
    expected_speakers, state, created_at, updated_at, total_bytes)
SELECT id, user_id, source, model, language, title, expected_speakers,
    state, created_at, updated_at, total_bytes FROM uploads;
DROP TABLE uploads;
ALTER TABLE uploads_new RENAME TO uploads;
CREATE INDEX uploads_user_id ON uploads(user_id, created_at);
""",
    5: """
ALTER TABLE jobs ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0;
""",
}


# Columns added after the MVP schema without changing PRAGMA user_version,
# which existing databases and tests pin to 5. They are applied idempotently
# so a fresh database and an upgraded one look the same.
OVERLAY_COLUMNS = (
    ("uploads", "allow_overflow", "INTEGER NOT NULL DEFAULT 0"),
    ("jobs", "allow_overflow", "INTEGER NOT NULL DEFAULT 0"),
    ("jobs", "overflow_attempted", "INTEGER NOT NULL DEFAULT 0"),
)


def _ensure_overlay_columns(conn: sqlite3.Connection) -> None:
    for table, column, declaration in OVERLAY_COLUMNS:
        existing = {
            str(row[1])
            for row in conn.execute(f"PRAGMA table_info({table})")
        }
        if column not in existing:
            conn.execute(
                f"ALTER TABLE {table} ADD COLUMN {column} {declaration}"
            )


def utcnow_iso() -> str:
    return to_iso(datetime.now(timezone.utc))


def to_iso(moment: datetime) -> str:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path: str | Path) -> sqlite3.Connection:
    """Open a connection with WAL, foreign keys and row access by name."""

    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init_db(conn: sqlite3.Connection) -> int:
    """Apply pending migrations and return the resulting schema version."""

    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    for target in sorted(MIGRATIONS):
        if version < target:
            conn.execute("PRAGMA foreign_keys=OFF")
            try:
                conn.executescript(MIGRATIONS[target])
            finally:
                conn.execute("PRAGMA foreign_keys=ON")
            version = target
    _ensure_overlay_columns(conn)
    conn.execute(f"PRAGMA user_version = {version}")
    conn.commit()
    return version


def schema_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


@contextmanager
def transaction(conn: sqlite3.Connection):
    """Run a block in one ``BEGIN IMMEDIATE`` transaction on ``conn``.

    Holding the write lock for the whole read-check-write sequence is what makes
    per-user limits and chunk bookkeeping safe with concurrent requests.
    """

    previous = conn.isolation_level
    conn.isolation_level = None
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.isolation_level = previous


# --- users -----------------------------------------------------------------


def create_user(
    conn: sqlite3.Connection, username: str, pw_hash: str, now: str | None = None
) -> int:
    cursor = conn.execute(
        "INSERT INTO users (username, pw_hash, created_at) VALUES (?, ?, ?)",
        (username, pw_hash, now or utcnow_iso()),
    )
    conn.commit()
    return int(cursor.lastrowid)


def get_user(conn: sqlite3.Connection, user_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT id, username, created_at FROM users WHERE id = ?", (user_id,)
    ).fetchone()


def get_user_by_username(conn: sqlite3.Connection, username: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT id, username, pw_hash, created_at FROM users WHERE username = ?",
        (username,),
    ).fetchone()


def set_password(
    conn: sqlite3.Connection, user_id: int, pw_hash: str
) -> bool:
    cursor = conn.execute(
        "UPDATE users SET pw_hash = ? WHERE id = ?", (pw_hash, user_id)
    )
    conn.commit()
    return cursor.rowcount == 1


def list_users(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, username, created_at FROM users ORDER BY username"
    ).fetchall()


def delete_user(conn: sqlite3.Connection, user_id: int) -> bool:
    cursor = conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
    conn.commit()
    return cursor.rowcount == 1


# --- sessions --------------------------------------------------------------


def create_session(
    conn: sqlite3.Connection,
    user_id: int,
    token_hash: str,
    expires_at: str,
    now: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO sessions (token_hash, user_id, created_at, expires_at)"
        " VALUES (?, ?, ?, ?)",
        (token_hash, user_id, now or utcnow_iso(), expires_at),
    )
    conn.commit()


def session_user(
    conn: sqlite3.Connection, token_hash: str, now: str | None = None
) -> sqlite3.Row | None:
    """Resolve a session token to its owner; expired sessions do not match."""

    return conn.execute(
        "SELECT u.id AS id, u.username AS username"
        " FROM sessions s JOIN users u ON u.id = s.user_id"
        " WHERE s.token_hash = ? AND s.expires_at > ?",
        (token_hash, now or utcnow_iso()),
    ).fetchone()


def delete_session(conn: sqlite3.Connection, token_hash: str) -> bool:
    cursor = conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
    conn.commit()
    return cursor.rowcount == 1


def delete_expired_sessions(
    conn: sqlite3.Connection, now: str | None = None
) -> int:
    cursor = conn.execute(
        "DELETE FROM sessions WHERE expires_at <= ?", (now or utcnow_iso(),)
    )
    conn.commit()
    return cursor.rowcount


def delete_user_sessions(conn: sqlite3.Connection, user_id: int) -> int:
    """Delete every session of ``user_id`` (used when a password changes)."""

    cursor = conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
    conn.commit()
    return cursor.rowcount


# --- API tokens ------------------------------------------------------------


def create_api_token(
    conn: sqlite3.Connection,
    user_id: int,
    name: str,
    token_hash: str,
    now: str | None = None,
) -> int:
    cursor = conn.execute(
        "INSERT INTO api_tokens (user_id, name, token_hash, created_at)"
        " VALUES (?, ?, ?, ?)",
        (user_id, name, token_hash, now or utcnow_iso()),
    )
    conn.commit()
    return int(cursor.lastrowid)


def list_api_tokens(conn: sqlite3.Connection, user_id: int) -> list[sqlite3.Row]:
    """Tokens owned by ``user_id``; never includes the token or its hash."""

    return conn.execute(
        "SELECT id, name, created_at, last_used_at, revoked_at"
        " FROM api_tokens WHERE user_id = ? ORDER BY created_at DESC, id DESC",
        (user_id,),
    ).fetchall()


def token_user(
    conn: sqlite3.Connection, token_hash: str
) -> sqlite3.Row | None:
    """Resolve a personal token to its owner; revoked tokens do not match."""

    return conn.execute(
        "SELECT t.id AS token_id, u.id AS id, u.username AS username"
        " FROM api_tokens t JOIN users u ON u.id = t.user_id"
        " WHERE t.token_hash = ? AND t.revoked_at IS NULL",
        (token_hash,),
    ).fetchone()


def touch_api_token(
    conn: sqlite3.Connection, user_id: int, token_id: int, now: str | None = None
) -> None:
    conn.execute(
        "UPDATE api_tokens SET last_used_at = ? WHERE id = ? AND user_id = ?",
        (now or utcnow_iso(), token_id, user_id),
    )
    conn.commit()


def revoke_api_token(
    conn: sqlite3.Connection, user_id: int, token_id: int, now: str | None = None
) -> bool:
    """Revoke one of ``user_id``'s tokens; another user's id counts as absent."""

    cursor = conn.execute(
        "UPDATE api_tokens SET revoked_at = COALESCE(revoked_at, ?)"
        " WHERE id = ? AND user_id = ?",
        (now or utcnow_iso(), token_id, user_id),
    )
    conn.commit()
    return cursor.rowcount == 1


def revoke_user_api_tokens(
    conn: sqlite3.Connection, user_id: int, now: str | None = None
) -> int:
    """Revoke every still-valid token of ``user_id``."""

    cursor = conn.execute(
        "UPDATE api_tokens SET revoked_at = COALESCE(revoked_at, ?)"
        " WHERE user_id = ? AND revoked_at IS NULL",
        (now or utcnow_iso(), user_id),
    )
    conn.commit()
    return cursor.rowcount


# --- uploads ---------------------------------------------------------------


def insert_upload(
    conn: sqlite3.Connection,
    user_id: int,
    upload_id: str,
    source: str,
    model: str,
    language: str | None = None,
    title: str | None = None,
    expected_speakers: int = 0,
    allow_overflow: bool = False,
    now: str | None = None,
) -> str:
    """Insert an open upload without committing; the caller owns the transaction."""

    stamp = now or utcnow_iso()
    conn.execute(
        "INSERT INTO uploads (id, user_id, source, model, language, title,"
        " expected_speakers, allow_overflow, state, created_at, updated_at,"
        " total_bytes)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, 0)",
        (
            upload_id,
            user_id,
            source,
            model,
            language,
            title,
            expected_speakers,
            1 if allow_overflow else 0,
            stamp,
            stamp,
        ),
    )
    return upload_id


def create_upload(
    conn: sqlite3.Connection,
    user_id: int,
    upload_id: str,
    source: str,
    model: str,
    language: str | None = None,
    title: str | None = None,
    expected_speakers: int = 0,
    allow_overflow: bool = False,
    now: str | None = None,
) -> str:
    upload_id = insert_upload(
        conn, user_id, upload_id, source, model, language=language,
        title=title, expected_speakers=expected_speakers,
        allow_overflow=allow_overflow, now=now,
    )
    conn.commit()
    return upload_id


def get_upload(
    conn: sqlite3.Connection, user_id: int, upload_id: str
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM uploads WHERE id = ? AND user_id = ?", (upload_id, user_id)
    ).fetchone()


def list_uploads(
    conn: sqlite3.Connection, user_id: int, limit: int = 50
) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM uploads WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
        (user_id, limit),
    ).fetchall()


def update_upload(
    conn: sqlite3.Connection,
    user_id: int,
    upload_id: str,
    now: str | None = None,
    **fields: Any,
) -> bool:
    allowed = {"title", "language", "state", "model", "total_bytes"}
    unknown = set(fields) - allowed
    if unknown:
        raise ValueError(f"cannot update upload fields: {sorted(unknown)}")
    if not fields:
        return get_upload(conn, user_id, upload_id) is not None
    assignments = ", ".join(f"{name} = ?" for name in fields)
    values = list(fields.values())
    cursor = conn.execute(
        f"UPDATE uploads SET {assignments}, updated_at = ?"
        " WHERE id = ? AND user_id = ?",
        (*values, now or utcnow_iso(), upload_id, user_id),
    )
    conn.commit()
    return cursor.rowcount == 1


def begin_upload_completion(
    conn: sqlite3.Connection,
    user_id: int,
    upload_id: str,
    now: str | None = None,
) -> bool:
    """Atomically claim an open upload for assembly; one caller wins."""

    with transaction(conn):
        cursor = conn.execute(
            "UPDATE uploads SET state = 'completing', updated_at = ?"
            " WHERE id = ? AND user_id = ? AND state = 'open'",
            (now or utcnow_iso(), upload_id, user_id),
        )
    return cursor.rowcount == 1


def mark_upload_complete(
    conn: sqlite3.Connection,
    user_id: int,
    upload_id: str,
    total_bytes: int,
    from_state: str = "open",
    now: str | None = None,
) -> bool:
    """Move a claimed upload to complete; no commit, so a caller can batch it."""

    cursor = conn.execute(
        "UPDATE uploads SET state = 'complete', total_bytes = ?, updated_at = ?"
        " WHERE id = ? AND user_id = ? AND state = ?",
        (total_bytes, now or utcnow_iso(), upload_id, user_id, from_state),
    )
    return cursor.rowcount == 1


def mark_upload_open(
    conn: sqlite3.Connection,
    user_id: int,
    upload_id: str,
    now: str | None = None,
) -> bool:
    """Undo a failed completion, so the upload can be retried."""

    cursor = conn.execute(
        "UPDATE uploads SET state = 'open', updated_at = ?"
        " WHERE id = ? AND user_id = ? AND state = 'completing'",
        (now or utcnow_iso(), upload_id, user_id),
    )
    conn.commit()
    return cursor.rowcount == 1


def mark_upload_abandoned(
    conn: sqlite3.Connection,
    user_id: int,
    upload_id: str,
    now: str | None = None,
) -> bool:
    """Close an open upload without committing, so it stops counting toward caps."""

    cursor = conn.execute(
        "UPDATE uploads SET state = 'abandoned', updated_at = ?"
        " WHERE id = ? AND user_id = ? AND state = 'open'",
        (now or utcnow_iso(), upload_id, user_id),
    )
    return cursor.rowcount == 1


def add_upload_chunk(
    conn: sqlite3.Connection,
    user_id: int,
    upload_id: str,
    idx: int,
    size: int,
    sha256: str | None = None,
) -> bool:
    """Record a chunk for one of ``user_id``'s uploads; writes are idempotent."""

    if get_upload(conn, user_id, upload_id) is None:
        return False
    conn.execute(
        "INSERT INTO upload_chunks (upload_id, idx, size, sha256)"
        " VALUES (?, ?, ?, ?)"
        " ON CONFLICT(upload_id, idx) DO UPDATE SET size = excluded.size,"
        " sha256 = excluded.sha256",
        (upload_id, idx, size, sha256),
    )
    conn.execute(
        "UPDATE uploads SET updated_at = ?, total_bytes ="
        " (SELECT COALESCE(SUM(size), 0) FROM upload_chunks"
        " WHERE upload_id = ?) WHERE id = ? AND user_id = ?",
        (utcnow_iso(), upload_id, upload_id, user_id),
    )
    conn.commit()
    return True


def delete_upload_chunks(
    conn: sqlite3.Connection, user_id: int, upload_id: str
) -> int:
    """Forget a user's recorded chunks, so a refused upload can start again."""

    with transaction(conn):
        cursor = conn.execute(
            "DELETE FROM upload_chunks WHERE upload_id = ?"
            " AND EXISTS (SELECT 1 FROM uploads"
            " WHERE id = ? AND user_id = ?)",
            (upload_id, upload_id, user_id),
        )
        conn.execute(
            "UPDATE uploads SET total_bytes = 0"
            " WHERE id = ? AND user_id = ?",
            (upload_id, user_id),
        )
    return cursor.rowcount


def list_upload_chunks(
    conn: sqlite3.Connection, user_id: int, upload_id: str
) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT c.idx, c.size, c.sha256 FROM upload_chunks c"
        " JOIN uploads u ON u.id = c.upload_id"
        " WHERE u.user_id = ? AND c.upload_id = ? ORDER BY c.idx",
        (user_id, upload_id),
    ).fetchall()


# --- jobs ------------------------------------------------------------------


def insert_job(
    conn: sqlite3.Connection,
    user_id: int,
    job_id: str,
    source: str,
    model: str,
    upload_id: str | None = None,
    title: str | None = None,
    language: str | None = None,
    state: str = "queued",
    now: str | None = None,
    audio_seconds: float | None = None,
    allow_overflow: bool = False,
) -> str | None:
    """Insert a job without committing; the caller owns the transaction."""
    if upload_id is not None and get_upload(conn, user_id, upload_id) is None:
        return None
    conn.execute(
        "INSERT INTO jobs (id, user_id, upload_id, title, source, model,"
        " language, state, audio_seconds, allow_overflow, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            job_id,
            user_id,
            upload_id,
            title,
            source,
            model,
            language,
            state,
            audio_seconds,
            1 if allow_overflow else 0,
            now or utcnow_iso(),
        ),
    )
    return job_id


def create_job(
    conn: sqlite3.Connection,
    user_id: int,
    job_id: str,
    source: str,
    model: str,
    upload_id: str | None = None,
    title: str | None = None,
    language: str | None = None,
    now: str | None = None,
    allow_overflow: bool = False,
) -> str | None:
    """Create a queued job; an ``upload_id`` must belong to the same ``user_id``."""
    job_id = insert_job(
        conn, user_id, job_id, source, model, upload_id=upload_id,
        title=title, language=language, state="queued", now=now,
        allow_overflow=allow_overflow,
    )
    conn.commit()
    return job_id


def get_job(conn: sqlite3.Connection, user_id: int, job_id: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM jobs WHERE id = ? AND user_id = ?", (job_id, user_id)
    ).fetchone()


def get_job_for_upload(
    conn: sqlite3.Connection, user_id: int, upload_id: str
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM jobs WHERE upload_id = ? AND user_id = ?"
        " ORDER BY created_at DESC LIMIT 1",
        (upload_id, user_id),
    ).fetchone()


def list_jobs(
    conn: sqlite3.Connection,
    user_id: int,
    state: str | None = None,
    limit: int = 50,
) -> list[sqlite3.Row]:
    if state is None:
        return conn.execute(
            "SELECT * FROM jobs WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
    return conn.execute(
        "SELECT * FROM jobs WHERE user_id = ? AND state = ?"
        " ORDER BY created_at DESC LIMIT ?",
        (user_id, state, limit),
    ).fetchall()


def delete_job(
    conn: sqlite3.Connection, user_id: int, job_id: str
) -> bool:
    """Delete one of ``user_id``'s jobs with its segments and upload row.

    Segments and the upload's chunk rows vanish through the foreign keys; the
    caller removes the audio file. Another user's id counts as absent.
    """

    with transaction(conn):
        row = conn.execute(
            "SELECT upload_id FROM jobs WHERE id = ? AND user_id = ?",
            (job_id, user_id),
        ).fetchone()
        if row is None:
            return False
        conn.execute(
            "DELETE FROM jobs WHERE id = ? AND user_id = ?", (job_id, user_id)
        )
        if row["upload_id"]:
            conn.execute(
                "DELETE FROM uploads WHERE id = ? AND user_id = ?",
                (str(row["upload_id"]), user_id),
            )
    return True


def update_job(
    conn: sqlite3.Connection,
    user_id: int,
    job_id: str,
    **fields: Any,
) -> bool:
    allowed = {
        "title",
        "model",
        "language",
        "state",
        "progress",
        "message",
        "device_used",
        "audio_seconds",
        "started_at",
        "finished_at",
        "audio_deleted_at",
    }
    unknown = set(fields) - allowed
    if unknown:
        raise ValueError(f"cannot update job fields: {sorted(unknown)}")
    if not fields:
        return get_job(conn, user_id, job_id) is not None
    assignments = ", ".join(f"{name} = ?" for name in fields)
    cursor = conn.execute(
        f"UPDATE jobs SET {assignments} WHERE id = ? AND user_id = ?",
        (*fields.values(), job_id, user_id),
    )
    conn.commit()
    return cursor.rowcount == 1


def count_open_uploads(conn: sqlite3.Connection, user_id: int) -> int:
    """Open file uploads; link uploads are limited by the job caps."""

    row = conn.execute(
        "SELECT COUNT(*) FROM uploads WHERE user_id = ? AND state = 'open'"
        " AND source <> 'link'",
        (user_id,),
    ).fetchone()
    return int(row[0])


def count_queued_jobs(conn: sqlite3.Connection, user_id: int) -> int:
    """Jobs waiting for the worker: queued, or still being fetched."""

    row = conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE user_id = ?"
        " AND state IN ('queued', 'fetching')",
        (user_id,),
    ).fetchone()
    return int(row[0])


def count_jobs(conn: sqlite3.Connection, user_id: int, states: Iterable[str]) -> int:
    """Count a user's jobs in any of ``states`` (used inside a transaction)."""

    wanted = tuple(states)
    if not wanted:
        return 0
    placeholders = ", ".join("?" for _ in wanted)
    row = conn.execute(
        f"SELECT COUNT(*) FROM jobs WHERE user_id = ? AND state IN ({placeholders})",
        (user_id, *wanted),
    ).fetchone()
    return int(row[0])


def mark_job_cancelled(
    conn: sqlite3.Connection, user_id: int, job_id: str, now: str | None = None
) -> bool:
    cursor = conn.execute(
        "UPDATE jobs SET state = 'cancelled', finished_at = ?"
        " WHERE id = ? AND user_id = ? AND state IN ('queued', 'fetching')",
        (now or utcnow_iso(), job_id, user_id),
    )
    conn.commit()
    return cursor.rowcount == 1


def fail_fetching_job(
    conn: sqlite3.Connection,
    user_id: int,
    job_id: str,
    message: str,
    now: str | None = None,
) -> bool:
    """Record a failed link fetch; a cancelled job is left alone."""

    cursor = conn.execute(
        "UPDATE jobs SET state = 'failed', message = ?, finished_at = ?"
        " WHERE id = ? AND user_id = ? AND state = 'fetching'",
        (str(message)[:2000], now or utcnow_iso(), job_id, user_id),
    )
    conn.commit()
    return cursor.rowcount == 1


def is_fetching(
    conn: sqlite3.Connection, user_id: int, job_id: str
) -> bool:
    """True while a link job is still the fetch's to complete."""

    row = conn.execute(
        "SELECT state FROM jobs WHERE id = ? AND user_id = ?",
        (job_id, user_id),
    ).fetchone()
    return row is not None and str(row["state"]) == "fetching"


def complete_fetching_job(
    conn: sqlite3.Connection,
    user_id: int,
    upload_id: str,
    job_id: str,
    total_bytes: int,
    max_queued_jobs: int | None = None,
    audio_seconds: float | None = None,
    now: str | None = None,
) -> str:
    """Queue a fetched link atomically, after its audio is in place.

    Returns ``"queued"``, ``"cancelled"`` (the job was cancelled while
    downloading) or ``"capped"`` (the user's queue is already over the cap,
    so the job is failed instead of letting the queue grow). The caller
    removes the downloaded file in the last two cases.
    """

    stamp = now or utcnow_iso()
    with transaction(conn):
        row = conn.execute(
            "SELECT state FROM jobs WHERE id = ? AND user_id = ?",
            (job_id, user_id),
        ).fetchone()
        if row is None or str(row["state"]) != "fetching":
            return "cancelled"
        total = count_queued_jobs(conn, user_id)
        # ``total`` already includes this fetch. Subtracting it leaves the
        # jobs that were waiting before it, so this is the same
        # "at most the cap" test the file-upload path applies before it
        # inserts its job.
        if max_queued_jobs is not None and total - 1 >= max_queued_jobs:
            conn.execute(
                "UPDATE jobs SET state = 'failed', message = ?, finished_at = ?"
                " WHERE id = ? AND user_id = ? AND state = 'fetching'",
                (QUEUE_FULL_MESSAGE, stamp, job_id, user_id),
            )
            conn.execute(
                "UPDATE uploads SET state = 'abandoned', updated_at = ?"
                " WHERE id = ? AND user_id = ? AND state = 'open'",
                (stamp, upload_id, user_id),
            )
            return "capped"
        conn.execute(
            "UPDATE jobs SET state = 'queued',"
            " audio_seconds = COALESCE(?, audio_seconds)"
            " WHERE id = ? AND user_id = ? AND state = 'fetching'",
            (audio_seconds, job_id, user_id),
        )
        conn.execute(
            "UPDATE uploads SET state = 'complete', total_bytes = ?, updated_at = ?"
            " WHERE id = ? AND user_id = ? AND state = 'open'",
            (total_bytes, stamp, upload_id, user_id),
        )
    return "queued"


def request_job_cancel(
    conn: sqlite3.Connection, user_id: int, job_id: str
) -> bool:
    cursor = conn.execute(
        "UPDATE jobs SET cancel_requested = 1"
        " WHERE id = ? AND user_id = ? AND state = 'running'",
        (job_id, user_id),
    )
    conn.commit()
    return cursor.rowcount == 1


def insert_link_fetch(
    conn: sqlite3.Connection,
    user_id: int,
    upload_id: str,
    job_id: str,
    model: str,
    language: str | None,
    title: str | None,
    expected_speakers: int,
    max_queued_jobs: int,
    max_fetching: int,
    allow_overflow: bool = False,
) -> str:
    """Create a link upload and its ``fetching`` job atomically.

    Returns ``"ok"``, ``"queued_cap"`` or ``"fetch_cap"`` so the caller can map
    a reached limit to 429 without a check-then-insert race.
    """

    with transaction(conn):
        if count_jobs(conn, user_id, ("queued", "fetching")) >= max_queued_jobs:
            return "queued_cap"
        if count_jobs(conn, user_id, ("fetching",)) >= max_fetching:
            return "fetch_cap"
        insert_upload(
            conn,
            user_id,
            upload_id,
            source="link",
            model=model,
            language=language,
            title=title,
            expected_speakers=expected_speakers,
            allow_overflow=allow_overflow,
        )
        insert_job(
            conn,
            user_id,
            job_id,
            source="link",
            model=model,
            upload_id=upload_id,
            title=title,
            language=language,
            state="fetching",
            allow_overflow=allow_overflow,
        )
    return "ok"


# --- segments and search ---------------------------------------------------


def add_segments(
    conn: sqlite3.Connection,
    user_id: int,
    job_id: str,
    segments: Iterable[Mapping[str, Any]],
) -> bool:
    """Replace the stored segments of one of ``user_id``'s jobs."""

    if get_job(conn, user_id, job_id) is None:
        return False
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
    with conn:
        conn.execute("DELETE FROM segments WHERE job_id = ?", (job_id,))
        conn.executemany(
            'INSERT INTO segments (job_id, idx, "start", "end", text, speaker,'
            " words_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
    return True


def get_segments(
    conn: sqlite3.Connection, user_id: int, job_id: str
) -> list[sqlite3.Row]:
    return conn.execute(
        'SELECT s.job_id, s.idx, s."start", s."end", s.text, s.speaker, s.words_json'
        " FROM segments s JOIN jobs j ON j.id = s.job_id"
        " WHERE s.job_id = ? AND j.user_id = ? ORDER BY s.idx",
        (job_id, user_id),
    ).fetchall()


def _fts_phrase(query: str) -> str:
    return '"' + query.replace('"', '""') + '"'


def search_segments(
    conn: sqlite3.Connection, user_id: int, query: str, limit: int = 100
) -> list[sqlite3.Row]:
    """Full-text search limited to ``user_id``'s own transcripts."""

    query = query.strip()
    if not query:
        return []
    try:
        return conn.execute(
            'SELECT s.job_id, s.idx, s."start", s."end", s.text, s.speaker,'
            ' j.title AS title'
            " FROM segments_fts f"
            " JOIN segments s ON s.rowid = f.rowid"
            " JOIN jobs j ON j.id = s.job_id"
            " WHERE segments_fts MATCH ? AND j.user_id = ?"
            " ORDER BY j.created_at DESC, s.idx LIMIT ?",
            (_fts_phrase(query), user_id, limit),
        ).fetchall()
    except sqlite3.OperationalError:
        return []


def count_segments(conn: sqlite3.Connection, user_id: int, job_id: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM segments s JOIN jobs j ON j.id = s.job_id"
        " WHERE s.job_id = ? AND j.user_id = ?",
        (job_id, user_id),
    ).fetchone()
    return int(row[0])
