"""Unified error body ``{code, message}`` for 400/404/409/507 (DESIGN §7).

Every semantic error of the API is raised as :class:`ApiError`; framework level
errors (bad route, unparsable body, unhandled crash) are converted here as well
so a client never sees FastAPI's default ``{"detail": ...}`` shape.
"""

from __future__ import annotations

import json
import logging
from typing import Dict, Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

LOGGER = logging.getLogger("studyhack.api.errors")

# Fallback code per HTTP status when a route/framework raises without one.
DEFAULT_CODES = {
    400: "bad_request",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    415: "unsupported_media_type",
    422: "invalid_request",
    500: "internal_error",
    507: "insufficient_disk",
}


def error_body(code: str, message: str) -> Dict[str, str]:
    """The one and only error payload shape (DESIGN §7)."""
    return {"code": str(code), "message": str(message)}


class ApiError(Exception):
    """Semantic API error rendered as ``{code, message}`` with ``status_code``."""

    def __init__(self, status_code: int, code: str, message: str):
        super().__init__("{} {}: {}".format(status_code, code, message))
        self.status_code = int(status_code)
        self.code = str(code)
        self.message = str(message)

    def to_response(self, headers: Optional[Dict[str, str]] = None) -> JSONResponse:
        return JSONResponse(
            status_code=self.status_code,
            content=error_body(self.code, self.message),
            headers=headers,
        )


def install_error_handlers(app: FastAPI) -> None:
    """Register the unified handlers on ``app`` (idempotent per app instance)."""

    @app.exception_handler(ApiError)
    async def _handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
        return exc.to_response()

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # Design §7.1 requires 400 (never FastAPI's 422) for bad input.
        detail = _validation_detail(exc)
        return JSONResponse(
            status_code=400, content=error_body("invalid_request", detail)
        )

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_error(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        status = int(exc.status_code)
        detail = exc.detail if isinstance(exc.detail, str) else json.dumps(
            exc.detail, ensure_ascii=False
        )
        code = DEFAULT_CODES.get(status, "http_{0}".format(status))
        return JSONResponse(
            status_code=status,
            content=error_body(code, detail or code),
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        LOGGER.exception("unhandled API error on %s %s", request.method, request.url.path)
        return JSONResponse(
            status_code=500,
            content=error_body("internal_error", "{0}: {1}".format(type(exc).__name__, exc)),
        )


def _validation_detail(exc: RequestValidationError) -> str:
    parts = []
    for item in exc.errors() or []:
        location = ".".join(str(part) for part in item.get("loc") or ())
        message = str(item.get("msg") or "invalid value")
        parts.append("{0}: {1}".format(location, message) if location else message)
    return "; ".join(parts) or "invalid request"


__all__ = ["ApiError", "DEFAULT_CODES", "error_body", "install_error_handlers"]