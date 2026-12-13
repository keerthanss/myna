"""FastAPI application for the hosted Myna service.

Endpoints cover health, accounts, personal tokens, resumable uploads, direct
media links and the job queue. Transcription itself runs in the separate GPU
worker (brief 05); this process only accepts audio and queues jobs.
"""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterator, Literal, Mapping

from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse

from . import auth, certs, db, exports, linkfetch, links, overflow, pages, uploads
from .config import Config, configure_temp, load_config

logger = logging.getLogger(__name__)

UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
API_BODY_PATHS = frozenset(
    {"/api/login", "/api/tokens", "/api/uploads", "/api/links"}
)
API_BODY_PATTERNS = (
    re.compile(r"^/api/uploads/[^/]+/complete$"),
    re.compile(r"^/api/jobs/[^/]+/cancel$"),
)
PUBLIC_UNSAFE_PATHS = frozenset({"/api/login"})
MAX_API_BODY_BYTES = 8 * 1024
MAX_USERNAME_LENGTH = 64
MAX_PASSWORD_LENGTH = 1024
MAX_TOKEN_ID = 2**62
MAX_EXPECTED_SPEAKERS = 20
MAX_TITLE_LENGTH = 200
MAX_SEARCH_QUERY_LENGTH = 200
SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")
DISTIL_MODEL = "distil-large-v3"
WHISPER_LANGUAGES = frozenset(
    """
    af am ar as az ba be bg bn bo br bs ca cs cy da de el en es et eu fa fi fo
    fr gl gu ha haw he hi hr ht hu hy id is it ja jw ka kk km kn ko la lb ln
    lo lt lv mg mi mk ml mn mr ms mt my ne nl nn no oc pa pl ps pt ro ru sa sd
    si sk sl sn so sq sr su sv sw ta te tg th tk tl tr tt uk ur uz vi yi yo
    zh
    """.split()
)

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; frame-ancestors 'none'; base-uri 'none';"
        " form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}

INVALID_CREDENTIALS = "Invalid username or password."
RATE_LIMITED = "Too many failed login attempts. Try again later."


class LoginBody(BaseModel):
    username: str = Field(max_length=MAX_USERNAME_LENGTH)
    password: str = Field(max_length=MAX_PASSWORD_LENGTH)


class TokenBody(BaseModel):
    name: str


class UploadBody(BaseModel):
    source: Literal["file", "room", "tab"]
    title: str = Field(default="", max_length=MAX_TITLE_LENGTH)
    model: str
    language: str = "auto"
    expected_speakers: int = 0
    allow_overflow: bool = False


class LinkBody(BaseModel):
    url: str = Field(default="", max_length=links.MAX_URL_LENGTH)
    title: str = Field(default="", max_length=MAX_TITLE_LENGTH)
    model: str
    language: str = "auto"
    expected_speakers: int = 0
    allow_overflow: bool = False


class CompleteBody(BaseModel):
    chunks: int


@dataclass(frozen=True)
class CurrentUser:
    id: int
    username: str
    via: Literal["cookie", "bearer"]
    token_id: int | None = None


class SecurityHeadersMiddleware:
    """Add the security headers to every response the app sends."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers[name] = value
                if scope.get("path", "").startswith("/api/"):
                    headers["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, send_with_headers)


def _session_cookie(cookies: Mapping[str, str]) -> str | None:
    """The session cookie, read exactly as authentication reads it."""

    return cookies.get(auth.SESSION_COOKIE) or None


def _request_has_session_cookie(request: Request) -> bool:
    """True when the merged Cookie headers name the session cookie."""

    return auth.SESSION_COOKIE in request.cookies


class CookieCsrfMiddleware:
    """Require the CSRF header on every cookie-authenticated unsafe request.

    Routes cannot forget the rule because it is enforced here, outside the
    router. Cookies are parsed with the same parser as ``require_user`` and the
    header is required whenever a session cookie is present, even when its
    value is empty, so the two checks cannot disagree. Only a Bearer token that
    authentication would actually accept exempts the request; unauthenticated
    requests without a session cookie are left to the route, which answers 401.
    """

    def __init__(self, app, db_path) -> None:
        self.app = app
        self.db_path = db_path

    async def __call__(self, scope, receive, send) -> None:
        if (
            scope["type"] == "http"
            and scope["method"] in UNSAFE_METHODS
            and scope["path"] not in PUBLIC_UNSAFE_PATHS
            and not await self._allowed(Request(scope))
        ):
            response = JSONResponse(
                {"detail": f"{auth.CSRF_HEADER}: 1 header is required."},
                status_code=403,
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)

    async def _allowed(self, request: Request) -> bool:
        if request.headers.get(auth.CSRF_HEADER) == "1":
            return True
        if not _request_has_session_cookie(request):
            return True
        return await self._has_valid_bearer(request)

    async def _has_valid_bearer(self, request: Request) -> bool:
        try:
            token = _bearer_value(request.headers.get("authorization"))
        except HTTPException:
            return False
        if token is None:
            return False

        def check() -> bool:
            conn = db.connect(self.db_path)
            try:
                return db.token_user(conn, auth.hash_token(token)) is not None
            finally:
                conn.close()

        return await run_in_threadpool(check)


class ApiBodyLimitMiddleware:
    """Reject oversized JSON bodies on every route that buffers one.

    Chunk uploads are deliberately absent: they stream with their own size cap.
    Parameterised routes are matched by pattern.
    """

    def __init__(
        self,
        app,
        max_bytes: int,
        paths: frozenset[str],
        patterns: tuple = (),
    ) -> None:
        self.app = app
        self.max_bytes = max_bytes
        self.paths = paths
        self.patterns = patterns

    async def __call__(self, scope, receive, send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] not in UNSAFE_METHODS
            or not self._covers(scope["path"])
        ):
            await self.app(scope, receive, send)
            return

        declared = Headers(scope=scope).get("content-length")
        if (
            declared is not None
            and declared.isascii()
            and declared.isdigit()
        ):
            if len(declared) > 10 or int(declared) > self.max_bytes:
                await self._reject(scope, receive, send)
                return

        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body.extend(message.get("body", b""))
            if len(body) > self.max_bytes:
                await self._reject(scope, receive, send)
                return
            if not message.get("more_body", False):
                break

        payload = bytes(body)
        delivered = False

        async def replay():
            nonlocal delivered
            if delivered:
                return {"type": "http.disconnect"}
            delivered = True
            return {"type": "http.request", "body": payload, "more_body": False}

        await self.app(scope, replay, send)

    def _covers(self, path: str) -> bool:
        return path in self.paths or any(
            pattern.match(path) for pattern in self.patterns
        )

    async def _reject(self, scope, receive, send) -> None:
        response = JSONResponse(
            {"detail": f"Request body must not exceed {self.max_bytes} bytes."},
            status_code=413,
        )
        await response(scope, receive, send)


def _is_https(request: Request) -> bool:
    if request.url.scheme == "https":
        return True
    config: Config = request.app.state.config
    if not config.trust_proxy_headers:
        return False
    forwarded = request.headers.get("x-forwarded-proto", "")
    return forwarded.split(",")[0].strip().lower() == "https"


def _client_ip(request: Request) -> str:
    if request.client is None:
        return "unknown"
    return request.client.host


def _bearer_value(authorization: str | None) -> str | None:
    """The Bearer credential, or None when the header is absent or empty.

    A header that is present but not ``Bearer <value>`` is malformed and is
    refused, exactly as ``require_user`` treats it.
    """

    if not authorization:
        return None
    scheme, _, value = authorization.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        raise HTTPException(status_code=401, detail="Not authenticated.")
    return value.strip()


def _bearer_token(request: Request) -> str | None:
    return _bearer_value(request.headers.get("authorization"))


def get_db(request: Request) -> Iterator[sqlite3.Connection]:
    conn = db.connect(request.app.state.config.db_path)
    try:
        yield conn
    finally:
        conn.close()


def require_user(
    request: Request, conn: sqlite3.Connection = Depends(get_db)
) -> CurrentUser:
    token = _bearer_token(request)
    if token is not None:
        row = db.token_user(conn, auth.hash_token(token))
        if row is None:
            raise HTTPException(status_code=401, detail="Not authenticated.")
        db.touch_api_token(conn, int(row["id"]), int(row["token_id"]))
        return CurrentUser(
            id=int(row["id"]),
            username=str(row["username"]),
            via="bearer",
            token_id=int(row["token_id"]),
        )

    cookie = _session_cookie(request.cookies)
    if not cookie:
        raise HTTPException(status_code=401, detail="Not authenticated.")
    row = db.session_user(conn, auth.hash_token(cookie))
    if row is None:
        raise HTTPException(status_code=401, detail="Not authenticated.")
    return CurrentUser(id=int(row["id"]), username=str(row["username"]), via="cookie")


def _owned_upload(
    conn: sqlite3.Connection, user: CurrentUser, upload_id: str
):
    if not uploads.is_valid_id(upload_id):
        raise HTTPException(status_code=404, detail="Upload not found.")
    row = db.get_upload(conn, user.id, upload_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Upload not found.")
    return row


def _owned_job(conn: sqlite3.Connection, user: CurrentUser, job_id: str):
    if not uploads.is_valid_id(job_id):
        raise HTTPException(status_code=404, detail="Job not found.")
    row = db.get_job(conn, user.id, job_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    return row


def _check_model(config: Config, model: str) -> None:
    if model not in config.models:
        raise HTTPException(
            status_code=400,
            detail=f"model must be one of: {', '.join(config.models)}",
        )


def _check_language(model: str, language: str) -> None:
    if language == "auto":
        if model == DISTIL_MODEL:
            raise HTTPException(
                status_code=400,
                detail="distil-large-v3 only transcribes English.",
            )
        return
    if language not in WHISPER_LANGUAGES:
        raise HTTPException(
            status_code=400,
            detail="language must be 'auto' or a Whisper language code.",
        )
    if model == DISTIL_MODEL and language != "en":
        raise HTTPException(
            status_code=400,
            detail="distil-large-v3 only transcribes English.",
        )


def _check_speakers(expected: int) -> None:
    if not 0 <= expected <= MAX_EXPECTED_SPEAKERS:
        raise HTTPException(
            status_code=400,
            detail=(
                "expected_speakers must be 0 (auto) or 1-"
                f"{MAX_EXPECTED_SPEAKERS}."
            ),
        )


def _overflow_consent(config: Config, requested: bool) -> bool:
    """Honour a per-job consent only while overflow is on and configured."""

    return bool(requested and overflow.available(config))


def _clean_title(title: str) -> str | None:
    stripped = title.strip()
    return stripped or None


def _job_view(row: Mapping[str, object]) -> dict[str, object]:
    return {
        "id": str(row["id"]),
        "title": row["title"],
        "source": str(row["source"]),
        "model": str(row["model"]),
        "language": row["language"],
        "state": str(row["state"]),
        "progress": float(row["progress"]),
        "message": row["message"],
        "created_at": str(row["created_at"]),
        "finished_at": row["finished_at"],
        "audio_seconds": row["audio_seconds"],
    }


def _transcript_segments(
    conn: sqlite3.Connection, user_id: int, job_id: str
) -> list[dict[str, object]]:
    return [
        {
            "start": float(row["start"]),
            "end": float(row["end"]),
            "text": str(row["text"]),
            "speaker": row["speaker"],
        }
        for row in db.get_segments(conn, user_id, job_id)
    ]


def _delete_job_audio(
    config: Config, conn: sqlite3.Connection, user_id: int, job: Mapping[str, object]
) -> None:
    upload_id = job["upload_id"]
    if not upload_id or not uploads.is_valid_id(str(upload_id)):
        return
    try:
        path = uploads.audio_file(config.incoming_dir, str(upload_id))
    except uploads.UploadPathError:
        return
    if uploads.unlink(path):
        db.update_job(
            conn, user_id, str(job["id"]), audio_deleted_at=db.utcnow_iso()
        )


def _undo_completion(
    config: Config, conn: sqlite3.Connection, user_id: int, upload_id: str
) -> None:
    """Return a failed completion to ``open`` and drop the assembled file."""

    try:
        db.mark_upload_open(conn, user_id, upload_id)
    except sqlite3.Error:
        logger.exception("could not reopen upload %s", upload_id)
    try:
        uploads.unlink(uploads.audio_file(config.incoming_dir, upload_id))
    except uploads.UploadPathError:
        return


def _discard_upload_files(
    config: Config, conn: sqlite3.Connection, user_id: int, upload_id: str
) -> None:
    """Forget a refused upload's chunks and remove every file it left.

    The rows go first: removing the files while the rows still claimed them
    would leave an upload that reports chunks it no longer has.
    """

    try:
        db.delete_upload_chunks(conn, user_id, upload_id)
    except sqlite3.Error:
        logger.exception("could not forget chunks for upload %s", upload_id)
    try:
        uploads.remove_upload_files(config.incoming_dir, upload_id)
    except (uploads.UploadPathError, OSError):
        logger.warning("could not remove files for upload %s", upload_id)


def _chunk_lock(request: Request, upload_id: str) -> asyncio.Lock:
    locks: dict[str, asyncio.Lock] = request.app.state.chunk_locks
    lock = locks.get(upload_id)
    if lock is None:
        lock = asyncio.Lock()
        locks[upload_id] = lock
    return lock


def _evict_chunk_lock(request: Request, upload_id: str) -> None:
    """Drop an upload's lock once no further chunk can arrive."""

    request.app.state.chunk_locks.pop(upload_id, None)


def _commit_chunk(
    config: Config,
    conn: sqlite3.Connection,
    user_id: int,
    upload_id: str,
    index: int,
    size: int,
    digest: str,
    temporary,
) -> str:
    """Check and install one chunk inside a single immediate transaction.

    The caller serialises requests for this upload; ``BEGIN IMMEDIATE`` also
    serialises across processes, and the rename happens before the row is
    recorded, so the stored file always matches its digest.
    """

    try:
        with db.transaction(conn):
            row = conn.execute(
                "SELECT user_id, state FROM uploads WHERE id = ?", (upload_id,)
            ).fetchone()
            if row is None or int(row["user_id"]) != user_id:
                return "missing"
            if row["state"] != "open":
                return "closed"
            existing = conn.execute(
                "SELECT size, sha256 FROM upload_chunks"
                " WHERE upload_id = ? AND idx = ?",
                (upload_id, index),
            ).fetchone()
            if existing is not None and existing["sha256"] is not None:
                return "duplicate" if existing["sha256"] == digest else "conflict"
            received = conn.execute(
                "SELECT COALESCE(SUM(size), 0) FROM upload_chunks"
                " WHERE upload_id = ? AND idx <> ?",
                (upload_id, index),
            ).fetchone()[0]
            if int(received) + size > config.max_file_bytes:
                return "too_large"
            uploads.install_chunk(temporary, config.incoming_dir, upload_id, index)
            conn.execute(
                "INSERT INTO upload_chunks (upload_id, idx, size, sha256)"
                " VALUES (?, ?, ?, ?)"
                " ON CONFLICT(upload_id, idx) DO UPDATE SET"
                " size = excluded.size, sha256 = excluded.sha256",
                (upload_id, index, size, digest),
            )
            conn.execute(
                "UPDATE uploads SET updated_at = ?, total_bytes ="
                " (SELECT COALESCE(SUM(size), 0) FROM upload_chunks"
                " WHERE upload_id = ?) WHERE id = ? AND user_id = ?",
                (db.utcnow_iso(), upload_id, upload_id, user_id),
            )
            return "stored"
    except OSError:
        logger.warning("could not finalise chunk %s of %s", index, upload_id)
        return "io_error"


def create_app(config: Config | None = None) -> FastAPI:
    config = config or load_config()
    configure_temp(config)
    config.ensure_dirs()
    if config.overflow_enabled and overflow.read_api_key(config.data_dir) is None:
        logger.warning(overflow.MISSING_KEY_WARNING)

    conn = db.connect(config.db_path)
    try:
        db.init_db(conn)
    finally:
        conn.close()

    fetcher = linkfetch.LinkFetchPool(config)

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        cleaner = uploads.CleanupThread(
            config,
            on_abandoned=lambda upload_id: application.state.chunk_locks.pop(
                upload_id, None
            ),
        )
        await run_in_threadpool(cleaner.run_once, fail_all_fetches=True)
        cleaner.start()
        try:
            yield
        finally:
            cleaner.stop()
            fetcher.shutdown()

    app = FastAPI(
        title="Myna",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.config = config
    app.state.login_limiter = auth.LoginRateLimiter()
    app.state.link_fetcher = fetcher
    app.state.chunk_locks: dict[str, asyncio.Lock] = {}

    pages.register(app)

    app.add_middleware(
        ApiBodyLimitMiddleware,
        max_bytes=MAX_API_BODY_BYTES,
        paths=API_BODY_PATHS,
        patterns=API_BODY_PATTERNS,
    )
    app.add_middleware(CookieCsrfMiddleware, db_path=config.db_path)
    app.add_middleware(SecurityHeadersMiddleware)

    @app.exception_handler(Exception)
    async def unhandled_exception(request: Request, exc: Exception) -> JSONResponse:
        logger.error(
            "Unhandled error serving %s: %s", request.url.path, exc, exc_info=exc
        )
        headers = dict(SECURITY_HEADERS)
        if request.url.path.startswith("/api/"):
            headers["Cache-Control"] = "no-store"
        return JSONResponse(
            {"detail": "Internal server error."},
            status_code=500,
            headers=headers,
        )

    @app.get("/healthz")
    def healthz() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/api/login")
    def login(
        body: LoginBody,
        request: Request,
        response: Response,
        conn: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, str]:
        limiter: auth.LoginRateLimiter = request.app.state.login_limiter
        username = body.username.strip()
        ip = _client_ip(request)
        if not username or not body.password:
            raise HTTPException(status_code=401, detail=INVALID_CREDENTIALS)
        attempt = limiter.reserve(username, ip)
        if attempt is None:
            raise HTTPException(status_code=429, detail=RATE_LIMITED)
        user = db.get_user_by_username(conn, username)
        if user is None:
            auth.verify_dummy(body.password)
            raise HTTPException(status_code=401, detail=INVALID_CREDENTIALS)
        if not auth.verify_password(body.password, str(user["pw_hash"])):
            raise HTTPException(status_code=401, detail=INVALID_CREDENTIALS)

        limiter.release(username, ip, attempt)
        token = auth.new_session_token()
        expires = datetime.now(timezone.utc) + timedelta(days=config.session_days)
        db.create_session(
            conn,
            int(user["id"]),
            auth.hash_token(token),
            db.to_iso(expires),
        )
        response.set_cookie(
            auth.SESSION_COOKIE,
            token,
            max_age=config.session_lifetime_seconds,
            path="/",
            httponly=True,
            samesite="lax",
            secure=_is_https(request),
        )
        return {"username": str(user["username"])}

    @app.post("/api/logout")
    def logout(
        request: Request,
        response: Response,
        conn: sqlite3.Connection = Depends(get_db),
        user: CurrentUser = Depends(require_user),
    ) -> dict[str, bool]:
        if user.via == "cookie":
            cookie = _session_cookie(request.cookies)
            if cookie:
                db.delete_session(conn, auth.hash_token(cookie))
        response.delete_cookie(auth.SESSION_COOKIE, path="/")
        return {"ok": True}

    @app.get("/api/me")
    def me(user: CurrentUser = Depends(require_user)) -> dict[str, str]:
        return {"username": user.username}

    @app.get("/api/overflow")
    def overflow_status(
        request: Request,
        user: CurrentUser = Depends(require_user),
    ) -> dict[str, bool]:
        return {
            "available": overflow.available(request.app.state.config)
        }

    @app.get("/api/tokens")
    def list_tokens(
        conn: sqlite3.Connection = Depends(get_db),
        user: CurrentUser = Depends(require_user),
    ) -> dict[str, list[dict[str, object]]]:
        rows = db.list_api_tokens(conn, user.id)
        return {"tokens": [dict(row) for row in rows]}

    @app.post("/api/tokens", status_code=201)
    def create_token(
        body: TokenBody,
        conn: sqlite3.Connection = Depends(get_db),
        user: CurrentUser = Depends(require_user),
    ) -> dict[str, object]:
        name = body.name.strip()
        if not name or len(name) > 100:
            raise HTTPException(
                status_code=400, detail="Token name must be 1-100 characters."
            )
        token = auth.new_api_token()
        token_id = db.create_api_token(
            conn, user.id, name, auth.hash_token(token)
        )
        return {
            "id": token_id,
            "name": name,
            "token": token,
            "created_at": db.utcnow_iso(),
        }

    @app.delete("/api/tokens/{token_id}")
    def revoke_token(
        token_id: int = Path(ge=1, le=MAX_TOKEN_ID),
        conn: sqlite3.Connection = Depends(get_db),
        user: CurrentUser = Depends(require_user),
    ) -> dict[str, bool]:
        if not db.revoke_api_token(conn, user.id, token_id):
            raise HTTPException(status_code=404, detail="Token not found.")
        return {"ok": True}

    @app.post("/api/uploads", status_code=201)
    def start_upload(
        body: UploadBody,
        request: Request,
        conn: sqlite3.Connection = Depends(get_db),
        user: CurrentUser = Depends(require_user),
    ) -> dict[str, object]:
        config: Config = request.app.state.config
        _check_model(config, body.model)
        _check_language(body.model, body.language)
        _check_speakers(body.expected_speakers)
        upload_id = uploads.new_id()
        with db.transaction(conn):
            if db.count_open_uploads(conn, user.id) >= config.max_open_uploads:
                raise HTTPException(
                    status_code=429,
                    detail=(
                        "Too many open uploads. Finish one before starting"
                        " another."
                    ),
                )
            db.insert_upload(
                conn,
                user.id,
                upload_id,
                source=body.source,
                model=body.model,
                language=body.language,
                title=_clean_title(body.title),
                expected_speakers=body.expected_speakers,
                allow_overflow=_overflow_consent(
                    config, body.allow_overflow
                ),
            )
        return {
            "id": upload_id,
            "max_chunk_bytes": config.max_chunk_bytes,
            "max_chunks": config.max_chunks,
        }

    @app.get("/api/uploads/{upload_id}")
    def read_upload(
        upload_id: str,
        conn: sqlite3.Connection = Depends(get_db),
        user: CurrentUser = Depends(require_user),
    ) -> dict[str, object]:
        row = _owned_upload(conn, user, upload_id)
        chunks = db.list_upload_chunks(conn, user.id, upload_id)
        job = db.get_job_for_upload(conn, user.id, upload_id)
        view: dict[str, object] = {
            "id": upload_id,
            "state": str(row["state"]),
            "received": [int(chunk["idx"]) for chunk in chunks],
            "total_bytes": sum(int(chunk["size"]) for chunk in chunks),
        }
        if job is not None:
            view["job_id"] = str(job["id"])
        return view

    @app.put("/api/uploads/{upload_id}/chunks/{index}")
    async def put_chunk(
        upload_id: str,
        index: int,
        request: Request,
        conn: sqlite3.Connection = Depends(get_db),
        user: CurrentUser = Depends(require_user),
    ) -> dict[str, object]:
        config: Config = request.app.state.config
        row = _owned_upload(conn, user, upload_id)
        if str(row["source"]) == "link":
            raise HTTPException(
                status_code=409,
                detail="This upload was fetched from a link.",
            )
        if row["state"] != "open":
            raise HTTPException(
                status_code=409,
                detail="This upload is no longer open.",
            )
        if index < 0 or index >= config.max_chunks:
            raise HTTPException(
                status_code=400,
                detail=f"chunk index must be below {config.max_chunks}.",
            )
        digest = request.headers.get("x-chunk-sha256", "").strip().lower()
        if not SHA256_PATTERN.fullmatch(digest):
            raise HTTPException(
                status_code=400,
                detail="X-Chunk-SHA256 must be a hex SHA-256 digest.",
            )
        temporary = uploads.temp_file(config.incoming_dir, upload_id, "chunk")
        try:
            size, computed = await uploads.write_chunk(
                request.stream(), temporary, config.max_chunk_bytes
            )
        except uploads.ChunkTooLarge as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        try:
            if computed != digest:
                raise HTTPException(
                    status_code=400,
                    detail="the chunk body does not match X-Chunk-SHA256.",
                )
            async with _chunk_lock(request, upload_id):
                outcome = await run_in_threadpool(
                    _commit_chunk,
                    config,
                    conn,
                    user.id,
                    upload_id,
                    index,
                    size,
                    digest,
                    temporary,
                )
        finally:
            uploads.unlink(temporary)
        if outcome in ("stored", "duplicate"):
            return {"ok": True, "received": index, "size": size}
        if outcome == "conflict":
            raise HTTPException(
                status_code=409,
                detail="a different chunk is already stored at this index.",
            )
        if outcome == "too_large":
            raise HTTPException(
                status_code=413,
                detail=f"the file must not exceed {config.max_file_bytes} bytes.",
            )
        if outcome == "closed":
            raise HTTPException(
                status_code=409, detail="This upload is no longer open."
            )
        if outcome == "io_error":
            raise HTTPException(
                status_code=503,
                detail="the chunk could not be finalised; please retry it.",
            )
        raise HTTPException(status_code=404, detail="Upload not found.")

    @app.post("/api/uploads/{upload_id}/complete")
    def complete_upload(
        upload_id: str,
        body: CompleteBody,
        request: Request,
        conn: sqlite3.Connection = Depends(get_db),
        user: CurrentUser = Depends(require_user),
    ) -> dict[str, str]:
        config: Config = request.app.state.config
        row = _owned_upload(conn, user, upload_id)
        if str(row["source"]) == "link":
            raise HTTPException(
                status_code=409,
                detail="This upload was fetched from a link.",
            )
        if row["state"] != "open":
            raise HTTPException(
                status_code=409, detail="This upload is not open."
            )
        if body.chunks <= 0 or body.chunks > config.max_chunks:
            raise HTTPException(
                status_code=400,
                detail=f"chunks must be between 1 and {config.max_chunks}.",
            )
        if not db.begin_upload_completion(conn, user.id, upload_id):
            raise HTTPException(
                status_code=409, detail="This upload is not open."
            )
        completed = False
        discard = False
        try:
            chunks = db.list_upload_chunks(conn, user.id, upload_id)
            present = {int(chunk["idx"]) for chunk in chunks}
            expected_hashes = {
                int(chunk["idx"]): str(chunk["sha256"])
                for chunk in chunks
                if chunk["sha256"]
            }
            missing = [index for index in range(body.chunks) if index not in present]
            if missing:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        "missing chunks: "
                        + ", ".join(str(index) for index in missing[:10])
                    ),
                )
            with uploads.CompletionHeartbeat(
                config.db_path, user.id, upload_id
            ):
                try:
                    path, total = uploads.assemble(
                        config.incoming_dir,
                        upload_id,
                        body.chunks,
                        config.max_file_bytes,
                        expected_hashes,
                    )
                except uploads.MissingChunks as exc:
                    raise HTTPException(
                        status_code=400, detail=str(exc)
                    ) from exc
                except uploads.ChunkCorrupt as exc:
                    discard = True
                    raise HTTPException(
                        status_code=422, detail=str(exc)
                    ) from exc
                except uploads.FileTooLarge as exc:
                    discard = True
                    raise HTTPException(
                        status_code=413, detail=str(exc)
                    ) from exc
                try:
                    seconds = uploads.probe_media(
                        path, config.max_duration_seconds
                    )
                except (uploads.MediaInvalid, uploads.DurationTooLong) as exc:
                    discard = True
                    raise HTTPException(
                        status_code=422, detail=str(exc)
                    ) from exc
            job_id = uploads.new_id()
            with db.transaction(conn):
                if db.count_queued_jobs(conn, user.id) >= config.max_queued_jobs:
                    raise HTTPException(
                        status_code=429,
                        detail=db.QUEUE_FULL_MESSAGE,
                    )
                if not db.mark_upload_complete(
                    conn, user.id, upload_id, total, from_state="completing"
                ):
                    raise HTTPException(
                        status_code=409, detail="This upload is not open."
                    )
                db.insert_job(
                    conn,
                    user.id,
                    job_id,
                    source=str(row["source"]),
                    model=str(row["model"]),
                    upload_id=upload_id,
                    title=row["title"],
                    language=row["language"],
                    state="queued",
                    audio_seconds=seconds,
                    allow_overflow=bool(int(row["allow_overflow"])),
                )
            completed = True
        finally:
            if not completed:
                if discard:
                    _discard_upload_files(
                        config, conn, user.id, upload_id
                    )
                _undo_completion(config, conn, user.id, upload_id)
        _evict_chunk_lock(request, upload_id)
        try:
            uploads.remove_chunks(config.incoming_dir, upload_id)
        except (uploads.UploadPathError, OSError):
            logger.warning("could not remove chunks for upload %s", upload_id)
        return {"job_id": job_id}

    @app.post("/api/links", status_code=201)
    def create_link(
        body: LinkBody,
        request: Request,
        conn: sqlite3.Connection = Depends(get_db),
        user: CurrentUser = Depends(require_user),
    ) -> dict[str, str]:
        config: Config = request.app.state.config
        _check_model(config, body.model)
        _check_language(body.model, body.language)
        _check_speakers(body.expected_speakers)
        try:
            links.validate_link(body.url)
        except links.LinkRefused as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        title = _clean_title(body.title)
        upload_id = uploads.new_id()
        job_id = uploads.new_id()
        outcome = db.insert_link_fetch(
            conn,
            user.id,
            upload_id,
            job_id,
            body.model,
            body.language,
            title,
            body.expected_speakers,
            config.max_queued_jobs,
            config.max_user_link_fetches,
            allow_overflow=_overflow_consent(config, body.allow_overflow),
        )
        if outcome == "queued_cap":
            raise HTTPException(
                status_code=429,
                detail="Too many queued jobs. Wait for one to finish.",
            )
        if outcome == "fetch_cap":
            raise HTTPException(
                status_code=429,
                detail="Too many links downloading. Wait for one to finish.",
            )
        try:
            request.app.state.link_fetcher.submit(
                user.id, upload_id, job_id, body.url
            )
        except RuntimeError:
            db.fail_fetching_job(
                conn, user.id, job_id, "the server is shutting down"
            )
            db.mark_upload_abandoned(conn, user.id, upload_id)
            conn.commit()
            raise HTTPException(
                status_code=503,
                detail="The server is shutting down. Try again.",
            )
        return {"job_id": job_id}

    @app.get("/api/jobs")
    def list_jobs_route(
        conn: sqlite3.Connection = Depends(get_db),
        user: CurrentUser = Depends(require_user),
    ) -> dict[str, list[dict[str, object]]]:
        return {
            "jobs": [
                _job_view(row) for row in db.list_jobs(conn, user.id, limit=200)
            ]
        }

    @app.get("/api/jobs/{job_id}")
    def read_job(
        job_id: str,
        conn: sqlite3.Connection = Depends(get_db),
        user: CurrentUser = Depends(require_user),
    ) -> dict[str, object]:
        return _job_view(_owned_job(conn, user, job_id))

    @app.get("/api/jobs/{job_id}/transcript")
    def read_transcript(
        job_id: str,
        conn: sqlite3.Connection = Depends(get_db),
        user: CurrentUser = Depends(require_user),
    ) -> dict[str, object]:
        row = _owned_job(conn, user, job_id)
        return {
            "job": _job_view(row),
            "segments": _transcript_segments(conn, user.id, job_id),
        }

    @app.get("/api/search")
    def search_all(
        q: str = "",
        limit: int = Query(default=50, ge=1, le=100),
        conn: sqlite3.Connection = Depends(get_db),
        user: CurrentUser = Depends(require_user),
    ) -> dict[str, object]:
        query = q.strip()
        if "\x00" in query:
            raise HTTPException(
                status_code=400, detail="q must not contain null characters."
            )
        if len(query) > MAX_SEARCH_QUERY_LENGTH:
            raise HTTPException(
                status_code=400,
                detail=(
                    "q must be at most"
                    f" {MAX_SEARCH_QUERY_LENGTH} characters."
                ),
            )
        rows = db.search_segments(conn, user.id, query, limit)
        return {
            "query": query,
            "results": [
                {
                    "job_id": str(row["job_id"]),
                    "title": row["title"],
                    "idx": int(row["idx"]),
                    "start": float(row["start"]),
                    "end": float(row["end"]),
                    "text": str(row["text"]),
                    "speaker": row["speaker"],
                }
                for row in rows
            ],
        }

    @app.get("/api/jobs/{job_id}/download.{fmt}")
    def download_transcript(
        job_id: str,
        fmt: str,
        conn: sqlite3.Connection = Depends(get_db),
        user: CurrentUser = Depends(require_user),
    ) -> Response:
        row = _owned_job(conn, user, job_id)
        if fmt not in exports.FORMATS:
            raise HTTPException(status_code=404, detail="Not found.")
        body, media_type = exports.render(
            db.get_segments(conn, user.id, job_id), fmt
        )
        return Response(
            content=body,
            media_type=media_type,
            headers={
                "Content-Disposition": (
                    'attachment; filename="'
                    + exports.filename(row["title"], fmt)
                    + '"'
                )
            },
        )

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel_job(
        job_id: str,
        request: Request,
        conn: sqlite3.Connection = Depends(get_db),
        user: CurrentUser = Depends(require_user),
    ) -> dict[str, object]:
        config: Config = request.app.state.config
        row = _owned_job(conn, user, job_id)
        state = str(row["state"])
        if state in ("queued", "fetching"):
            if not db.mark_job_cancelled(conn, user.id, job_id):
                raise HTTPException(
                    status_code=409, detail="This job is no longer cancellable."
                )
            upload_id = row["upload_id"]
            if upload_id and uploads.is_valid_id(str(upload_id)):
                db.mark_upload_abandoned(conn, user.id, str(upload_id))
                conn.commit()
                _evict_chunk_lock(request, str(upload_id))
            _delete_job_audio(config, conn, user.id, row)
            return {"ok": True, "state": "cancelled"}
        if state == "running":
            db.request_job_cancel(conn, user.id, job_id)
            return {"ok": True, "state": "cancel_requested"}
        raise HTTPException(
            status_code=409, detail="This job cannot be cancelled."
        )

    @app.delete("/api/jobs/{job_id}")
    def delete_job(
        job_id: str,
        request: Request,
        conn: sqlite3.Connection = Depends(get_db),
        user: CurrentUser = Depends(require_user),
    ) -> dict[str, bool]:
        config: Config = request.app.state.config
        row = _owned_job(conn, user, job_id)
        if str(row["state"]) == "running":
            db.request_job_cancel(conn, user.id, job_id)
        _delete_job_audio(config, conn, user.id, row)
        if not db.delete_job(conn, user.id, job_id):
            raise HTTPException(status_code=404, detail="Job not found.")
        return {"ok": True}

    return app


def setup_logging(config: Config) -> None:
    """Log to stdout and to ``data\\hosted\\server.log``."""

    config.ensure_dirs()
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for handler in list(root.handlers):
        root.removeHandler(handler)
    stream = logging.StreamHandler()
    stream.setFormatter(formatter)
    file_handler = logging.FileHandler(config.log_path, encoding="utf-8")
    file_handler.setFormatter(formatter)
    root.addHandler(stream)
    root.addHandler(file_handler)


def uvicorn_configs(
    app,
    config: Config,
    lan_port: int = 8443,
    lan_host: str = "0.0.0.0",
):
    """The HTTP and HTTPS uvicorn configurations for ``--lan``.

    The HTTPS server reuses the same FastAPI app but runs with its lifespan
    disabled: only the HTTP listener starts the cleanup thread and link pool.
    """

    import uvicorn

    paths = certs.certificate_paths(config.certs_dir)
    if not certs.server_configured(config.certs_dir):
        raise certs.CertsError(
            "no HTTPS certificate found; run: python -m server.certs init"
        )
    common = {
        "log_config": None,
        "access_log": False,
        "proxy_headers": config.trust_proxy_headers,
    }
    http = uvicorn.Config(
        app,
        host=config.host,
        port=config.port,
        lifespan="auto",
        **common,
    )
    https = uvicorn.Config(
        app,
        host=lan_host,
        port=lan_port,
        ssl_keyfile=str(paths.server_key),
        ssl_certfile=str(paths.server_cert),
        lifespan="off",
        **common,
    )
    return http, https


def serve(config: Config) -> None:
    import uvicorn

    setup_logging(config)
    app = create_app(config)
    logger.info(
        "Myna server listening on http://%s:%s (data: %s)",
        config.host,
        config.port,
        config.data_dir,
    )
    uvicorn.run(
        app,
        host=config.host,
        port=config.port,
        log_config=None,
        access_log=False,
        proxy_headers=config.trust_proxy_headers,
    )


async def _serve_both(http_config, https_config) -> None:
    import uvicorn

    http_server = uvicorn.Server(http_config)
    https_server = uvicorn.Server(https_config)
    http_task = asyncio.create_task(http_server.serve())
    https_task = None
    try:
        while not http_server.started:
            if http_task.done():
                await http_task
            await asyncio.sleep(0.02)
        https_task = asyncio.create_task(https_server._serve())
        await asyncio.wait(
            {http_task, https_task}, return_when=asyncio.FIRST_COMPLETED
        )
    finally:
        http_server.should_exit = True
        https_server.should_exit = True
        tasks = [http_task] if https_task is None else [http_task, https_task]
        results = await asyncio.gather(*tasks, return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException):
            raise result


def serve_lan(config: Config, lan_port: int = 8443) -> None:
    """Serve HTTP on loopback and HTTPS on every interface (``--lan``)."""

    setup_logging(config)
    app = create_app(config)
    try:
        http_config, https_config = uvicorn_configs(
            app, config, lan_port=lan_port
        )
    except certs.CertsError as exc:
        logger.error("%s", exc)
        raise SystemExit(2) from exc

    logger.info(
        "Myna HTTP on http://%s:%s (data: %s)",
        config.host,
        config.port,
        config.data_dir,
    )
    logger.info("Myna HTTPS on port %s (all interfaces)", lan_port)
    for url in certs.phone_urls(lan_port):
        logger.info(
            "Phone URL: %s/   certificate setup: %s/setup-phone",
            url,
            url,
        )
    asyncio.run(_serve_both(http_config, https_config))
