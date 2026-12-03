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

import json
import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .context import (
    MODELS_DIR_ENV,
    MODEL_SUBDIRS,
    RUNTIME_ROOT_ENV,
    JobContext,
    RunnerSettings,
    build_context,
    default_runtime_root,
    dev_venv_python,
    ensure_runner_supported,
    find_input_video,
    runtime_venv_python,
    stage_fingerprint,
)
from .models import (
    ARTIFACT_KINDS,
    RETRYABLE_STATUSES,
    SCHEMA_VERSION,
    TERMINAL_STATUSES,
    JobState,
    Stage,
    Status,
    coerce_failed_unit_count,
    make_error,
)
from .paths import JobPaths, safe_stem
from .process import ProcessManager, ProcessResult
from .stages import (
    ASR_MILESTONE_PERCENT,
    ASR_TRANSLATE_PERCENT,
    ASR_TRANSLATE_TAIL_RESERVE,
    STAGE_PLANS,
    StagePlan,
)
from .store import JobStore, atomic_write_bytes

STAGE_ORDER = tuple(plan.stage.value for plan in STAGE_PLANS)

# T-036 frozen contract 3: incomplete runtime/models fail the job *before* any
# child process exists.  Code and wording are asserted by verify.
ENVIRONMENT_ERROR_CODE = "environment_not_installed"
ENVIRONMENT_ERROR_HINT = "环境未安装，请运行环境自检"

LOGGER = logging.getLogger("studyhack.runner")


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


# T-032 (DESIGN §7.3/§7.7/§9): startup reconciliation of stale ``cancelling``
# jobs.  A job is only considered to have a live executor when *all three*
# facts hold -- the PID exists, its command line carries a per-job marker and
# its start time sits between the job creation and now.  A bare PID is never
# evidence (PID reuse) and a failing process query is never taken as "dead".
PROCESS_QUERY_TIMEOUT = 30.0
# Only clock granularity / same-machine jitter is forgiven; a process that
# started before the job existed is not an executor of this job.
START_TIME_SKEW_SECONDS = 2.0
# Recorded executor pid of the last run, inside the runner scratch directory.
EXECUTOR_PID_NAME = "executor.pid"
# Optional sibling marker of a recorded executor; removed together with the pid
# by the writeback path so a stale record can never look alive (T-052 A2).
EXECUTOR_MARKER_NAME = "executor.marker"

# T-052 A1 (DESIGN §7.3 增补 / §5.16): a ``running`` job whose executor vanished
# with the previous Runner process is landed ``failed`` with this frozen code.
RUNNER_LOST_CODE = "runner_lost"
RUNNER_LOST_MESSAGE = "执行器已消失（重启/崩溃），状态回写为 failed"
# T-052 A6: audit check name for "stage_state is gone, rerun honestly from ASR".
STAGE_STATE_MISSING_CHECK = "stage_state_missing"
# The ASR stage keeps its per-video intermediate tree under ``work/asr/refine``
# (``server/runner/launchers/asr_job.py`` redirects ``REFINE_DIR``), and the
# translate stage writes its failure audit into ``<refine>/<stem>/translate/``.
ASR_REFINE_DIRNAME = "refine"
TRANSLATION_FAILURE_NAME = "failure.json"
# T-059 (DESIGN §5.19) also writes ``<refine>/<stem>/translate/failures.json``
# (the unit-level failure list).  The Runner only *reads* that file for the count
# fallback below; it never writes or deletes it (T-059 owns its lifecycle).
# T-059/T-060 frozen translate markers.  ``translation_failed`` and
# ``translation_systemic`` arrive on the child's stderr with a non-zero exit
# (whole-job failure, ``stage1`` failure state); ``translation_partial`` arrives
# on stdout of a successful stage and lands the terminal ``completed_partial``
# status plus ``failed_unit_count`` (2026-12-06 ruling a).
TRANSLATION_MARKER_CODES = ("translation_failed", "translation_systemic")
TRANSLATION_PARTIAL_MARKER = "translation_partial:"
# Trailing path keys accepted per failure marker code.  T-059 writes the
# systemic marker as ``translation_systemic: <msg>; failures=<path>`` while
# DESIGN §5.19 phrases it like the existing ``audit=`` form, so both are
# accepted; ``translation_failed`` stays strict (``audit=`` only) so no
# unrelated log line can be misclassified.
TRANSLATION_MARKER_PATH_KEYS = {
    "translation_failed": ("audit=",),
    "translation_systemic": ("audit=", "failures="),
}
# ``failures.json`` field carrying the failed unit count (DESIGN §5.19).
TRANSLATION_FAILED_UNIT_COUNT_KEY = "failed_unit_count"
_PARTIAL_FAILED_PATTERN = re.compile(r"failed\s*=\s*(\d+)")
# T-067: translate prints ``[translate] <video>: <cues> cue / <units> 完整单元``
# once before the unit loop; that line is the cheap "total units" source for the
# sub-stage percent (``translate/units.json`` is the exact fallback).
_TRANSLATE_TOTAL_PATTERN = re.compile(r"(\d+)\s*完整单元")
# T-067: sampling cadence of the ASR sub-stage percent watcher.
PROGRESS_POLL_SECONDS = 2.0
# Joining the watcher must never delay the stage outcome.
PROGRESS_JOIN_SECONDS = 10.0
# T-067: only file-system/clock granularity is forgiven when the percent sampler
# decides whether a ``translate/`` artifact belongs to the current run.
PROGRESS_CLOCK_SLACK_SECONDS = 1.0


@dataclass(frozen=True)
class ProcessInfo:
    """One process fact sampled for the liveness judgement (read-only)."""

    pid: int
    command_line: str
    started_at: Optional[float] = None  # UTC epoch seconds, None when unknown


def _normalise_command_line(text: Any) -> str:
    return str(text or "").lower().replace("\\", "/")


def _powershell_path() -> str:
    return shutil.which("powershell") or os.path.join(
        os.environ.get("SystemRoot", r"C:\Windows"),
        "System32",
        "WindowsPowerShell",
        "v1.0",
        "powershell.exe",
    )


# Command line + creation time of every process, as compact JSON.  Asked of CIM
# because ``tasklist`` cannot report command lines and a command line is the
# only safe identity check (DESIGN §9: never trust a bare PID).
_WINDOWS_SNAPSHOT_SCRIPT = (
    "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
    "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine } | "
    "ForEach-Object { "
    "try { $t = [int64]([datetimeoffset]$_.CreationDate).ToUnixTimeSeconds() } "
    "catch { $t = 0 }; "
    "[pscustomobject]@{ p=[int]$_.ProcessId; c=[string]$_.CommandLine; t=$t } } | "
    "ConvertTo-Json -Compress"
)


def _windows_snapshot() -> Optional[List[ProcessInfo]]:
    try:
        completed = subprocess.run(
            [
                _powershell_path(),
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                _WINDOWS_SNAPSHOT_SCRIPT,
            ],
            capture_output=True,
            timeout=PROCESS_QUERY_TIMEOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    text = (completed.stdout or b"").decode("utf-8", "replace").strip()
    if not text:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return None
    processes: List[ProcessInfo] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        try:
            pid = int(item.get("p"))
        except (TypeError, ValueError):
            continue
        started: Optional[float]
        try:
            started = float(item.get("t")) or None
        except (TypeError, ValueError):
            started = None
        processes.append(
            ProcessInfo(
                pid=pid,
                command_line=str(item.get("c") or ""),
                started_at=started,
            )
        )
    return processes


def _posix_snapshot() -> Optional[List[ProcessInfo]]:
    """/proc fallback so the judgement is testable off Windows as well."""
    try:
        boot_time = None
        for line in Path("/proc/stat").read_text(encoding="utf-8").splitlines():
            if line.startswith("btime "):
                boot_time = float(line.split()[1])
                break
        ticks = float(os.sysconf("SC_CLK_TCK")) if hasattr(os, "sysconf") else 100.0
        processes: List[ProcessInfo] = []
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                raw = (entry / "cmdline").read_bytes()
            except OSError:
                continue
            command_line = raw.replace(b"\x00", b" ").decode("utf-8", "replace").strip()
            if not command_line:
                continue
            started_at: Optional[float] = None
            if boot_time is not None:
                try:
                    fields = (entry / "stat").read_text(
                        encoding="utf-8", errors="replace"
                    ).rsplit(")", 1)[1].split()
                    started_at = boot_time + int(fields[19]) / ticks
                except (OSError, IndexError, ValueError):
                    started_at = None
            processes.append(
                ProcessInfo(
                    pid=int(entry.name),
                    command_line=command_line,
                    started_at=started_at,
                )
            )
        return processes
    except (OSError, AttributeError, ValueError):
        return None


def process_snapshot() -> Optional[List[ProcessInfo]]:
    """Sample every process, or ``None`` when the query itself failed.

    ``None`` is the caller's signal to stay conservative (DESIGN §9): an
    unanswerable process query must never be read as "no executor".
    """
    if sys.platform == "win32":
        return _windows_snapshot()
    return _posix_snapshot()


class ProcessInspector:
    """Indirection seam so tests can inject a deterministic process table."""

    def snapshot(self) -> Optional[List[ProcessInfo]]:
        return process_snapshot()


@dataclass(frozen=True)
class ExecutorVerdict:
    """Outcome of the T-032 "is anything still running this job?" question."""

    active: bool
    reason: str
    uncertain: bool = False  # evidence was unanswerable -> keep the job as is

    @property
    def deletable(self) -> bool:
        return not self.active


def _parse_utc_timestamp(text: Any) -> Optional[float]:
    raw = str(text or "").strip()
    if not raw:
        return None
    for parser in (
        lambda value: datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ"),
        lambda value: datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ"),
        lambda value: datetime.fromisoformat(value.replace("Z", "+00:00")),
    ):
        try:
            moment = parser(raw)
        except ValueError:
            continue
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.timestamp()
    return None


def _job_markers(job_id: str, root: Path) -> Tuple[str, ...]:
    """Command-line markers that identify work done for exactly this job."""
    markers = {str(job_id).strip().lower(), _normalise_command_line(root)}
    markers.discard("")
    return tuple(sorted(markers, key=len, reverse=True))


def _command_line_mentions(command_line: str, markers: Sequence[str]) -> bool:
    haystack = _normalise_command_line(command_line)
    if not haystack:
        return False
    return any(marker in haystack for marker in markers)


def _start_time_matches(process: ProcessInfo, created_at: Optional[float]) -> bool:
    """Late enough for the job, not in the future -- else it is not our process."""
    if process.started_at is None or created_at is None:
        # Unanswerable on this platform: the marker already matched, so keep the
        # conservative "possibly active" reading instead of declaring it dead.
        return True
    now = time.time()
    if process.started_at > now + START_TIME_SKEW_SECONDS:
        return False
    return created_at - START_TIME_SKEW_SECONDS <= process.started_at <= now + START_TIME_SKEW_SECONDS


def _first_event_timestamp(path: Path) -> Optional[float]:
    try:
        with open(path, "rb") as handle:
            line = handle.readline()
    except OSError:
        return None
    text = line.strip()
    if not text:
        return None
    try:
        event = json.loads(text.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return _parse_utc_timestamp(event.get("ts")) if isinstance(event, dict) else None


def _job_created_at(job_id: str, paths: JobPaths) -> Optional[float]:
    """Creation time of a job: first event, then id stamp, then job.json mtime.

    The first ``events.jsonl`` line is written by ``JobStore.create`` in UTC, so
    it is the most reliable "the job exists since" record; the job id carries the
    same instant in local time (second precision) and is only a fallback.
    """
    first_event = _first_event_timestamp(paths.events_jsonl)
    if first_event is not None:
        return first_event
    stamp = str(job_id).split("-", 1)[0]
    if len(stamp) == 14 and stamp.isdigit():
        try:
            return datetime.strptime(stamp, "%Y%m%d%H%M%S").timestamp()
        except (OSError, ValueError):
            pass
    try:
        return paths.job_json.stat().st_mtime
    except OSError:
        return None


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


def _marker_exception_line(line: str, marker: str) -> Optional[str]:
    """Return ``line`` when it carries ``marker`` at a legitimate position.

    The marker is either bare (``translation_failed: ...``) or the message of a
    traceback line (``pipeline.semantic_units.TranslationError:
    translation_failed: ...``); log lines that merely mention the marker inside
    other text (``INFO ...: ...``, ``worker output: ...``) are rejected, exactly
    like the pre-T-060 code did.
    """
    if line.startswith(marker):
        return line
    exception_prefix, separator, tail = line.partition("TranslationError: ")
    if not separator or not tail.startswith(marker):
        return None
    if exception_prefix:
        if not exception_prefix.endswith("."):
            return None
        if not all(part.isidentifier() for part in exception_prefix[:-1].split(".")):
            return None
    return line


def _marker_path_value(marker_line: str, keys: Sequence[str]) -> Optional[str]:
    """Return the trailing ``<key><path>`` value of a marker line (word-boundary)."""
    for key in keys:
        prefix, separator, value = marker_line.rpartition(key)
        if separator and prefix[-1:].isspace() and value.strip():
            return value.strip()
    return None


def _translation_failure_marker(path: Path) -> Optional[str]:
    """Return the complete translate stderr marker line, including its path.

    Recognises the frozen T-027 ``translation_failed:`` marker and the T-059
    ``translation_systemic:`` marker (design §5.19); the caller maps the line to
    ``error.code`` through :func:`_translation_failure_code`.
    """
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in reversed(text.splitlines()):
        for code in TRANSLATION_MARKER_CODES:
            if _marker_exception_line(line, code + ":") is None:
                continue
            if _marker_path_value(line, TRANSLATION_MARKER_PATH_KEYS[code]) is None:
                continue
            return line
    return None


def _translation_failure_code(marker_line: str) -> str:
    """Map a matched failure marker line to its frozen ``error.code``."""
    for code in TRANSLATION_MARKER_CODES:
        if _marker_exception_line(marker_line, code + ":") is not None:
            return code
    return "translation_failed"


def _read_tail_text(path: Path, limit: int = 65536) -> str:
    """Read at most the last ``limit`` bytes of a stage log (UTF-8 replaced)."""
    try:
        with open(Path(path), "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - int(limit)))
            data = handle.read()
    except OSError:
        return ""
    return data.decode("utf-8", "replace")


def _failures_unit_count(path: Path) -> int:
    """``failed_unit_count`` of a T-059 ``failures.json`` (0 when unusable)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    if not isinstance(data, dict):
        return 0
    return coerce_failed_unit_count(data.get(TRANSLATION_FAILED_UNIT_COUNT_KEY, 0))


def _translation_partial_failed_count(path: Path) -> Optional[int]:
    """Return ``N`` of the successful stage's stdout ``translation_partial:`` line.

    T-059 writes ``translation_partial: failed=<N>; failures=<abs path>`` as the
    last stdout line and exits 0.  ``<N>`` is authoritative; ``failures.json`` is
    only a fallback, and an unreadable/missing file must never fail the stage.
    ``None`` means "no such line" -- a stage must then leave the counter alone
    (the translate step runs inside ASR and is not repeated by stage1, so a
    later stage must never zero a count an earlier one reported).
    """
    line = None
    for candidate in reversed(_read_tail_text(path).splitlines()):
        if candidate.startswith(TRANSLATION_PARTIAL_MARKER):
            line = candidate
            break
    if line is None:
        return None
    match = _PARTIAL_FAILED_PATTERN.search(line)
    if match is not None:
        try:
            return max(0, int(match.group(1)))
        except ValueError:  # pragma: no cover - regex guarantees digits
            return 0
    failures = _marker_path_value(line, ("failures=",))
    return 0 if failures is None else _failures_unit_count(Path(failures))


def _written_this_run(path: Path, not_before: Optional[float]) -> bool:
    """``path`` was written by the current run (mtime not older than its start).

    ``not_before=None`` means "no run context" (direct helper use): every file
    counts.  A vanished file is never evidence, so it is not counted.
    """
    if not_before is None:
        return True
    try:
        written = float(Path(path).stat().st_mtime)
    except OSError:  # pragma: no cover - vanished between glob and stat
        return False
    return written >= float(not_before) - PROGRESS_CLOCK_SLACK_SECONDS


def _translate_units_done(translate_dir: Path, not_before: Optional[float] = None) -> int:
    """Number of ``translate/units/*.json`` audits of the *current* run (T-067).

    ``pipeline/asr/pipeline/translate.py`` (T-059) writes one audit per unit as
    soon as the unit is finalised, so the file count is the only incremental
    progress signal of the translate step.  ``not_before`` drops the audits a
    previous run left on disk (a retry keeps ``units/``): they describe units
    that are already translated, so counting them would jump the bar to the top
    of its band before the loop produced anything.  Enumeration errors mean "no
    evidence", never a failed stage.
    """
    done = 0
    try:
        for item in Path(translate_dir).joinpath("units").glob("*.json"):
            if item.is_file() and _written_this_run(item, not_before):
                done += 1
    except OSError:  # pragma: no cover - unreadable work tree
        return 0
    return done


def _translate_total_units(translate_dir: Path, log_path: Optional[Path]) -> Optional[int]:
    """Total units of the current translate run (stdout line first, then JSON)."""
    if log_path is not None:
        for candidate in reversed(_read_tail_text(log_path).splitlines()):
            match = _TRANSLATE_TOTAL_PATTERN.search(candidate)
            if match is not None:
                try:
                    total = int(match.group(1))
                except ValueError:  # pragma: no cover - regex guarantees digits
                    total = 0
                if total > 0:
                    return total
    try:
        data = json.loads(Path(translate_dir, "units.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    units = data.get("units") if isinstance(data, dict) else None
    if not isinstance(units, list) or not units:
        return None
    return len(units)


def _round_percent(value: float) -> float:
    return round(float(value), 1)


def _translate_loop_finished(translate_dir: Path, not_before: Optional[float]) -> bool:
    """``metrics.json`` of the *current* run exists: the unit loop is over.

    Only ``metrics.json`` is a completion signal: ``translate.py`` writes it once,
    after the loop (T-059).  ``failures.json`` must **not** be used as one -- the
    pipeline rewrites it after *every* failed unit, so "file exists therefore the
    loop is done" pinned the bar at the top of the band from the first failure on
    and never moved again (the 39.5 stall).  ``not_before`` rejects the previous
    run's metrics, which a retry leaves on disk.
    """
    metrics = Path(translate_dir) / "metrics.json"
    if not metrics.is_file():
        return False
    return _written_this_run(metrics, not_before)


def _translate_percent(
    translate_dir: Path,
    log_path: Optional[Path],
    total: Optional[int] = None,
    not_before: Optional[float] = None,
) -> Optional[float]:
    """Sub-stage percent of the translate step inside ``ASR_TRANSLATE_PERCENT``.

    Monotonic by construction: only the unit count feeds the interpolation, and
    the last fraction is reserved for the stage's own ``end_percent`` commit.
    ``not_before`` is the wall clock of the current ASR launch; it keeps the
    artifacts of a previous run (retry) out of the interpolation.
    """
    low, high = ASR_TRANSLATE_PERCENT
    base = Path(translate_dir)
    if not base.is_dir():
        return None
    if _translate_loop_finished(base, not_before):
        # Loop finished: the stage is about to commit its end percent.
        return _round_percent(high - ASR_TRANSLATE_TAIL_RESERVE)
    if total is None:
        total = _translate_total_units(base, log_path)
    done = _translate_units_done(base, not_before)
    if not total or total <= 0:
        return low if done <= 0 else None
    span = max(0.0, (high - ASR_TRANSLATE_TAIL_RESERVE) - low)
    ratio = min(1.0, max(0.0, float(done) / float(total)))
    return _round_percent(low + span * ratio)


class Runner:
    """Single worker thread; queue order is submission order (FIFO)."""

    def __init__(
        self,
        store: JobStore,
        settings: Optional[RunnerSettings] = None,
        plans: Optional[Sequence[StagePlan]] = None,
        process_factory: Optional[Any] = None,
        process_inspector: Optional[Any] = None,
        reconcile_on_start: bool = True,
    ):
        self.store = store
        self.settings = settings or RunnerSettings.default()
        self.plans: Tuple[StagePlan, ...] = tuple(plans) if plans is not None else tuple(STAGE_PLANS)
        self._queue: "queue.Queue[str]" = queue.Queue()
        # In-memory queue membership: the FIFO is the only place a ``queued`` job
        # is remembered between restarts, so reconcile uses this set both to
        # detect "already enqueued" and to avoid double-queueing one job.
        self._queued_ids: set = set()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._process_factory = process_factory or (
            lambda cancel_flag: ProcessManager(cancel_flag=cancel_flag)
        )
        self._state_lock = threading.RLock()
        self._current: Optional[Tuple[str, ProcessManager]] = None
        self._active_job_id: Optional[str] = None
        self._inspector = process_inspector or ProcessInspector()
        self._reconcile_on_start = bool(reconcile_on_start)
        self.last_error: Optional[BaseException] = None
        self.last_reconcile: List[str] = []
        # ``queued`` jobs put back on the FIFO by the last reconcile (never a
        # state rewrite, so they are reported separately from ``last_reconcile``).
        self.last_requeued: List[str] = []
        self._models_dir_logged = False

    # ------------------------------------------------------------- lifecycle ---

    def start(self) -> "Runner":
        with self._state_lock:
            if self._thread is not None and self._thread.is_alive():
                return self
            self._stop.clear()
            if self._reconcile_on_start:
                # T-032/DESIGN §7.3: converge stale ``cancelling`` jobs *before*
                # this thread can accept work, so the worker never picks up a job
                # whose executor vanished with the previous process.
                try:
                    self.reconcile()
                except Exception:  # never let reconciliation block the app
                    LOGGER.exception("startup reconcile failed; job states are unchanged")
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
        """Pure path checks for the frozen T-036 environment contracts.

        No child process, no model load, no network: every problem is a path
        that preflight can name.  An empty list means the job may start.
        """
        problems = list(ensure_runner_supported())
        self._log_models_dir_once()

        settings = self.settings
        sources = settings.interpreter_sources()
        runtime_root = settings.runtime_root or default_runtime_root()
        details: List[str] = []
        for name in ("asr", "tts"):
            python = Path(getattr(settings, "{0}_python".format(name)))
            source = sources.get(name, "missing")
            if source == "missing" or not python.is_file():
                details.append(
                    "{0} 解释器缺失（source={1}；runtime: {2}；dev: {3}）".format(
                        name,
                        source,
                        runtime_venv_python(runtime_root, name),
                        dev_venv_python(settings.repo_root, name),
                    )
                )
        models_dir = settings.effective_models_dir()
        missing_models = [
            subdir
            for _key, subdir in MODEL_SUBDIRS
            if not (models_dir / subdir).is_dir()
        ]
        if missing_models:
            details.append(
                "模型目录 {0} 缺少 {1}".format(models_dir, "、".join(missing_models))
            )
        if details:
            problems.append(
                "{0}：{1}".format(ENVIRONMENT_ERROR_HINT, "；".join(details))
            )
        if not Path(settings.base_config).is_file():
            problems.append("pipeline config missing: {0}".format(settings.base_config))
        return problems

    def environment_report(self) -> str:
        """One Chinese line naming every resolved interpreter and model root."""
        settings = self.settings
        sources = settings.interpreter_sources()
        return (
            "asr 解释器={0}（来源 {1}）；tts 解释器={2}（来源 {3}）；"
            "media 解释器={4}（来源 {5}）；models_dir={6}（来源 {7}）".format(
                settings.asr_python,
                sources.get("asr", "missing"),
                settings.tts_python,
                sources.get("tts", "missing"),
                settings.media_python,
                sources.get("media", "missing"),
                settings.effective_models_dir(),
                settings.models_dir_source,
            )
        )

    def _log_models_dir_once(self) -> None:
        """One INFO line per Runner explaining which model root wins (T-036)."""
        if self._models_dir_logged:
            return
        self._models_dir_logged = True
        settings = self.settings
        effective = settings.effective_models_dir()
        repo_default = Path(settings.repo_root) / "models"
        if settings.models_dir_source == "env":
            if repo_default != effective and repo_default.is_dir():
                LOGGER.info(
                    "models dir=%s (%s 覆盖 repo 默认 %s)",
                    effective,
                    MODELS_DIR_ENV,
                    repo_default,
                )
            else:
                LOGGER.info("models dir=%s (%s)", effective, MODELS_DIR_ENV)
        else:
            LOGGER.debug("models dir=%s (repo default)", effective)

    def stage_env(self) -> Dict[str, str]:
        """Env injected into every stage child (T-036 contract 2)."""
        return {MODELS_DIR_ENV: str(self.settings.effective_models_dir())}

    # ------------------------------------------------------ T-032 reconcile ---

    def reconcile(self, snapshot: Optional[Sequence[ProcessInfo]] = None) -> List[str]:
        """Converge stale ``cancelling``/``running`` jobs whose executor is gone.

        Design: §7.3 (+ T-052 A1 / §5.16).  ``cancelling`` -> ``cancelled`` is the
        original T-032 behaviour; a ``running`` job with no live executor is landed
        ``failed``/``runner_lost`` so DELETE/retry stop returning a permanent 409.
        Both branches reuse the same three-evidence verdict (PID + job marker on
        the command line + plausible start time).  One is kept unchanged when its
        executor is live or unverifiable, ``queued`` is never rewritten and
        terminal states are never touched.  Only ``job.json`` and
        ``events.jsonl`` are written: no directory is removed/moved, no artifact
        or ``work/`` product is touched and nothing is restarted.

        ``queued`` additionally gets its FIFO slot back (see ``_requeue_queued``):
        the queue lives in memory only, so after a restart a ``queued`` job would
        otherwise stay ``queued`` forever.  Its ``job.json``/``events.jsonl`` are
        still never touched, so ``last_requeued`` (not the return value, which
        keeps meaning "state converged"; reset to ``[]`` on a pass with no
        ``queued`` job) reports them.
        """
        converged: List[str] = []
        try:
            job_ids = self.store.list_job_ids()
        except OSError as exc:
            LOGGER.warning("reconcile cannot scan jobs_root %s: %s", self.store.jobs_root, exc)
            return converged

        pending: List[Tuple[str, JobState]] = []
        queued: List[str] = []
        for job_id in job_ids:
            try:
                state = self.store.load(job_id)
            except (KeyError, ValueError, OSError) as exc:
                # §9: unreadable job.json is skipped and reported, never rewritten.
                LOGGER.warning("reconcile skips unreadable job %s: %s", job_id, exc)
                continue
            if state.status == Status.QUEUED.value:
                queued.append(job_id)
                continue
            if state.status not in (
                Status.CANCELLING.value,
                Status.RUNNING.value,
            ):
                continue
            pending.append((job_id, state))
        if not pending and not queued:
            return converged

        if snapshot is None:
            snapshot = self._sample_processes()
        for job_id, state in pending:
            verdict = self._executor_verdict(job_id, snapshot)
            if verdict.active:
                LOGGER.warning(
                    "reconcile keeps job %s in %s: %s",
                    job_id,
                    state.status,
                    verdict.reason,
                )
                continue
            try:
                if state.status == Status.RUNNING.value:
                    self._converge_runner_lost(job_id, state, verdict.reason)
                else:
                    self._converge_cancelled(job_id, state, verdict.reason)
            except (KeyError, ValueError, OSError) as exc:
                LOGGER.error("reconcile could not finalise job %s: %s", job_id, exc)
                continue
            converged.append(job_id)
        if queued:
            self.last_requeued = self._requeue_queued(queued, snapshot)
        else:
            # No queued job this pass: never leave the previous reconcile's
            # requeue list behind as if it were current.
            self.last_requeued = []
        self.last_reconcile = list(converged)
        return converged

    def _requeue_queued(
        self, job_ids: Sequence[str], snapshot: Optional[Sequence[ProcessInfo]]
    ) -> List[str]:
        """Give still-``queued`` jobs their FIFO slot back after a restart.

        The FIFO is in memory only (DESIGN §3), so a restart leaves ``job.json``
        at ``queued`` with nothing that will ever pick it up.  Safety comes from
        the same evidence as every other branch: a single worker plus "no live
        executor for this job" (the verdict is conservative, so an unanswerable
        process query keeps the job out of the queue instead of double-running
        it).  The job state is never rewritten and the enqueue goes through
        ``_try_enqueue`` -- the same single-lock entry ``submit``/``retry`` use
        -- so a job already sitting in the FIFO is skipped and a reconcile/retry
        interleave between the cheap pre-check below and the enqueue can never
        double-queue it.
        """
        requeued: List[str] = []
        for job_id in job_ids:
            with self._state_lock:
                in_flight = job_id in self._queued_ids or self._active_job_id == job_id
            if in_flight:
                LOGGER.info("reconcile: queued job %s is already enqueued", job_id)
                continue
            verdict = self._executor_verdict(job_id, snapshot)
            if verdict.active:
                LOGGER.warning(
                    "reconcile does not requeue job %s: %s", job_id, verdict.reason
                )
                continue
            if not self._try_enqueue(job_id):
                # A submit/retry/reconcile won the race between the cheap
                # pre-check above and this enqueue: the FIFO slot is taken,
                # never duplicated.
                LOGGER.info("reconcile: queued job %s is already enqueued", job_id)
                continue
            LOGGER.warning("reconcile requeued stale queued job %s", job_id)
            requeued.append(job_id)
        return requeued

    def executor_verdict(self, job_id: str) -> ExecutorVerdict:
        """Live-executor judgement used by startup reconcile and DELETE (§7.7)."""
        return self._executor_verdict(job_id, self._sample_processes())

    def _sample_processes(self) -> Optional[List[ProcessInfo]]:
        try:
            snapshot = self._inspector.snapshot()
        except Exception as exc:  # a broken probe is "unknown", never "dead"
            LOGGER.warning("process query raised, treating runtimes as unknown: %s", exc)
            return None
        if snapshot is None:
            LOGGER.warning("process query unavailable; treating jobs as possibly active")
            return None
        return list(snapshot)

    def _executor_verdict(
        self, job_id: str, snapshot: Optional[Sequence[ProcessInfo]]
    ) -> ExecutorVerdict:
        """DESIGN §7.3 item 3: PID + command-line marker + plausible start time.

        Never a PID alone, and never "PID absent" as a skip of the other checks.
        """
        with self._state_lock:
            owned = self._active_job_id == job_id
            current = self._current
        if owned or (current is not None and current[0] == job_id):
            return ExecutorVerdict(True, "this runner is executing the job now")

        paths = self.store.paths(job_id)
        markers = _job_markers(job_id, paths.root)
        created_at = _job_created_at(job_id, paths)
        if snapshot is None:
            # §9: an unanswerable query is conservatively "possibly active".
            return ExecutorVerdict(True, "process query failed; state kept", uncertain=True)

        own_pid = os.getpid()
        for process in snapshot:
            if process.pid == own_pid:
                continue  # this process is covered by the in-process check above
            if not _command_line_mentions(process.command_line, markers):
                continue
            if not _start_time_matches(process, created_at):
                LOGGER.warning(
                    "reconcile: pid %s mentions job %s but its start time is outside [%s, now]",
                    process.pid,
                    job_id,
                    created_at,
                )
                continue
            return ExecutorVerdict(
                True,
                "pid {0} runs with the job marker on its command line".format(process.pid),
            )

        # A recorded executor pid that now belongs to another command line is the
        # textbook PID-reuse case: it is *not* an executor of this job any more.
        for pid, recorded_job in self._recorded_executors(paths):
            if recorded_job is not None and recorded_job != job_id:
                continue
            process = next((item for item in snapshot if item.pid == pid), None)
            if process is None:
                LOGGER.info(
                    "reconcile: recorded executor pid %s for job %s no longer exists",
                    pid,
                    job_id,
                )
                continue
            if not _command_line_mentions(process.command_line, markers):
                LOGGER.warning(
                    "reconcile: recorded pid %s for job %s was reused by an unrelated "
                    "process (command line has no job marker)",
                    pid,
                    job_id,
                )
                continue
            if not _start_time_matches(process, created_at):
                LOGGER.warning(
                    "reconcile: recorded pid %s for job %s has an implausible start time",
                    pid,
                    job_id,
                )
                continue
            return ExecutorVerdict(
                True, "recorded pid {0} still carries the job marker".format(pid)
            )

        return ExecutorVerdict(False, "no process carries this job's marker any more")

    def _converge_cancelled(
        self, job_id: str, state: Optional[JobState], reason: str
    ) -> JobState:
        """Land ``cancelled`` + one terminal event; nothing else is written."""
        if state is None:
            state = self.store.load(job_id)
        if state.status != Status.CANCELLING.value:
            return state
        state.status = Status.CANCELLED.value
        # ``error`` is kept as-is (cancel never sets one) and ``percent`` keeps
        # its last value, so progress can never move backwards.
        self.store.emit(state)
        LOGGER.warning("job %s moved from cancelling to cancelled: %s", job_id, reason)
        return state

    def _converge_runner_lost(
        self, job_id: str, state: Optional[JobState], reason: str
    ) -> JobState:
        """Land ``failed``/``runner_lost`` for a ``running`` job (T-052 A1).

        ``stage``/``percent`` keep the last committed value (the UI must not jump
        back), nothing is deleted and no process is killed; the job simply becomes
        a normal retryable failure.  Terminal states are never rewritten.
        """
        if state is None:
            state = self.store.load(job_id)
        if state.status != Status.RUNNING.value:
            return state
        state.status = Status.FAILED.value
        state.error = make_error(RUNNER_LOST_CODE, RUNNER_LOST_MESSAGE)
        self.store.emit(state)
        LOGGER.warning(
            "job %s moved from running to failed (%s): %s",
            job_id,
            RUNNER_LOST_CODE,
            reason,
        )
        return state

    # ------------------------------------------------ recorded executor pid ---

    def _executor_pid_path(self, paths: JobPaths) -> Path:
        return paths.runner_state_dir / EXECUTOR_PID_NAME

    def _record_executor(self, job_id: str, paths: JobPaths) -> None:
        """Remember which process owns this run (audit only; never blocks a job)."""
        payload = {
            "job_id": str(job_id),
            "pid": int(os.getpid()),
            "written_at": _utc_now(),
        }
        try:
            atomic_write_bytes(
                self._executor_pid_path(paths),
                (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"),
            )
        except OSError as exc:  # pragma: no cover - scratch dir problems
            LOGGER.warning("cannot record executor pid for job %s: %s", job_id, exc)

    def _recorded_executors(
        self, paths: JobPaths
    ) -> List[Tuple[int, Optional[str]]]:
        try:
            data = json.loads(
                self._executor_pid_path(paths).read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            return []
        if not isinstance(data, dict):
            return []
        try:
            pid = int(data.get("pid"))
        except (TypeError, ValueError):
            return []
        recorded_job = data.get("job_id")
        return [(pid, None if recorded_job is None else str(recorded_job))]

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
        self._try_enqueue(job_id)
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
        """DESIGN §7.8: queue a failed/cancelled/completed_partial job afresh.

        ``stage``/``percent``/``error``/``failed_unit_count`` are reset (the old
        code only cleared ``status``/``error``, so the progress bar started
        mid-way and the failed stage kept being reported); ``artifacts``/
        ``stage_state``/``work/`` are kept so completed stages are still skipped,
        and ``cancel.flag`` is cleared so the retried run is not cancelled on
        entry.  The state check and the enqueue run under the runner state lock
        so a double click can never double-queue.

        ``completed_partial`` is retryable (SPEC §5, 2026-12-06 ruling a): the
        translation cache makes the rerun translate only the failed units while
        every other unit keeps hitting ``translation.json``.  For that to happen
        the rerun must actually reach the translate step, so the ``asr``/
        ``stage1`` entries of ``stage_state`` are dropped when the replaced run
        left failed units (see :meth:`_reset_translation_stage_state`).
        """
        with self._state_lock:
            state = self.status(job_id)
            if state.status not in RETRYABLE_STATUSES:
                raise JobConflict(
                    "job {0} is {1}, retry needs failed/cancelled/completed_partial".format(
                        job_id, state.status
                    )
                )
            paths = self.store.paths(job_id)
            if paths.cancel_flag.exists():
                try:
                    paths.cancel_flag.unlink()
                except OSError:
                    pass
            # The previous attempt's translate audit describes the failure this
            # rerun replaces; left on disk it keeps feeding the UI stale details.
            self._clear_translation_failure(paths)
            # T-060/T-067: ``translate`` lives inside the asr/stage1 stages, so a
            # kept fingerprint makes ``_stage_complete`` skip them -- the rerun
            # then re-reads the previous run's ``translation_partial:`` line and
            # lands ``completed_partial`` again without translating anything
            # (no-op retry).  Dropping only those two entries keeps every other
            # finished stage skipped.
            if self._replaces_failed_units(state):
                self._reset_translation_stage_state(job_id)
            state.status = Status.QUEUED.value
            state.stage = None
            state.percent = 0
            # T-060 / DESIGN §7.2: the partial-completion counter describes the
            # run being replaced, so it starts from 0 like stage/percent/error.
            state.failed_unit_count = 0
            state.error = None
            self.store.emit(state)
            self._try_enqueue(job_id)
        return state

    @staticmethod
    def _replaces_failed_units(state: JobState) -> bool:
        """The replaced run ended with failed translate units (T-060)."""
        return (
            state.status == Status.COMPLETED_PARTIAL.value
            or coerce_failed_unit_count(state.failed_unit_count) > 0
        )

    def _reset_translation_stage_state(self, job_id: str) -> None:
        """Drop the ``asr``/``stage1`` fingerprints so translate runs again.

        Both stages host the translate step (T-059), i.e. their completed entry
        is the only reason a rerun would skip it.  A missing/unreadable
        ``stage_state`` is not an error: the run then honestly starts at ASR
        anyway (T-052 A6), and the unit cache still keeps every finished unit.
        """
        try:
            stage_state = self.store.load_stage_state(job_id)
        except (OSError, ValueError) as exc:  # pragma: no cover - defensive
            LOGGER.warning("cannot read stage_state of %s: %s", job_id, exc)
            return
        stages = stage_state.get("stages")
        if not isinstance(stages, dict):
            return
        dropped = [
            name
            for name in (Stage.ASR.value, Stage.STAGE1.value)
            if stages.pop(name, None) is not None
        ]
        if not dropped:
            return
        try:
            self.store.save_stage_state(job_id, stage_state)
        except OSError as exc:  # pragma: no cover - locked/unwritable job dir
            LOGGER.warning("cannot reset stage_state of %s: %s", job_id, exc)
            return
        LOGGER.info(
            "retry of %s re-enters translate: reset stage_state entries %s",
            job_id,
            ", ".join(dropped),
        )

    def delete(self, job_id: str) -> JobState:
        """DESIGN §7.7: user-initiated removal of one terminal job's directory.

        ``queued/running`` are always refused with ``JobConflict`` (T-003 maps
        that to HTTP 409 ``job_not_deletable``).  ``cancelling`` has exactly one
        exception (T-032): when the §7.3 liveness judgement proves that no
        runner/child process executes the job any more, the job is first landed
        ``cancelled`` and then removed like any other terminal job.  A live or
        unverifiable executor still yields 409, and no process is ever killed
        here.  Deleting never cascades into other jobs or voice assets.
        """
        state = self.status(job_id)
        if not state.is_terminal:
            if state.status != Status.CANCELLING.value:
                raise JobConflict(
                    "job {0} is {1}; only succeeded/failed/cancelled jobs can be "
                    "deleted".format(job_id, state.status)
                )
            verdict = self.executor_verdict(job_id)
            if verdict.active:
                raise JobConflict(
                    "job {0} is cancelling and still has a live executor ({1}); "
                    "wait for the cancel to finish".format(job_id, verdict.reason)
                )
            # Land the terminal state first, then reuse the terminal delete path.
            state = self._converge_cancelled(job_id, state, verdict.reason)
        self.store.discard(job_id)
        return state

    def artifacts(self, job_id: str) -> Dict[str, str]:
        state = self.status(job_id)
        return {item["kind"]: item["path"] for item in state.artifacts}

    # --------------------------------------------------------------- worker ---

    def _try_enqueue(self, job_id: str) -> bool:
        """Single enqueue entry: dedup + add + put in one ``_state_lock`` hold.

        submit / retry / reconcile-requeue all come here, so two of them
        interleaving can never put one job on the FIFO twice (the membership
        check and the put used to be two separate critical sections, which let
        a double reconcile/retry race double-queue one job).  Returns ``False``
        when the job already holds a FIFO slot.
        """
        with self._state_lock:
            job_id = str(job_id)
            if job_id in self._queued_ids:
                return False
            self._queued_ids.add(job_id)
            self._queue.put(job_id)
            return True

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
                with self._state_lock:
                    self._queued_ids.discard(str(job_id))
                self._queue.task_done()

    def _run_job(self, job_id: str) -> None:
        state = self.store.load(job_id)
        if state.is_terminal:
            return
        paths = self.store.paths(job_id).ensure()
        # T-032 audit trail: which process owned this run (used to recognise a
        # reused PID after a crash; never used as the sole liveness evidence).
        self._record_executor(job_id, paths)
        with self._state_lock:
            self._active_job_id = job_id
        try:
            ctx = build_context(self.settings, paths, state)
            if paths.cancel_flag.exists() or state.status == Status.CANCELLING.value:
                self._finish_cancelled(ctx, paths.cancel_flag.exists())
                return
            # T-036 contract 3: an incomplete runtime/models fails the job here,
            # before argv construction / ProcessManager.run, so no child is ever
            # spawned and percent never enters RUNNING.
            problems = self.preflight()
            if problems:
                self._fail(ctx, ENVIRONMENT_ERROR_CODE, "；".join(problems))
                return
            if ctx.video is None:
                self._fail(ctx, "input_missing", "job input video is missing")
                return
            state.status = Status.RUNNING.value
            self.store.emit(state)

            stage_state = self.store.load_stage_state(job_id)
            # T-052 A6: a lost ``stage_state`` means the rerun honestly starts at
            # ASR (never "outputs exist, therefore skip"), but the user must be
            # able to see why a "finished" job is re-encoding everything.
            self._audit_stage_state_missing(job_id, state, stage_state, ctx)
            for plan in self.plans:
                if paths.cancel_flag.exists():
                    self._finish_cancelled(ctx, True)
                    return
                if self._stage_complete(plan, ctx, stage_state):
                    state.stage = plan.stage.value
                    # T-067: a skipped ASR/stage1 stage keeps the partial counter
                    # its last real run reported (its log was not truncated).
                    self._apply_translation_partial_marker(plan, state, paths)
                    state.advance_percent(plan.end_percent)
                    self.store.emit(state)
                    continue
                self._enter_stage(state, plan)
                if not self._run_stage(plan, ctx, stage_state):
                    return  # failure/cancel already finalized
            # ------------------------------------------------------ success ---
            self._collect_artifacts(ctx, stage_state, state)
            # T-060 / DESIGN §5.19 + §7.2 (2026-12-06 ruling a): units that
            # failed validation below the systemic threshold were published with
            # their ``en_text`` fallback, so the job ends in the 7th terminal
            # state ``completed_partial`` (never ``succeeded`` + count).
            if coerce_failed_unit_count(state.failed_unit_count) > 0:
                state.status = Status.COMPLETED_PARTIAL.value
            else:
                state.status = Status.SUCCEEDED.value
            state.error = None
            state.advance_percent(100)
            self.store.emit(state)
        except BaseException as exc:
            # T-052 A2: child launch/wait/exit failures and even KeyboardInterrupt
            # must write ``failed`` back to job.json before the exception leaves
            # this method (the polite ``_loop`` handler alone left a job frozen in
            # ``running``).  A cross-process kill is still covered by reconcile.
            self.last_error = exc
            self._fail_from_exception(job_id, exc)
            raise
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
        # T-067 / DESIGN §8.1: the ASR child runs asr+align+translate in one
        # process, so the Runner samples the job's own work tree while it runs
        # and advances the percent inside the 2 -> 40 band.  Every other stage
        # keeps its single start/end jump; the watcher is a no-op there.  The
        # wall clock of the launch is what separates this run's artifacts from
        # the ones a previous attempt left behind.
        progress_not_before = time.time()
        progress_stop = threading.Event()
        progress_thread = self._start_progress_watch(
            plan, ctx, progress_stop, progress_not_before
        )
        try:
            result: ProcessResult = manager.run(
                argv,
                cwd=plan.cwd(ctx),
                stdout_path=paths.log_path(plan.log_name()),
                stderr_path=paths.stage_err_log_path(plan.log_name()),
                timeout=plan.timeout,
                env_extra=self.stage_env(),
            )
        finally:
            progress_stop.set()
            if progress_thread is not None:
                progress_thread.join(PROGRESS_JOIN_SECONDS)
            with self._state_lock:
                self._current = None
        for archived in getattr(result, "archived_logs", ()) or ():
            LOGGER.info(
                "stage %s log of the previous run archived: %s", plan.stage.value, archived
            )

        if result.cancelled or paths.cancel_flag.exists():
            self._finish_cancelled(ctx, result.cancelled, note=result.kill_note)
            return False
        if result.timed_out:
            self._fail(ctx, "{0}_timeout".format(plan.stage.value), result.kill_note)
            return False
        if result.returncode != 0:
            if plan.stage == Stage.ASR:
                translation_marker = _translation_failure_marker(
                    paths.stage_err_log_path(plan.log_name())
                )
                if translation_marker is not None:
                    # T-059/T-060: ``translation_failed`` (non-unit level) and
                    # ``translation_systemic`` (systemic threshold) share the
                    # frozen ``stage1`` failure state and never reach TTS; only
                    # ``error.code`` differs.  The message keeps the marker line,
                    # which carries the failures.json/audit path for the user.
                    state.stage = Stage.STAGE1.value
                    state.artifacts = []
                    self._fail(
                        ctx,
                        _translation_failure_code(translation_marker),
                        "exit code {0}: {1}".format(result.returncode, translation_marker),
                    )
                    return False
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

        # T-060/T-067 / DESIGN §5.19 + §7.2: the translate stage runs inside ASR
        # (and is reachable again through stage1), so a *successful* stage whose
        # stdout ends with ``translation_partial: failed=<N>; ...`` means
        # "completed with N failed units".  A stage without the line (every run
        # with 0 failed units, and every run where the translate step was
        # skipped) leaves the counter untouched; it is 0 by default and reset by
        # ``retry`` (DESIGN §7.8/§7.2).  ``_run_job`` turns a non-zero counter
        # into the ``completed_partial`` terminal status.
        self._apply_translation_partial_marker(plan, state, paths)

        self._commit_stage(plan, ctx, stage_state, fingerprint, outputs, result, started)
        published = plan.publish(ctx)
        if published:
            self._register_artifacts(state, published)
        state.advance_percent(plan.end_percent)
        self.store.emit(state)
        return True

    def _apply_translation_partial_marker(
        self, plan: StagePlan, state: JobState, paths: JobPaths
    ) -> None:
        """Read ``translation_partial: failed=<N>`` from the stage's own stdout.

        Only the ASR/stage1 stages can carry the marker; ``None`` means "the
        line is absent" and leaves the counter alone (see
        :func:`_translation_partial_failed_count`).
        """
        if plan.stage not in (Stage.ASR, Stage.STAGE1):
            return
        count = _translation_partial_failed_count(paths.log_path(plan.log_name()))
        if count is not None:
            state.failed_unit_count = count

    # ------------------------------------------------- T-067 sub-progress ---

    def _start_progress_watch(
        self,
        plan: StagePlan,
        ctx: JobContext,
        stop_event: threading.Event,
        not_before: Optional[float] = None,
    ) -> Optional[threading.Thread]:
        """Start the in-stage percent sampler for stages that own a sub-band.

        Only ASR qualifies today (T-067 / DESIGN §8.1); every other stage keeps
        its single ``_enter_stage`` -> ``end_percent`` jump, so no thread is
        spawned there at all.  ``not_before`` is the wall clock of this launch:
        the files it *writes* are the only progress evidence, artifacts of an
        earlier run (retry) must not move the bar.
        """
        if plan.stage != Stage.ASR:
            return None
        thread = threading.Thread(
            target=self._watch_asr_progress,
            args=(ctx, stop_event, not_before),
            name="asr-progress-{0}".format(ctx.state.id),
            daemon=True,
        )
        thread.start()
        return thread

    def _watch_asr_progress(
        self,
        ctx: JobContext,
        stop_event: threading.Event,
        not_before: Optional[float] = None,
    ) -> None:
        """Advance percent inside the ASR band while the child runs (T-067).

        Sampling is strictly additive: ``JobState.advance_percent`` refuses a
        smaller value, so a slow/unreadable work tree can only stall the bar, it
        can never move it backwards.  ``store.emit`` appends one ordinary event,
        i.e. the §7.5 payload shape and the append-only ``events.jsonl``
        contract are untouched.
        """
        state = ctx.state
        while not stop_event.wait(PROGRESS_POLL_SECONDS):
            try:
                target = self._asr_sub_progress(ctx, not_before)
            except OSError:  # unreadable work tree: keep the current value
                continue
            if target is None:
                continue
            with self._state_lock:
                if float(target) <= float(state.percent):
                    continue
                state.advance_percent(target)
                try:
                    self.store.emit(state)
                except (KeyError, ValueError, OSError):
                    return

    def _asr_sub_progress(
        self, ctx: JobContext, not_before: Optional[float] = None
    ) -> Optional[float]:
        """Percent of the ASR band from the job's own work tree (read-only)."""
        base = ctx.paths.stage_dir("asr")
        stem = ctx.stem
        percent: Optional[float] = None
        milestones = (
            ("wav", base / "audio" / "{0}.wav".format(stem)),
            ("split", base / "split" / stem / "vad_intervals.json"),
            ("transcript", base / "transcript" / stem / "full.txt"),
            ("alignment", base / "alignment" / stem / "full.json"),
        )
        for name, candidate in milestones:
            if candidate.is_file():
                percent = ASR_MILESTONE_PERCENT[name]
        log_path = ctx.paths.log_path(Stage.ASR.value)
        for translate_dir in sorted(base.glob("refine/*/translate")):
            value = _translate_percent(translate_dir, log_path, not_before=not_before)
            if value is not None and (percent is None or float(value) > float(percent)):
                percent = value
        return percent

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

    def _stale_stage_outputs(self, ctx: JobContext) -> List[str]:
        """Stages whose declared outputs already exist from an earlier run."""
        stale: List[str] = []
        for plan in self.plans:
            try:
                outputs = [Path(item) for item in plan.outputs(ctx)]
            except Exception:  # a plan that cannot describe itself is not evidence
                continue
            for output in outputs:
                try:
                    if output.is_file() and output.stat().st_size > 0:
                        stale.append(plan.stage.value)
                        break
                except OSError:
                    continue
        return stale

    def _audit_stage_state_missing(
        self,
        job_id: str,
        state: JobState,
        stage_state: Dict[str, Any],
        ctx: JobContext,
    ) -> None:
        """T-052 A6: record *why* a "finished" job restarts at ASR.

        ``stage_state`` is the only progress truth: when it is gone the chain is
        rerun from ASR even though old outputs are on disk.  That is deliberate
        (never publish a half-finished product from untrusted artifacts), so it
        has to be visible.
        """
        if stage_state.get("stages"):
            return
        stale = self._stale_stage_outputs(ctx)
        if not stale:
            return  # first ever run: nothing to explain
        LOGGER.warning(
            "stage_state missing; rerunning from asr (job %s, existing outputs: %s)",
            job_id,
            ", ".join(stale),
        )
        try:
            self.store.append_audit(
                job_id,
                STAGE_STATE_MISSING_CHECK,
                level="warning",
                details={"from_stage": Stage.ASR.value, "existing_outputs": stale},
                state=state,
            )
        except (KeyError, ValueError, OSError) as exc:  # audited, but never fatal
            LOGGER.warning(
                "cannot append %s audit for job %s: %s",
                STAGE_STATE_MISSING_CHECK,
                job_id,
                exc,
            )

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
        # T-052 follow-up: a failed job owns no executor any more (the child has
        # exited or the stage never spawned), so the recorded pid/marker would
        # only survive as a dead breadcrumb.  Reuse the A2 cleanup so the
        # non-zero-exit/timeout/prepare paths match the crash path; liveness of
        # any surviving child is still proven by its command-line marker.
        self._clear_executor_records(ctx.paths)

    def _fail_from_exception(self, job_id: str, exc: BaseException) -> None:
        """T-052 A2: write ``failed`` back, then drop the executor breadcrumbs.

        ``stage``/``percent`` are kept from the last emitted state so the failure
        reports where the run actually stopped; a terminal state is never
        rewritten (a cancelled/timed-out job keeps its own ending).
        """
        try:
            state = self.store.load(job_id)
            if state.is_terminal:
                return
            state.status = Status.FAILED.value
            state.error = make_error("runner_error", "{0}: {1}".format(type(exc).__name__, exc))
            self.store.emit(state)
            self._clear_executor_records(self.store.paths(job_id))
        except Exception:  # pragma: no cover - last-resort guard
            pass

    def _clear_executor_records(self, paths: JobPaths) -> None:
        """Remove the recorded executor pid/marker of a crashed run (T-052 A2)."""
        for name in (EXECUTOR_PID_NAME, EXECUTOR_MARKER_NAME):
            try:
                (paths.runner_state_dir / name).unlink()
            except OSError:
                continue

    def _clear_translation_failure(self, paths: JobPaths) -> None:
        """Drop leftover ``<asr>/refine/*/translate/failure.json`` audits.

        The translate stage (``pipeline/asr/pipeline/translate.py``) writes the
        audit into its own video directory and the Runner copies the audit path
        into ``error.message``; a rerun that fails elsewhere therefore keeps
        pointing at the *previous* attempt's details.  Only that one audit file is
        removed -- ``translate/translation.json`` (T-052 A4 partial cache),
        ``units/`` and every other stage audit stay, exactly like the executor
        breadcrumbs above.
        """
        refine = paths.stage_dir("asr") / ASR_REFINE_DIRNAME
        for path in sorted(refine.glob("*/translate/" + TRANSLATION_FAILURE_NAME)):
            try:
                path.unlink()
            except OSError as exc:
                LOGGER.warning("cannot remove stale %s: %s", path, exc)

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
    "ENVIRONMENT_ERROR_CODE",
    "ENVIRONMENT_ERROR_HINT",
    "EXECUTOR_MARKER_NAME",
    "EXECUTOR_PID_NAME",
    "ExecutorVerdict",
    "JobConflict",
    "JobNotFound",
    "ProcessInfo",
    "ProcessInspector",
    "RUNNER_LOST_CODE",
    "RUNNER_LOST_MESSAGE",
    "Runner",
    "RunnerError",
    "STAGE_ORDER",
    "STAGE_STATE_MISSING_CHECK",
    "Status",
    "imported_model_modules",
    "new_job_id",
    "process_snapshot",
]