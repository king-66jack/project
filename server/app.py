"""FastAPI application for the local single-user studyHack API (T-003).

Frozen contracts: docs/DESIGN.md §7 (paths/fields/SSE/artifacts), docs/SPEC.md
§5/§8.  Business routes are exactly the §7 set:

    POST /api/jobs                          upload  -> 202 {id,status}
    GET  /api/jobs                          history -> {jobs:[...]} (§7.7)
    GET  /api/jobs/{id}                     query   -> §7.2 payload
    POST /api/jobs/{id}/cancel              cancel  -> {status}
    DELETE /api/jobs/{id}                   delete  -> {id,deleted:true} (§7.7)
    GET  /api/jobs/{id}/events              SSE     -> id/data frames
    GET  /api/jobs/{id}/failures            translate unit failures (§7.10)
    GET  /api/voices                        voice catalogue (Odette default)
    GET  /api/glossaries                    course glossary catalogue (§7.9)
    POST /api/glossaries/{course}           import a course glossary (§7.9)
    DELETE /api/glossaries/{course}         remove a course glossary (§7.9)
    GET  /api/jobs/{id}/artifacts/{kind}    whitelisted file service

The API process never imports or loads inference models (DESIGN §1/§4): every
unit of work runs in a T-004 Runner child process.  The Runner worker thread is
started on app startup and stopped (killing any running child tree) on shutdown.
"""

from __future__ import annotations

import logging
import sys
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Optional

SERVER_DIR = Path(__file__).resolve().parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from fastapi import FastAPI  # noqa: E402  (path bootstrap must run first)
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402

from api.artifacts import router as artifacts_router  # noqa: E402
from api.desktop import (  # noqa: E402
    DesktopAuthMiddleware,
    desktop_token_from_env,
    install_static_routes,
    router as desktop_router,
    validate_desktop_token,
)
from api.deps import (  # noqa: E402
    configure_project_root,
    explicit_project_root,
    start_runner,
    stop_runner,
)
from api.errors import install_error_handlers  # noqa: E402
from api.glossaries import router as glossaries_router  # noqa: E402
from api.jobs import router as jobs_router  # noqa: E402
from api.voices import router as voices_router  # noqa: E402

LOGGER = logging.getLogger("studyhack.api")

# The Vite dev server (T-005) is a different localhost origin; a single-user
# machine app may call its own API cross-port.  This does not expose the API
# beyond loopback (no public deployment in scope, SPEC §8).
LOCALHOST_ORIGIN_REGEX = r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$"


@asynccontextmanager
async def _app_lifespan(
    app: FastAPI, runner_stopper: Optional[Callable[[], Any]] = None
) -> AsyncIterator[None]:
    """Start the single Runner worker and always clean it up, even on failure."""
    try:
        runner = start_runner()
        problems = runner.preflight()
        if problems:
            # T-036: read-only routes (/api/voices) stay available, but an
            # incomplete runtime/models is reported as an ERROR with the
            # resolved interpreters and model root; jobs fail at submit time.
            LOGGER.error(
                "runner preflight failed (环境未安装，请运行环境自检): %s", "; ".join(problems)
            )
            LOGGER.error("runner environment: %s", runner.environment_report())
        LOGGER.info("runner started (jobs_root=%s)", runner.store.jobs_root)
        yield
    finally:
        stopper = runner_stopper or stop_runner
        stopper()
        LOGGER.info("runner stopped")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Default Uvicorn/test lifespan; monkeypatchable module hooks stay intact."""
    async with _app_lifespan(app):
        yield


_ENV_TOKEN = object()


def _default_web_dist() -> Path:
    root = explicit_project_root() or SERVER_DIR.parent
    return root / "web" / "dist"


def create_app(
    desktop_token: Any = _ENV_TOKEN,
    *,
    web_dist: Optional[Path] = None,
    runner_stopper: Optional[Callable[[], Any]] = None,
    shutdown_callback: Optional[Callable[[], None]] = None,
) -> FastAPI:
    """Build the frozen API plus opt-in T-028 desktop/static wiring.

    The environment is authoritative: if ``STUDYHACK_DESKTOP_TOKEN`` is set,
    no factory argument can disable or replace it.  With the variable absent,
    ordinary ``uvicorn app:app`` and the legacy bat/dev path remain token-free.
    """
    configure_project_root()
    token = desktop_token_from_env()
    if desktop_token is not _ENV_TOKEN:
        explicit_token = validate_desktop_token(desktop_token)
        if token is not None and explicit_token is not None and token != explicit_token:
            raise ValueError("explicit desktop token does not match STUDYHACK_DESKTOP_TOKEN")
        if token is None:
            token = explicit_token
    static_root = Path(web_dist) if web_dist is not None else _default_web_dist()

    app_lifespan = lifespan
    if runner_stopper is not None:
        @asynccontextmanager
        async def app_lifespan(application: FastAPI) -> AsyncIterator[None]:
            async with _app_lifespan(application, runner_stopper):
                yield

    app = FastAPI(title="studyHack API", version="0.1.0", lifespan=app_lifespan)
    app.state.shutdown_lock = threading.Lock()
    app.state.shutdown_requested = False
    app.state.shutdown_failed = False
    app.state.shutdown_callback = shutdown_callback
    # Resolve the module-level default at call time for existing test patches.
    app.state.runner_stopper = runner_stopper or (lambda: stop_runner())

    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=LOCALHOST_ORIGIN_REGEX,
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )
    # Last added is outermost: authentication runs before CORS/static/routes and
    # never consumes an upload body or buffers an SSE response.
    app.add_middleware(DesktopAuthMiddleware, token=token)
    install_error_handlers(app)
    app.include_router(jobs_router)
    app.include_router(voices_router)
    app.include_router(glossaries_router)
    app.include_router(artifacts_router)
    app.include_router(desktop_router)
    install_static_routes(app, static_root)
    return app


app = create_app()

__all__ = ["app", "create_app", "lifespan"]