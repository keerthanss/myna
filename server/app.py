"""FastAPI application for the hosted Myna service.

Endpoints are limited to health, accounts and personal tokens in this
milestone. Uploads, transcription and the web pages arrive in later briefs.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterator, Literal, Mapping

from fastapi import Depends, FastAPI, HTTPException, Path, Request, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse

from . import auth, db
from .config import Config, configure_temp, load_config

logger = logging.getLogger(__name__)

UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
API_BODY_PATHS = frozenset({"/api/login", "/api/tokens"})
PUBLIC_UNSAFE_PATHS = frozenset({"/api/login"})
MAX_API_BODY_BYTES = 8 * 1024
MAX_USERNAME_LENGTH = 64
MAX_PASSWORD_LENGTH = 1024
MAX_TOKEN_ID = 2**62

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
    """Reject oversized bodies on the login and token-creation routes."""

    def __init__(self, app, max_bytes: int, paths: frozenset[str]) -> None:
        self.app = app
        self.max_bytes = max_bytes
        self.paths = paths

    async def __call__(self, scope, receive, send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] not in UNSAFE_METHODS
            or scope["path"] not in self.paths
        ):
            await self.app(scope, receive, send)
            return

        declared = Headers(scope=scope).get("content-length")
        if declared is not None and declared.isdigit():
            if int(declared) > self.max_bytes:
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


def create_app(config: Config | None = None) -> FastAPI:
    config = config or load_config()
    configure_temp(config)
    config.ensure_dirs()

    conn = db.connect(config.db_path)
    try:
        db.init_db(conn)
    finally:
        conn.close()

    app = FastAPI(
        title="Myna",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.config = config
    app.state.login_limiter = auth.LoginRateLimiter()

    app.add_middleware(
        ApiBodyLimitMiddleware,
        max_bytes=MAX_API_BODY_BYTES,
        paths=API_BODY_PATHS,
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
