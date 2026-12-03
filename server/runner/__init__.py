"""Server-side pipeline Runner package (T-004).

Owned by backend; the HTTP/SSE routes stay in ``server/app.py`` (T-003).
The API process only holds this Runner object -- it never imports model code:

    from runner import get_runner
    runner = get_runner().start()
    runner.create_job(uploaded_path, voice_id)   # -> queued job
    runner.status(job_id); runner.cancel(job_id); runner.retry(job_id)
    runner.store.tail(job_id, after_seq)         # SSE event source (events.jsonl)
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Optional

from .context import JobContext, RunnerSettings, build_context
from .models import (
    ARTIFACT_KINDS,
    DEFAULT_VOICE_ID,
    RETRYABLE_STATUSES,
    SCHEMA_VERSION,
    STAGE_VALUES,
    STATUS_VALUES,
    TERMINAL_STATUSES,
    JobState,
    Stage,
    Status,
    make_error,
)
from .paths import JobPaths, job_paths
from .process import ProcessManager, ProcessResult, archive_stage_log, pid_alive
from .runner import (
    JobConflict,
    JobNotFound,
    Runner,
    RunnerError,
    STAGE_ORDER,
    imported_model_modules,
    new_job_id,
)
from .store import JobStore
from .stages import STAGE_PLANS, StagePlan

DEFAULT_JOBS_ROOT = Path(__file__).resolve().parents[2] / "resource" / "jobs"

_service: Optional[Runner] = None
_service_lock = threading.Lock()


def create_runner(
    jobs_root: Optional[Path] = None,
    settings: Optional[RunnerSettings] = None,
) -> Runner:
    """Build an independent Runner (used by tests/self-check with temp roots)."""
    resolved_settings = settings or RunnerSettings.default()
    if jobs_root is not None:
        resolved_settings.jobs_root = Path(jobs_root)
    store = JobStore(resolved_settings.jobs_root)
    return Runner(store=store, settings=resolved_settings)


def get_runner() -> Runner:
    """Process-wide singleton Runner (not started until ``.start()``)."""
    global _service
    with _service_lock:
        if _service is None:
            _service = create_runner()
        return _service


def reset_runner() -> None:
    """Stop and drop the singleton (shutdown hook / tests)."""
    global _service
    with _service_lock:
        if _service is not None:
            _service.stop()
        _service = None


__all__ = [
    "ARTIFACT_KINDS",
    "DEFAULT_JOBS_ROOT",
    "DEFAULT_VOICE_ID",
    "JobConflict",
    "JobContext",
    "JobNotFound",
    "JobPaths",
    "JobState",
    "JobStore",
    "ProcessManager",
    "ProcessResult",
    "RETRYABLE_STATUSES",
    "Runner",
    "RunnerError",
    "RunnerSettings",
    "SCHEMA_VERSION",
    "STAGE_ORDER",
    "STAGE_PLANS",
    "STAGE_VALUES",
    "STATUS_VALUES",
    "Stage",
    "StagePlan",
    "Status",
    "TERMINAL_STATUSES",
    "archive_stage_log",
    "build_context",
    "create_runner",
    "get_runner",
    "imported_model_modules",
    "job_paths",
    "make_error",
    "new_job_id",
    "pid_alive",
    "reset_runner",
]