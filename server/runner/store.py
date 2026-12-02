"""File-backed job persistence: atomic ``job.json`` + append-only ``events.jsonl``.

DESIGN §3: "阶段文件先写同目录临时文件，再原子替换" and "执行队列在内存中，
任务与事件落盘；文件清单不引数据库".  No database, no polling-based state
machine -- ``events.jsonl`` is the event source for SSE (DESIGN §7.5).
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from .models import SCHEMA_VERSION, JobState, Status, clamp_percent
from .paths import JobPaths, job_paths

LOGGER = logging.getLogger("studyhack.runner.store")


def _utc_now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write ``path`` atomically: same-directory temp file + fsync + os.replace."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / ".{0}.{1}.{2}.tmp".format(path.name, os.getpid(), uuid.uuid4().hex[:8])
    try:
        with open(tmp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def atomic_write_json(path: Path, payload: Any) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    atomic_write_bytes(path, (text + "\n").encode("utf-8"))


class JobStore:
    """Thread-safe store shared by the API worker and the single Runner thread.

    Writes are serialized by one re-entrant lock; ``job.json`` is replaced
    atomically and ``events.jsonl`` lines are appended + fsynced, so a crash can
    never expose a half-written state file (T-004 acceptance item 1).
    """

    def __init__(self, jobs_root: Path):
        self.jobs_root = Path(jobs_root)
        self._lock = threading.RLock()
        self._seq: Dict[str, int] = {}

    # ------------------------------------------------------------- lifecycle ---

    def exists(self, job_id: str) -> bool:
        return job_paths(self.jobs_root, job_id).job_json.is_file()

    def paths(self, job_id: str) -> JobPaths:
        return job_paths(self.jobs_root, job_id)

    def create(self, job_id: str, voice_id: str) -> JobState:
        with self._lock:
            paths = self.paths(job_id)
            paths.ensure()
            state = JobState(id=str(job_id), voice_id=str(voice_id))
            self._write_state(paths, state)
            self._append_event(paths, state)
            return state

    def load(self, job_id: str) -> JobState:
        with self._lock:
            return self._load_locked(job_id)

    def list_job_ids(self) -> List[str]:
        if not self.jobs_root.is_dir():
            return []
        ids = [
            child.name
            for child in self.jobs_root.iterdir()
            if child.is_dir() and (child / "job.json").is_file()
        ]
        return sorted(ids)

    def list_states(self) -> List[JobState]:
        """DESIGN §7.7 history source: scan ``jobs_root``, newest id first.

        One unreadable directory (corrupt job.json, schema mismatch, I/O error)
        is skipped with a warning instead of failing the whole listing; an
        empty/missing jobs_root yields an empty list.  No database involved.
        """
        with self._lock:
            states: List[JobState] = []
            for job_id in self.list_job_ids():
                try:
                    states.append(self._load_locked(job_id))
                except (KeyError, ValueError, OSError) as exc:
                    LOGGER.warning(
                        "skipping unreadable job directory %s: %s", job_id, exc
                    )
        states.sort(key=lambda state: state.id, reverse=True)
        return states

    def discard(self, job_id: str) -> None:
        """DESIGN §7.7 delete: remove the whole job directory + memory state.

        Raises ``KeyError`` when the job directory does not exist.  Callers
        must only discard terminal states (enforced by ``Runner.delete``);
        in-memory sequence state is dropped so a recreated id never reuses seq.
        """
        with self._lock:
            paths = self.paths(job_id)
            if not paths.job_json.is_file():
                raise KeyError(job_id)
            shutil.rmtree(paths.root)
            self._seq.pop(str(job_id), None)

    # ---------------------------------------------------------------- writes ---

    def save(self, state: JobState) -> None:
        """Persist state only (no event)."""
        with self._lock:
            self._write_state(self.paths(state.id), state)

    def emit(self, state: JobState) -> Dict[str, Any]:
        """Persist job.json atomically, then append the matching SSE event."""
        with self._lock:
            paths = self.paths(state.id)
            self._write_state(paths, state)
            return self._append_event(paths, state)

    def append_event(self, state: JobState) -> Dict[str, Any]:
        with self._lock:
            return self._append_event(self.paths(state.id), state)

    def append_audit(
        self,
        job_id: str,
        check: str,
        level: str = "warning",
        details: Optional[Dict[str, Any]] = None,
        state: Optional[JobState] = None,
    ) -> Dict[str, Any]:
        """Append one audit line (T-052) that stays a valid ``events.jsonl`` event.

        DESIGN §3 requires every line to carry ``seq``/``ts``/``payload`` and the
        payload to mirror ``GET /api/jobs/{id}``; the audit identity is added as
        top-level ``check``/``level``/``details``.  SSE only forwards ``payload``,
        so the frozen stream shape is unchanged, and going through the same
        sequence counter keeps ``seq`` strictly increasing.
        """
        with self._lock:
            paths = self.paths(job_id)
            if state is None:
                state = self._load_locked(job_id)
            return self._append_event(
                paths,
                state,
                extra={
                    "check": str(check),
                    "level": str(level),
                    "details": dict(details or {}),
                },
            )

    # ---------------------------------------------------------------- events ---

    def events(self, job_id: str, after_seq: int = 0) -> List[Dict[str, Any]]:
        path = self.paths(job_id).events_jsonl
        return [event for event in _read_events(path) if int(event.get("seq", 0)) > int(after_seq)]

    def next_seq(self, job_id: str) -> int:
        with self._lock:
            return self._seq_locked(self.paths(job_id))

    def tail(
        self,
        job_id: str,
        after_seq: int = 0,
        timeout: Optional[float] = None,
        poll_interval: float = 0.2,
    ) -> Iterator[Dict[str, Any]]:
        """Yield events with ``seq > after_seq`` as they are appended (SSE source).

        Blocks up to ``timeout`` seconds per wait; the caller decides when to
        stop (T-003 owns the SSE route, this is the event source helper).
        """
        path = self.paths(job_id).events_jsonl
        last_seq = int(after_seq)
        deadline = None if timeout is None else time.monotonic() + float(timeout)
        while True:
            for event in self.events(job_id, after_seq=last_seq):
                last_seq = int(event.get("seq", last_seq))
                yield event
            if deadline is not None and time.monotonic() >= deadline:
                return
            if deadline is None and not path.exists():
                return
            time.sleep(poll_interval)

    # ----------------------------------------------------------- stage state ---

    def load_stage_state(self, job_id: str) -> Dict[str, Any]:
        path = self.paths(job_id).stage_state
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"schema_version": SCHEMA_VERSION, "stages": {}}
        if not isinstance(data, dict) or not isinstance(data.get("stages"), dict):
            return {"schema_version": SCHEMA_VERSION, "stages": {}}
        data.setdefault("schema_version", SCHEMA_VERSION)
        return data

    def save_stage_state(self, job_id: str, data: Dict[str, Any]) -> None:
        atomic_write_json(self.paths(job_id).stage_state, data)

    # --------------------------------------------------------------- private ---

    def _load_locked(self, job_id: str) -> JobState:
        paths = self.paths(job_id)
        if not paths.job_json.is_file():
            raise KeyError(job_id)
        data = json.loads(paths.job_json.read_text(encoding="utf-8"))
        return JobState.from_job_dict(data)

    def _write_state(self, paths: JobPaths, state: JobState) -> None:
        state.percent = clamp_percent(state.percent)
        atomic_write_json(paths.job_json, state.to_job_dict())

    def _seq_locked(self, paths: JobPaths) -> int:
        job_id = paths.root.name
        if job_id not in self._seq:
            events = _read_events(paths.events_jsonl)
            self._seq[job_id] = int(events[-1]["seq"]) if events else 0
        return self._seq[job_id]

    def _append_event(
        self,
        paths: JobPaths,
        state: JobState,
        extra: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        paths.ensure()
        seq = self._seq_locked(paths) + 1
        event: Dict[str, Any] = {"seq": seq, "ts": _utc_now(), "payload": state.to_payload()}
        if extra:
            event.update(extra)
        line = json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"
        with open(paths.events_jsonl, "ab") as handle:
            handle.write(line.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        self._seq[paths.root.name] = seq
        return event


def _read_events(path: Path, limit: int = 0) -> List[Dict[str, Any]]:
    """Read complete JSONL lines; a torn trailing line is ignored until rewritten."""
    if not Path(path).is_file():
        return []
    events: List[Dict[str, Any]] = []
    raw = Path(path).read_bytes()
    for line in raw.splitlines():
        text = line.strip()
        if not text:
            continue
        try:
            event = json.loads(text.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        if isinstance(event, dict) and "seq" in event and "payload" in event:
            events.append(event)
    if limit and len(events) > limit:
        return events[-limit:]
    return events


def terminal_event_emitted(events: List[Dict[str, Any]], status: str) -> bool:
    """True when the last event already carries the terminal status."""
    return bool(events) and events[-1].get("payload", {}).get("status") == status


__all__ = [
    "JobStore",
    "atomic_write_bytes",
    "atomic_write_json",
    "terminal_event_emitted",
    "Status",
]