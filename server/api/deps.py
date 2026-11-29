"""Runner access for the HTTP layer (T-003), without touching T-004 logic.

Routes never import Runner internals for state: they call the public
``Runner``/``JobStore`` API only.  The dependency is a plain function so tests
can use ``app.dependency_overrides[get_runner_service]`` or point
``STUDYHACK_JOBS_ROOT`` at an isolated jobs directory.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Optional

import runner as runner_pkg
from runner import JobNotFound, JobState, Runner

from .errors import ApiError

JOBS_ROOT_ENV = "STUDYHACK_JOBS_ROOT"

_lock = threading.Lock()
_override: Optional[Runner] = None
_override_root: Optional[Path] = None


def get_runner_service() -> Runner:
    """Process-wide Runner (T-004 singleton) or an isolated one via env var."""
    raw = (os.environ.get(JOBS_ROOT_ENV) or "").strip()
    if not raw:
        return runner_pkg.get_runner()

    global _override, _override_root
    root = Path(raw).expanduser()
    with _lock:
        if _override is None or _override_root != root:
            if _override is not None:
                _override.stop()
            _override = runner_pkg.create_runner(root)
            _override_root = root
        return _override


def start_runner() -> Runner:
    """App startup hook: start the single worker thread (DESIGN §1)."""
    return get_runner_service().start()


def stop_runner() -> None:
    """App shutdown hook: stop the worker and terminate any running child tree."""
    global _override, _override_root
    with _lock:
        if _override is not None:
            _override.stop()
        _override = None
        _override_root = None
    runner_pkg.reset_runner()


def validate_job_id(job_id: str) -> str:
    """Reject ids that could escape ``resource/jobs`` before touching the store."""
    value = str(job_id or "")
    if not value or any(sep in value for sep in ("/", "\\", "..")):
        raise ApiError(400, "invalid_job_id", "invalid job id: {0!r}".format(value))
    return value


def load_job_state(runner: Runner, job_id: str) -> JobState:
    """``GET``/SSE/file-service shared lookup; missing job -> 404."""
    validate_job_id(job_id)
    try:
        return runner.status(job_id)
    except JobNotFound as exc:
        raise ApiError(
            404, "job_not_found", "job {0!r} does not exist".format(str(job_id))
        ) from exc
    except ValueError as exc:  # corrupt job.json (schema_version mismatch, bad json)
        raise ApiError(
            500, "job_state_invalid", "job {0!r} state is unreadable: {1}".format(
                str(job_id), exc
            )
        ) from exc


__all__ = [
    "JOBS_ROOT_ENV",
    "get_runner_service",
    "load_job_state",
    "start_runner",
    "stop_runner",
    "validate_job_id",
]