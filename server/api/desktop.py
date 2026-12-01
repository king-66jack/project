"""T-028 desktop authentication, health/shutdown and same-origin static files.

Desktop mode is opt-in through ``STUDYHACK_DESKTOP_TOKEN``.  Authentication is
implemented as pure ASGI middleware so upload bodies and SSE streams are never
buffered.  The token is accepted only in the designated cookie or header; it is
never copied into a URL, response, ready file or child-process environment.
"""

from __future__ import annotations

import hmac
import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .errors import ApiError, error_body

LOGGER = logging.getLogger("studyhack.api.desktop")

DESKTOP_TOKEN_ENV = "STUDYHACK_DESKTOP_TOKEN"
DESKTOP_COOKIE_NAME = "studyhack_desktop_token"
DESKTOP_HEADER_NAME = "x-studyhack-token"


def desktop_token_from_env() -> Optional[str]:
    """Return the opt-in token; a present but blank value must fail closed."""
    if DESKTOP_TOKEN_ENV not in os.environ:
        return None
    return validate_desktop_token(os.environ.get(DESKTOP_TOKEN_ENV, ""))


def validate_desktop_token(token: Optional[str]) -> Optional[str]:
    if token is None:
        return None
    value = str(token)
    if not value or not value.strip():
        raise ValueError("STUDYHACK_DESKTOP_TOKEN must be non-empty in desktop mode")
    return value


def _tokens_match(expected: str, supplied: str) -> bool:
    return hmac.compare_digest(
        expected.encode("utf-8", "surrogatepass"),
        supplied.encode("utf-8", "surrogatepass"),
    )


class DesktopAuthMiddleware:
    """Guard every HTTP request except the exact ``GET /api/health`` contract."""

    def __init__(self, app: ASGIApp, token: Optional[str]):
        self.app = app
        self.token = token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self.token is None:
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method") or "").upper()
        path = str(scope.get("path") or "")
        if method == "GET" and path == "/api/health":
            await self.app(scope, receive, send)
            return

        headers: Dict[str, str] = {}
        for raw_name, raw_value in scope.get("headers") or ():
            name = raw_name.decode("latin-1").lower()
            if name in (DESKTOP_HEADER_NAME, "cookie"):
                headers[name] = raw_value.decode("latin-1")

        supplied = headers.get(DESKTOP_HEADER_NAME, "")
        if not supplied:
            supplied = _cookie_token(headers.get("cookie", ""))

        if not supplied or not _tokens_match(self.token, supplied):
            response = JSONResponse(
                status_code=401,
                content=error_body("unauthorized", "a valid desktop token is required"),
                headers={"WWW-Authenticate": "Token", "Cache-Control": "no-store"},
            )
            await response(scope, receive, send)
            return

        app_state = getattr(scope.get("app"), "state", None)
        if getattr(app_state, "shutdown_requested", False):
            response = JSONResponse(
                status_code=409,
                content=error_body("shutting_down", "the desktop sidecar is shutting down"),
                headers={"Cache-Control": "no-store"},
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


def _cookie_token(cookie_header: str) -> str:
    """Read only the frozen cookie, without URL/query fallback or token logging."""
    for part in str(cookie_header or "").split(";"):
        name, separator, value = part.strip().partition("=")
        if separator and name == DESKTOP_COOKIE_NAME:
            return value
    return ""


router = APIRouter(tags=["desktop"])


@router.get("/api/health")
async def health() -> JSONResponse:
    """No model/path/hardware probing and no fields beyond the frozen status."""
    return JSONResponse({"status": "ok"}, headers={"Cache-Control": "no-store"})


def _schedule_shutdown(app: Any) -> None:
    callback = getattr(app.state, "shutdown_callback", None)
    if callable(callback):
        # Let the 200 response reach Electron before Uvicorn closes connections.
        import asyncio

        loop = asyncio.get_running_loop()
        loop.call_later(0.05, callback)


@router.post("/api/shutdown")
async def shutdown(request: Request) -> JSONResponse:
    """Stop the Runner/child tree before returning 200, then stop the sidecar."""
    app = request.app
    lock = app.state.shutdown_lock
    if not lock.acquire(blocking=False):
        raise ApiError(409, "shutdown_in_progress", "desktop shutdown is already in progress")

    app.state.shutdown_requested = True
    try:
        import asyncio

        try:
            await asyncio.to_thread(app.state.runner_stopper)
        except Exception as exc:
            # Never log exception text here: it may contain inherited environment
            # values.  The CLI observes this flag and exits non-zero.
            app.state.shutdown_failed = True
            LOGGER.error("runner cleanup failed (%s)", type(exc).__name__)
            _schedule_shutdown(app)
            raise ApiError(500, "shutdown_failed", "runner cleanup failed") from exc
    finally:
        lock.release()

    _schedule_shutdown(app)
    return JSONResponse({"status": "shutting_down"}, headers={"Cache-Control": "no-store"})


def install_static_routes(app: ASGIApp, web_dist: Path) -> None:
    """Serve ``web/dist`` and ``/demo/`` with an API-safe SPA fallback."""
    static_files = StaticFiles(directory=str(Path(web_dist)), html=True, check_dir=False)

    async def spa(request: Request, path: str = "") -> Response:
        # Unknown API routes must remain JSON 404s, never the React index.
        if path == "api" or path.startswith("api/"):
            raise ApiError(404, "not_found", "API route not found")
        try:
            return await static_files.get_response(path, request.scope)
        except StarletteHTTPException as exc:
            if exc.status_code != 404:
                raise
            # Demo is an independent static site: missing demo resources must not
            # silently load the production SPA (DESIGN §8.2).
            if path == "demo" or path.startswith("demo/"):
                raise
            return await static_files.get_response("index.html", request.scope)

    app.add_api_route("/", spa, methods=["GET", "HEAD"], name="desktop_index")
    app.add_api_route("/{path:path}", spa, methods=["GET", "HEAD"], name="desktop_spa")


__all__ = [
    "DESKTOP_COOKIE_NAME",
    "DESKTOP_HEADER_NAME",
    "DESKTOP_TOKEN_ENV",
    "DesktopAuthMiddleware",
    "desktop_token_from_env",
    "health",
    "install_static_routes",
    "router",
    "shutdown",
    "validate_desktop_token",
]
