"""SQLite storage for the hosted server.

The schema covers the whole MVP so later milestones only add code. Every table
that holds user data is reachable from a ``user_id`` and cascades on user
deletion. Query helpers take the owner's ``user_id`` and filter by it; no
helper fetches a job, upload, segment or token by id alone.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

SCHEMA_VERSION = 1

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
        CHECK (state IN ('open', 'complete', 'abandoned')),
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
        CHECK (state IN ('queued', 'running', 'done', 'failed', 'cancelled')),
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

MIGRATIONS: dict[int, str] = {1: SCHEMA_SQL}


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
            conn.executescript(MIGRATIONS[target])
            version = target
    conn.execute(f"PRAGMA user_version = {version}")
    conn.commit()
    return version


def schema_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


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


def create_upload(
    conn: sqlite3.Connection,
    user_id: int,
    upload_id: str,
    source: str,
    model: str,
    language: str | None = None,
    title: str | None = None,
    now: str | None = None,
) -> str:
    stamp = now or utcnow_iso()
    conn.execute(
        "INSERT INTO uploads (id, user_id, source, model, language, title,"
        " state, created_at, updated_at, total_bytes)"
        " VALUES (?, ?, ?, ?, ?, ?, 'open', ?, ?, 0)",
        (upload_id, user_id, source, model, language, title, stamp, stamp),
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
    conn.commit()
    return True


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
) -> str | None:
    """Create a job; an ``upload_id`` must belong to the same ``user_id``."""
    if upload_id is not None and get_upload(conn, user_id, upload_id) is None:
        return None
    conn.execute(
        "INSERT INTO jobs (id, user_id, upload_id, title, source, model,"
        " language, state, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?)",
        (
            job_id,
            user_id,
            upload_id,
            title,
            source,
            model,
            language,
            now or utcnow_iso(),
        ),
    )
    conn.commit()
    return job_id


def get_job(conn: sqlite3.Connection, user_id: int, job_id: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM jobs WHERE id = ? AND user_id = ?", (job_id, user_id)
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
            'SELECT s.job_id, s.idx, s."start", s."end", s.text, s.speaker'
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
