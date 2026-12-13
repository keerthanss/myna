"""HTML pages, static assets and the service worker for the web app.

Pages authenticate with the session cookie only (never a Bearer token), the
same cookie ``require_user`` reads. Signed-out visitors are redirected to
``/login``. Every response here carries the security headers from the app's
middleware; HTML is never cached because it depends on the session.

Writes through the page routes are deliberately limited to reading files
inside ``server/web``: every path is resolved and refused unless it stays in
that folder.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Iterator

from fastapi import Depends, FastAPI, HTTPException, Request
from starlette.responses import RedirectResponse, Response

from . import auth, certs, db, uploads

WEB_DIR = Path(__file__).resolve().parent / "web"

MEDIA_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
}
STATIC_TYPES = {
    suffix: media for suffix, media in MEDIA_TYPES.items() if suffix != ".html"
}
PAGE_CACHE = "no-store"
STATIC_CACHE = "public, max-age=300"


def get_db(request: Request) -> Iterator[sqlite3.Connection]:
    conn = db.connect(request.app.state.config.db_path)
    try:
        yield conn
    finally:
        conn.close()


def page_user(
    request: Request, conn: sqlite3.Connection
) -> sqlite3.Row | None:
    """The signed-in user for a page request, or None."""

    cookie = request.cookies.get(auth.SESSION_COOKIE)
    if not cookie:
        return None
    return db.session_user(conn, auth.hash_token(cookie))


def _login_redirect() -> RedirectResponse:
    return RedirectResponse("/login", status_code=302)


def _file_response(path: Path, cache: str) -> Response:
    try:
        body = path.read_bytes()
    except OSError as exc:
        raise HTTPException(status_code=404, detail="Not found.") from exc
    return Response(
        content=body,
        media_type=MEDIA_TYPES[path.suffix.lower()],
        headers={"Cache-Control": cache},
    )


def _static_path(relative: str) -> Path | None:
    """Resolve a static path, refusing anything outside ``server/web``."""

    if not relative or "\\" in relative or ":" in relative:
        return None
    if relative.startswith("/"):
        return None
    root = WEB_DIR.resolve()
    try:
        candidate = (WEB_DIR / relative).resolve()
        candidate.relative_to(root)
    except (OSError, ValueError):
        return None
    if candidate.suffix.lower() not in STATIC_TYPES or not candidate.is_file():
        return None
    return candidate


def register(app: FastAPI) -> None:
    """Add the page and static routes to ``app``."""

    def page(name: str) -> Response:
        return _file_response(WEB_DIR / name, PAGE_CACHE)

    @app.get("/login", include_in_schema=False)
    def login_page(
        request: Request, conn: sqlite3.Connection = Depends(get_db)
    ) -> Response:
        if page_user(request, conn) is not None:
            return RedirectResponse("/", status_code=302)
        return page("login.html")

    @app.get("/", include_in_schema=False)
    def jobs_page(
        request: Request, conn: sqlite3.Connection = Depends(get_db)
    ) -> Response:
        if page_user(request, conn) is None:
            return _login_redirect()
        return page("index.html")
    @app.get("/jobs/{job_id}", include_in_schema=False)
    def transcript_page(
        job_id: str,
        request: Request,
        conn: sqlite3.Connection = Depends(get_db),
    ) -> Response:
        user = page_user(request, conn)
        if user is None:
            return _login_redirect()
        if not uploads.is_valid_id(job_id):
            raise HTTPException(status_code=404, detail="Job not found.")
        if db.get_job(conn, int(user["id"]), job_id) is None:
            raise HTTPException(status_code=404, detail="Job not found.")
        return page("job.html")

    @app.get("/search", include_in_schema=False)
    def search_page(
        request: Request, conn: sqlite3.Connection = Depends(get_db)
    ) -> Response:
        if page_user(request, conn) is None:
            return _login_redirect()
        return page("search.html")

    @app.get("/settings", include_in_schema=False)
    def settings_page(
        request: Request, conn: sqlite3.Connection = Depends(get_db)
    ) -> Response:
        if page_user(request, conn) is None:
            return _login_redirect()
        return page("settings.html")

    @app.get("/record", include_in_schema=False)
    def record_page(
        request: Request, conn: sqlite3.Connection = Depends(get_db)
    ) -> Response:
        if page_user(request, conn) is None:
            return _login_redirect()
        return page("record.html")

    @app.get("/setup-phone", include_in_schema=False)
    def setup_phone_page() -> Response:
        # Public: the phone cannot sign in before it trusts the certificate.
        return page("setup-phone.html")

    @app.get("/ca.crt", include_in_schema=False)
    def certificate_authority(request: Request) -> Response:
        # Public, and only ever the CA certificate: never a private key.
        path = request.app.state.config.certs_dir / certs.CA_CERT_NAME
        try:
            body = path.read_bytes()
        except OSError as exc:
            raise HTTPException(status_code=404, detail="Not found.") from exc
        return Response(
            content=body,
            media_type=certs.CA_MEDIA_TYPE,
            headers={
                "Content-Disposition": 'attachment; filename="myna-ca.crt"',
                "Cache-Control": "no-cache",
            },
        )

    @app.get("/static/{path:path}", include_in_schema=False)
    def static_file(path: str) -> Response:
        resolved = _static_path(path)
        if resolved is None:
            raise HTTPException(status_code=404, detail="Not found.")
        return _file_response(resolved, STATIC_CACHE)

    @app.get("/sw.js", include_in_schema=False)
    def service_worker() -> Response:
        response = _file_response(WEB_DIR / "sw.js", PAGE_CACHE)
        response.headers["Service-Worker-Allowed"] = "/"
        return response