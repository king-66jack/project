"""T-004 single-threaded Runner: in-memory FIFO + job.json + events.jsonl.

Contract (docs/DESIGN.md §1/§3/§4/§7.5, docs/tasks/T-004-pipeline-runner.md):
  * one worker thread, one in-memory FIFO, at most one inference child at a time;
  * the API/Runner process never imports or loads models -- stages are child
    processes of ``server/asr/.venv`` / ``server/tts/.venv``;
  * stage outputs are committed atomically and idempotently: a stage with a
    matching input fingerprint and complete outputs is skipped on retry, and a
    half-written stage never registers artifacts;
  * cancel writes ``work/cancel.flag`` and terminates the Windows process tree
    (``taskkill /T /F``), finishing in status ``cancelled``.
"""

from __future__ import annotations

import os
import queue
import shutil
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .context import (
    JobContext,
    RunnerSettings,
    build_context,
    ensure_runner_supported,
    find_input_video,
    stage_fingerprint,
)
from .models import (
    ARTIFACT_KINDS,
    SCHEMA_VERSION,
    TERMINAL_STATUSES,
    JobState,
    Stage,
    Status,
    make_error,
)
from .paths import JobPaths, safe_stem
from .process import ProcessManager, ProcessResult
from .stages import STAGE_PLANS, StagePlan
from .store import JobStore, atomic_write_bytes

STAGE_ORDER = tuple(plan.stage.value for plan in STAGE_PLANS)


class RunnerError(Exception):
    """Base class for Runner-level contract errors."""


class JobNotFound(RunnerError):
    pass


class JobConflict(RunnerError):
    """State conflict (T-003 maps this to HTTP 409)."""


def _utc_now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def new_job_id() -> str:
    return "{0}-{1}".format(time.strftime("%Y%m%d%H%M%S"), uuid.uuid4().hex[:8])


def _tail(path: Path, limit: int = 600) -> str:
    try:
        data = Path(path).read_bytes()
    except OSError:
        return ""
    text = data.decode("utf-8", "replace").strip()
    if len(text) > limit:
        text = "..." + text[-limit:]
    return text


class Runner:
    """Single worker thread; queue order is submission order (FIFO)."""

    def __init__(
        self,
        store: JobStore,
        settings: Optional[RunnerSettings] = None,
        plans: Optional[Sequence[StagePlan]] = None,
        process_factory: Optional[Any] = None,
    ):
        self.store = store
        self.settings = settings or RunnerSettings.default()
        self.plans: Tuple[StagePlan, ...] = tuple(plans) if plans is not None else tuple(STAGE_PLANS)
        self._queue: "queue.Queue[str]" = queue.Queue()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._process_factory = process_factory or (
            lambda cancel_flag: ProcessManager(cancel_flag=cancel_flag)
        )
        self._state_lock = threading.RLock()
        self._current: Optional[Tuple[str, ProcessManager]] = None
        self._active_job_id: Optional[str] = None
        self.last_error: Optional[BaseException] = None

    # ------------------------------------------------------------- lifecycle ---

    def start(self) -> "Runner":
        with self._state_lock:
            if self._thread is not None and self._thread.is_alive():
                return self
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._loop, name="pipeline-runner", daemon=True
            )
            self._thread.start()
        return self

    def stop(self, timeout: float = 30.0) -> None:
        self._stop.set()
        self.kill_active_child()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=timeout)
        self._thread = None

    @property
    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def active_job_id(self) -> Optional[str]:
        with self._state_lock:
            return self._active_job_id

    @property
    def active_child_pid(self) -> Optional[int]:
        with self._state_lock:
            current = self._current
        return None if current is None else current[1].active_pid

    def kill_active_child(self) -> None:
        with self._state_lock:
            current = self._current
        if current is not None:
            current[1].kill_active()

    def pending(self) -> int:
        return self._queue.qsize()

    def preflight(self) -> List[str]:
        problems = list(ensure_runner_supported())
        for name, python in (
            ("asr", self.settings.asr_python),
            ("tts", self.settings.tts_python),
            ("media", self.settings.media_python),
        ):
            if not Path(python).is_file():
                problems.append("{0} venv python missing: {1}".format(name, python))
        if not Path(self.settings.base_config).is_file():
            problems.append("pipeline config missing: {0}".format(self.settings.base_config))
        return problems

    # ------------------------------------------------------------------ API ---

    def create_job(self, video_path: Path, voice_id: str) -> JobState:
        """Register an uploaded video as a queued job (storage part of T-003)."""
        video_path = Path(video_path)
        if not video_path.is_file():
            raise RunnerError("uploaded video not found: {0}".format(video_path))
        if video_path.suffix.lower() != ".mp4":
            raise RunnerError(
                "ASR batch entry only reads .mp4 inputs (got {0})".format(video_path.suffix)
            )
        job_id = new_job_id()
        paths = self.store.paths(job_id).ensure()
        stem = safe_stem(video_path.name)
        target = paths.input / "{0}.mp4".format(stem)
        tmp = paths.input / ".{0}.upload.tmp".format(stem)
        if tmp.exists():
            tmp.unlink()
        shutil.copy2(video_path, tmp)
        os.replace(tmp, target)
        state = self.store.create(job_id, voice_id=voice_id)
        self.submit(job_id)
        return state

    def submit(self, job_id: str) -> JobState:
        state = self.store.load(job_id)
        if state.is_terminal:
            raise JobConflict("job {0} is already {1}".format(job_id, state.status))
        self._enqueue(job_id)
        return state

    def status(self, job_id: str) -> JobState:
        try:
            return self.store.load(job_id)
        except KeyError as exc:
            raise JobNotFound(job_id) from exc

    def cancel(self, job_id: str) -> JobState:
        state = self.status(job_id)
        if state.is_terminal:
            raise JobConflict("job {0} already {1}".format(job_id, state.status))
        paths = self.store.paths(job_id).ensure()
        if not paths.cancel_flag.exists():
            atomic_write_bytes(paths.cancel_flag, b"cancel requested\n")
        state.status = Status.CANCELLING.value
        self.store.emit(state)
        if self.active_job_id != job_id and not self._job_has_started(job_id):
            # Nothing is running for this job: finalize immediately.
            state.status = Status.CANCELLED.value
            self.store.emit(state)
        return self.store.load(job_id)

    def retry(self, job_id: str) -> JobState:
        state = self.status(job_id)
        if state.status not in (Status.FAILED.value, Status.CANCELLED.value):
            raise JobConflict("job {0} is {1}, retry needs failed/cancelled".format(
                job_id, state.status))
        paths = self.store.paths(job_id)
        if paths.cancel_flag.exists():
            try:
                paths.cancel_flag.unlink()
            except OSError:
                pass
        state.status = Status.QUEUED.value
        state.error = None
        self.store.emit(state)
        self._enqueue(job_id)
        return state

    def delete(self, job_id: str) -> JobState:
        """DESIGN §7.7: user-initiated removal of one terminal job's directory.

        ``queued/running/cancelling`` are refused with ``JobConflict`` (T-003
        maps that to HTTP 409 ``job_not_deletable``); deleting never cascades
        into other jobs or voice assets.  Terminal jobs can never sit in the
        in-memory FIFO (``submit`` rejects them), so no queue surgery is needed.
        """
        state = self.status(job_id)
        if not state.is_terminal:
            raise JobConflict(
                "job {0} is {1}; only succeeded/failed/cancelled jobs can be deleted".format(
                    job_id, state.status
                )
            )
        self.store.discard(job_id)
        return state

    def artifacts(self, job_id: str) -> Dict[str, str]:
        state = self.status(job_id)
        return {item["kind"]: item["path"] for item in state.artifacts}

    # --------------------------------------------------------------- worker ---

    def _enqueue(self, job_id: str) -> None:
        self._queue.put(str(job_id))

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                job_id = self._queue.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                self._run_job(job_id)
            except JobNotFound:
                pass
            except Exception as exc:  # never let one job kill the worker
                self.last_error = exc
                self._fail_from_exception(job_id, exc)
            finally:
                self._queue.task_done()

    def _run_job(self, job_id: str) -> None:
        state = self.store.load(job_id)
        if state.is_terminal:
            return
        paths = self.store.paths(job_id).ensure()
        ctx = build_context(self.settings, paths, state)
        with self._state_lock:
            self._active_job_id = job_id
        try:
            if paths.cancel_flag.exists() or state.status == Status.CANCELLING.value:
                self._finish_cancelled(ctx, paths.cancel_flag.exists())
                return
            if ctx.video is None:
                self._fail(ctx, "input_missing", "job input video is missing")
                return
            state.status = Status.RUNNING.value
            self.store.emit(state)

            stage_state = self.store.load_stage_state(job_id)
            for plan in self.plans:
                if paths.cancel_flag.exists():
                    self._finish_cancelled(ctx, True)
                    return
                if self._stage_complete(plan, ctx, stage_state):
                    state.stage = plan.stage.value
                    state.advance_percent(plan.end_percent)
                    self.store.emit(state)
                    continue
                self._enter_stage(state, plan)
                if not self._run_stage(plan, ctx, stage_state):
                    return  # failure/cancel already finalized
            # ------------------------------------------------------ success ---
            self._collect_artifacts(ctx, stage_state, state)
            state.status = Status.SUCCEEDED.value
            state.error = None
            state.advance_percent(100)
            self.store.emit(state)
        finally:
            with self._state_lock:
                self._active_job_id = None

    def _enter_stage(self, state: JobState, plan: StagePlan) -> None:
        state.stage = plan.stage.value
        state.advance_percent(plan.start_percent)
        self.store.emit(state)

    def _run_stage(self, plan: StagePlan, ctx: JobContext, stage_state: Dict[str, Any]) -> bool:
        state = ctx.state
        paths = ctx.paths
        try:
            plan.prepare(ctx)
            argv = plan.command(ctx)
        except Exception as exc:
            self._fail(ctx, "{0}_prepare_failed".format(plan.stage.value), str(exc))
            return False

        requires = [Path(item) for item in plan.requires(ctx)]
        missing = [str(item) for item in requires if not item.is_file()]
        if missing:
            self._fail(
                ctx,
                "{0}_input_missing".format(plan.stage.value),
                "missing stage inputs: {0}".format(", ".join(missing)),
            )
            return False

        fingerprint = stage_fingerprint(ctx, plan.stage.value, argv, requires)
        if paths.cancel_flag.exists():
            self._finish_cancelled(ctx, True)
            return False
        manager = self._process_factory(paths.cancel_flag)
        with self._state_lock:
            self._current = (state.id, manager)
        started = time.monotonic()
        try:
            result: ProcessResult = manager.run(
                argv,
                cwd=plan.cwd(ctx),
                stdout_path=paths.log_path(plan.log_name()),
                stderr_path=paths.stage_err_log_path(plan.log_name()),
                timeout=plan.timeout,
            )
        finally:
            with self._state_lock:
                self._current = None

        if result.cancelled or paths.cancel_flag.exists():
            self._finish_cancelled(ctx, result.cancelled, note=result.kill_note)
            return False
        if result.timed_out:
            self._fail(ctx, "{0}_timeout".format(plan.stage.value), result.kill_note)
            return False
        if result.returncode != 0:
            detail = _tail(paths.stage_err_log_path(plan.log_name())) or _tail(
                paths.log_path(plan.log_name())
            )
            self._fail(
                ctx,
                "{0}_failed".format(plan.stage.value),
                "exit code {0}{1}".format(
                    result.returncode, ": " + detail if detail else ""
                ),
            )
            return False

        outputs = [Path(item) for item in plan.outputs(ctx)]
        incomplete = [
            str(item) for item in outputs if not item.is_file() or item.stat().st_size <= 0
        ]
        if incomplete:
            # Half-finished stage: never commit, never register artifacts.
            self._fail(
                ctx,
                "{0}_output_missing".format(plan.stage.value),
                "stage exited 0 but outputs are missing/empty: {0}".format(
                    ", ".join(incomplete)
                ),
            )
            return False

        self._commit_stage(plan, ctx, stage_state, fingerprint, outputs, result, started)
        published = plan.publish(ctx)
        if published:
            self._register_artifacts(state, published)
        state.advance_percent(plan.end_percent)
        self.store.emit(state)
        return True

    # ---------------------------------------------------------- stage state ---

    def _stage_complete(
        self, plan: StagePlan, ctx: JobContext, stage_state: Dict[str, Any]
    ) -> bool:
        entry = (stage_state.get("stages") or {}).get(plan.stage.value)
        if not isinstance(entry, dict):
            return False
        try:
            outputs = [Path(item) for item in plan.outputs(ctx)]
            argv = plan.command(ctx)
            requires = [Path(item) for item in plan.requires(ctx)]
        except Exception:
            return False
        for output in outputs:
            if not output.is_file() or output.stat().st_size <= 0:
                return False
        for required_file in requires:
            if not required_file.is_file():
                return False
        expected = stage_fingerprint(ctx, plan.stage.value, argv, requires)
        return str(entry.get("fingerprint", "")) == expected

    def _commit_stage(
        self,
        plan: StagePlan,
        ctx: JobContext,
        stage_state: Dict[str, Any],
        fingerprint: str,
        outputs: Iterable[Path],
        result: ProcessResult,
        started: float,
    ) -> None:
        stages = stage_state.setdefault("stages", {})
        stages[plan.stage.value] = {
            "fingerprint": fingerprint,
            "outputs": [str(item) for item in outputs],
            "completed_at": _utc_now(),
            "duration_s": round(time.monotonic() - started, 3),
            "returncode": result.returncode,
        }
        stage_state["schema_version"] = SCHEMA_VERSION
        self.store.save_stage_state(ctx.state.id, stage_state)

    # ------------------------------------------------------------ artifacts ---

    def _register_artifacts(self, state: JobState, published: Iterable[Dict[str, str]]) -> None:
        existing = {item["kind"]: item for item in state.artifacts}
        for item in published:
            kind = str(item.get("kind"))
            path = str(item.get("path"))
            if kind not in ARTIFACT_KINDS or not Path(path).is_file():
                continue
            existing[kind] = {"kind": kind, "path": path}
        state.artifacts = sorted(
            existing.values(), key=lambda entry: ARTIFACT_KINDS.index(entry["kind"])
        )

    def _collect_artifacts(
        self, ctx: JobContext, stage_state: Dict[str, Any], state: JobState
    ) -> None:
        """Register every deliverable of a completed stage (idempotent re-entry)."""
        for plan in self.plans:
            if not stage_state.get("stages", {}).get(plan.stage.value):
                continue
            published: List[Dict[str, str]] = []
            for item in plan.deliverables(ctx):
                src = Path(item["src"])
                dst = Path(item["dst"])
                target = dst if dst.is_file() else src
                if target.is_file() and target.stat().st_size > 0:
                    published.append({"kind": str(item["kind"]), "path": str(target)})
            if published:
                self._register_artifacts(state, published)

    # -------------------------------------------------------------- endings ---

    def _finish_cancelled(self, ctx: JobContext, flag_written: bool, note: str = "") -> None:
        state = ctx.state
        state.status = Status.CANCELLED.value
        state.error = None
        self.store.emit(state)

    def _fail(self, ctx: JobContext, code: str, message: str) -> None:
        state = ctx.state
        state.status = Status.FAILED.value
        state.error = make_error(code, message)
        self.store.emit(state)

    def _fail_from_exception(self, job_id: str, exc: BaseException) -> None:
        try:
            state = self.store.load(job_id)
            if state.is_terminal:
                return
            state.status = Status.FAILED.value
            state.error = make_error("runner_error", "{0}: {1}".format(type(exc).__name__, exc))
            self.store.emit(state)
        except Exception:  # pragma: no cover - last-resort guard
            pass

    def _job_has_started(self, job_id: str) -> bool:
        try:
            state = self.store.load(job_id)
        except KeyError:
            return False
        return state.stage is not None or float(state.percent) > 0


def imported_model_modules() -> List[str]:
    """Guard used by self-check/verify: the Runner process holds no models."""
    heavy = ("torch", "transformers", "cosyvoice", "silero_vad", "cv2")
    return [name for name in heavy if name in sys.modules]


__all__ = [
    "JobConflict",
    "JobNotFound",
    "Runner",
    "RunnerError",
    "STAGE_ORDER",
    "Status",
    "imported_model_modules",
    "new_job_id",
]