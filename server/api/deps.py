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
PROJECT_ROOT_ENV = "STUDYHACK_PROJECT_ROOT"
TTS_DIR_ENV = "STUDYHACK_TTS_DIR"
# T-036: runtime/models roots resolved by the shell (sidecar) and injected here.
RUNTIME_ROOT_ENV = "STUDYHACK_RUNTIME_ROOT"
MODELS_DIR_ENV = "STUDYHACK_MODELS_DIR"

_lock = threading.Lock()
_override: Optional[Runner] = None
_override_root: Optional[tuple] = None


def _optional_env_path(name: str) -> Optional[Path]:
    """Non-empty env value as a path; the server never invents data dirs."""
    raw = (os.environ.get(name) or "").strip()
    return Path(raw).expanduser() if raw else None


def explicit_project_root() -> Optional[Path]:
    """T-029 adapter: only an explicitly named source/venv project root.

    This never chooses or migrates a jobs/voices library.  Those retain their
    existing locations unless their own explicit environment overrides are set.
    """
    raw = (os.environ.get(PROJECT_ROOT_ENV) or "").strip()
    if not raw:
        if PROJECT_ROOT_ENV in os.environ:
            raise ValueError("STUDYHACK_PROJECT_ROOT must be non-empty when set")
        return None
    root = Path(raw).expanduser().resolve()
    if not root.is_dir():
        raise ValueError("STUDYHACK_PROJECT_ROOT is not a directory: {0}".format(root))
    return root


def configure_project_root() -> Optional[Path]:
    """Point builtin voice discovery at the explicit source tree, never data."""
    root = explicit_project_root()
    if root is not None and not (os.environ.get(TTS_DIR_ENV) or "").strip():
        os.environ[TTS_DIR_ENV] = str(root / "server" / "tts")
    return root


def runner_settings(
    project_root: Optional[Path] = None,
    jobs_root: Optional[Path] = None,
) -> runner_pkg.RunnerSettings:
    """Settings derived from env (T-036): jobs/runtime/models roots are explicit.

    Defaults stay exactly the developer source tree: no env override means
    ``server/*/.venv`` interpreters and ``<repo_root>/models``.
    """
    settings = runner_pkg.RunnerSettings.default(
        project_root,
        runtime_root=_optional_env_path(RUNTIME_ROOT_ENV),
        models_dir=_optional_env_path(MODELS_DIR_ENV),
    )
    if jobs_root is not None:
        settings.jobs_root = Path(jobs_root)
    return settings


def get_runner_service() -> Runner:
    """Process-wide Runner, with explicit source/data isolation when requested.

    T-036: settings are always built from the environment (never the bare
    package singleton), so ``STUDYHACK_RUNTIME_ROOT``/``STUDYHACK_MODELS_DIR``
    reach the stage children.  Without overrides the result is identical to
    ``RunnerSettings.default()``.
    """
    raw_jobs = (os.environ.get(JOBS_ROOT_ENV) or "").strip()
    project_root = explicit_project_root()
    runtime_root = _optional_env_path(RUNTIME_ROOT_ENV)
    models_dir = _optional_env_path(MODELS_DIR_ENV)

    global _override, _override_root
    jobs_root = Path(raw_jobs).expanduser() if raw_jobs else runner_pkg.DEFAULT_JOBS_ROOT
    key = (jobs_root, project_root, runtime_root, models_dir)
    with _lock:
        if _override is None or _override_root != key:
            if _override is not None:
                _override.stop()
            settings = runner_settings(project_root, jobs_root)
            _override = runner_pkg.create_runner(jobs_root, settings=settings)
            _override_root = key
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
    "MODELS_DIR_ENV",
    "PROJECT_ROOT_ENV",
    "RUNTIME_ROOT_ENV",
    "TTS_DIR_ENV",
    "configure_project_root",
    "explicit_project_root",
    "get_runner_service",
    "load_job_state",
    "runner_settings",
    "start_runner",
    "stop_runner",
    "validate_job_id",
]