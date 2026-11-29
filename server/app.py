"""FastAPI application for the local single-user studyHack API (T-003).

Frozen contracts: docs/DESIGN.md §7 (paths/fields/SSE/artifacts), docs/SPEC.md
§5/§8.  Business routes are exactly the §7 set:

    POST /api/jobs                          upload  -> 202 {id,status}
    GET  /api/jobs                          history -> {jobs:[...]} (§7.7)
    GET  /api/jobs/{id}                     query   -> §7.2 payload
    POST /api/jobs/{id}/cancel              cancel  -> {status}
    DELETE /api/jobs/{id}                   delete  -> {id,deleted:true} (§7.7)
    GET  /api/jobs/{id}/events              SSE     -> id/data frames
    GET  /api/voices                        voice catalogue (Odette default)
    GET  /api/jobs/{id}/artifacts/{kind}    whitelisted file service

The API process never imports or loads inference models (DESIGN §1/§4): every
unit of work runs in a T-004 Runner child process.  The Runner worker thread is
started on app startup and stopped (killing any running child tree) on shutdown.
"""

from __future__ import annotations

import logging
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

SERVER_DIR = Path(__file__).resolve().parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from fastapi import FastAPI  # noqa: E402  (path bootstrap must run first)
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402

from api.artifacts import router as artifacts_router  # noqa: E402
from api.deps import start_runner, stop_runner  # noqa: E402
from api.errors import install_error_handlers  # noqa: E402
from api.jobs import router as jobs_router  # noqa: E402
from api.voices import router as voices_router  # noqa: E402

LOGGER = logging.getLogger("studyhack.api")

# The Vite dev server (T-005) is a different localhost origin; a single-user
# machine app may call its own API cross-port.  This does not expose the API
# beyond loopback (no public deployment in scope, SPEC §8).
LOCALHOST_ORIGIN_REGEX = r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Start the single Runner worker on startup, stop it on shutdown."""
    runner = start_runner()
    problems = runner.preflight()
    if problems:
        # Incomplete environments must not block /api/voices; a submitted job
        # fails visibly through its own stage error instead.
        LOGGER.warning("runner preflight problems: %s", "; ".join(problems))
    LOGGER.info("runner started (jobs_root=%s)", runner.store.jobs_root)
    try:
        yield
    finally:
        stop_runner()
        LOGGER.info("runner stopped")


def create_app() -> FastAPI:
    app = FastAPI(title="studyHack API", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=LOCALHOST_ORIGIN_REGEX,
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )
    install_error_handlers(app)
    app.include_router(jobs_router)
    app.include_router(voices_router)
    app.include_router(artifacts_router)
    return app


app = create_app()

__all__ = ["app", "create_app", "lifespan"]