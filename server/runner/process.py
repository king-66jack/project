"""Subprocess boundary: one inference child at a time, real Windows tree kill.

DESIGN §1/§4: the API/Runner process never imports or loads a model; every
stage runs as a child process of the matching venv and the process exit is the
final resource boundary (models are unloaded when the child dies).

Cancellation contract (DESIGN §1/§9, T-004 acceptance item 4):
``cancel.flag`` is written by the API, the Runner notices it while the child
runs, and the *whole* Windows process tree is terminated with
``taskkill /T /F /PID <pid>`` -- no orphan children/grandchildren.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence

# Windows process creation flags: own process group so /T walks the whole tree,
# and no console window popping up for the local single-user app.
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000

_IS_WINDOWS = sys.platform == "win32"


def _child_env(extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONUTF8"] = "1"
    # Desktop credentials authenticate the sidecar HTTP boundary only.  Stage
    # children (and anything they spawn) must not inherit the bearer token.
    env.pop("STUDYHACK_DESKTOP_TOKEN", None)
    # This is a local single-machine app: Ollama/FFmpeg calls must never be
    # routed through a machine-level proxy, and an inherited proxy bypass list
    # containing "[::1]" crashes httpx URL parsing inside the ASR chain.
    for key in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
    ):
        env.pop(key, None)
    local_bypass = "localhost,127.0.0.1"
    env["NO_PROXY"] = local_bypass
    env["no_proxy"] = local_bypass
    if extra:
        env.update({str(key): str(value) for key, value in extra.items()})
    return env


def _taskkill_path() -> str:
    return shutil.which("taskkill") or os.path.join(
        os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe"
    )


def pid_alive(pid: int) -> bool:
    """Windows liveness probe used by the real-tree cancellation self-check."""
    if not pid or int(pid) <= 0:
        return False
    if not _IS_WINDOWS:
        try:
            os.kill(int(pid), 0)
            return True
        except OSError:
            return False
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "PID eq {0}".format(int(pid)), "/NH", "/FO", "CSV"],
            capture_output=True,
            text=True,
            timeout=30,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return str(int(pid)) in (out.stdout or "")


@dataclass
class ProcessResult:
    argv: List[str] = field(default_factory=list)
    returncode: Optional[int] = None
    cancelled: bool = False
    timed_out: bool = False
    duration_s: float = 0.0
    pid: Optional[int] = None
    kill_note: str = ""
    # T-067: logs of a previous run of the same stage, moved aside on start.
    archived_logs: List[str] = field(default_factory=list)


def archive_stage_log(path: Path) -> Optional[Path]:
    """Move a previous run's stage log aside before the next run writes it.

    T-067 / DESIGN §7.5: stage logs used to be opened in ``"ab"`` mode, so a
    rerun of the same job+stage appended to (and inherited) the previous
    attempt's lines.  ``Runner._translation_failure_marker`` scans the log for
    ``translation_failed:``/``translation_systemic:`` markers, which made a
    *stale* line from an earlier run classify the new run as a translation
    failure.

    The old log is therefore renamed to ``<name>.log.N`` (N = 1, 2, ...; audit
    is kept, nothing is deleted) and the caller creates a fresh file.  When the
    rename is impossible (file locked by a dying child, permission problem) the
    file is truncated in place, so the invariant "the current log holds only
    the current run" still holds.

    Returns the archive path, ``None`` when there was nothing to archive.
    """
    path = Path(path)
    try:
        if not path.is_file() or path.stat().st_size <= 0:
            return None
    except OSError:
        return None
    index = 1
    while True:
        archive = path.with_name("{0}.{1}".format(path.name, index))
        try:
            if not archive.exists():
                break
        except OSError:  # pragma: no cover - unreadable dir entry
            break
        index += 1
    try:
        os.replace(path, archive)
        return archive
    except OSError:
        # Cannot archive (e.g. still open elsewhere): truncate so a stale marker
        # can never be read as the current run's outcome.
        try:
            with open(path, "wb"):
                pass
        except OSError:  # pragma: no cover - last resort, keep the old file
            pass
        return None


class ProcessManager:
    """Spawns exactly one stage child at a time; enforces the serial contract."""

    def __init__(
        self,
        cancel_flag: Optional[Path] = None,
        poll_interval: float = 0.2,
        kill_grace_seconds: float = 15.0,
    ):
        self.cancel_flag = Path(cancel_flag) if cancel_flag is not None else None
        self.poll_interval = float(poll_interval)
        self.kill_grace_seconds = float(kill_grace_seconds)
        self._lock = threading.RLock()
        self._active: Optional[subprocess.Popen] = None
        self._busy = False

    # ------------------------------------------------------------------ state ---

    @property
    def active_pid(self) -> Optional[int]:
        with self._lock:
            return None if self._active is None else self._active.pid

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._busy

    def cancel_requested(self) -> bool:
        return self.cancel_flag is not None and self.cancel_flag.exists()

    # -------------------------------------------------------------------- run ---

    def run(
        self,
        argv: Sequence[str],
        cwd: Path,
        stdout_path: Path,
        stderr_path: Path,
        timeout: Optional[float] = None,
        env_extra: Optional[Dict[str, str]] = None,
    ) -> ProcessResult:
        argv = [str(part) for part in argv]
        stdout_path = Path(stdout_path)
        stderr_path = Path(stderr_path)
        stdout_path.parent.mkdir(parents=True, exist_ok=True)
        stderr_path.parent.mkdir(parents=True, exist_ok=True)

        with self._lock:
            if self._busy:
                # T-004 item 1: never more than one inference child.
                raise RuntimeError(
                    "a stage child process is already running (single-child contract)"
                )
            self._busy = True

        started = time.monotonic()
        result = ProcessResult(argv=argv)
        # T-067: never append to a previous run's log (stale failure markers).
        last_archive = archive_stage_log(stdout_path)
        err_archive = archive_stage_log(stderr_path)
        result.archived_logs = [
            str(item) for item in (last_archive, err_archive) if item is not None
        ]
        out_handle = open(stdout_path, "ab")
        err_handle = open(stderr_path, "ab")
        try:
            flags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP if _IS_WINDOWS else 0
            proc = subprocess.Popen(
                argv,
                cwd=str(cwd),
                env=_child_env(env_extra),
                stdin=subprocess.DEVNULL,
                stdout=out_handle,
                stderr=err_handle,
                creationflags=flags,
                close_fds=True,
            )
            with self._lock:
                self._active = proc
            result.pid = proc.pid
            try:
                result = self._supervise(proc, result, timeout)
            finally:
                with self._lock:
                    self._active = None
        finally:
            try:
                out_handle.close()
            finally:
                err_handle.close()
            with self._lock:
                self._busy = False
            result.duration_s = round(time.monotonic() - started, 3)
        return result

    def kill_active(self) -> None:
        """Emergency stop used by ``Runner.stop`` and by the API shutdown hook."""
        with self._lock:
            proc = self._active
        if proc is not None:
            self._terminate_tree(proc)

    # --------------------------------------------------------------- private ---

    def _supervise(
        self,
        proc: subprocess.Popen,
        result: ProcessResult,
        timeout: Optional[float],
    ) -> ProcessResult:
        deadline = None if timeout is None else time.monotonic() + float(timeout)
        while True:
            try:
                proc.wait(timeout=self.poll_interval)
                result.returncode = proc.returncode
                return result
            except subprocess.TimeoutExpired:
                pass
            if self.cancel_requested():
                result.kill_note = self._terminate_tree(proc)
                result.cancelled = True
                result.returncode = proc.returncode
                return result
            if deadline is not None and time.monotonic() >= deadline:
                result.kill_note = self._terminate_tree(proc)
                result.timed_out = True
                result.returncode = proc.returncode
                return result

    def _terminate_tree(self, proc: subprocess.Popen) -> str:
        """Terminate the entire Windows process tree (``taskkill /T /F``)."""
        pid = proc.pid
        notes: List[str] = []
        if _IS_WINDOWS:
            try:
                # /T = tree (children + grandchildren), /F = force.
                completed = subprocess.run(
                    [_taskkill_path(), "/T", "/F", "/PID", str(pid)],
                    capture_output=True,
                    text=True,
                    timeout=60,
                    creationflags=CREATE_NO_WINDOW,
                )
                notes.append(
                    "taskkill rc={0} {1}".format(
                        completed.returncode,
                        (completed.stdout or completed.stderr or "").strip(),
                    )
                )
            except (OSError, subprocess.SubprocessError) as exc:
                notes.append("taskkill failed: {0}".format(exc))
        else:
            proc.terminate()
            notes.append("terminate()")
        try:
            proc.wait(timeout=self.kill_grace_seconds)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=self.kill_grace_seconds)
            notes.append("kill() fallback")
        if _IS_WINDOWS:
            notes.append("pid {0} alive={1}".format(pid, pid_alive(pid)))
        return "; ".join(notes)


__all__ = [
    "CREATE_NEW_PROCESS_GROUP",
    "CREATE_NO_WINDOW",
    "ProcessManager",
    "ProcessResult",
    "archive_stage_log",
    "pid_alive",
]