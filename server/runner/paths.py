"""Job directory layout (DESIGN §2/§5, T-004 acceptance item 2).

``resource/jobs/{id}/`` always contains ``input/``, ``work/``, ``output/``,
``job.json`` and ``events.jsonl``; the cancel flag lives in ``work/cancel.flag``
(DESIGN §2).  This module owns no policy beyond the layout itself.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

CANCEL_FLAG_NAME = "cancel.flag"
JOB_JSON_NAME = "job.json"
EVENTS_NAME = "events.jsonl"
RUNNER_STATE_DIRNAME = ".runner"
STAGE_STATE_NAME = "stage_state.json"

_SAFE_STEM = re.compile(r"[^0-9A-Za-z\u4e00-\u9fff._-]+")


def safe_stem(name: str, limit: int = 48) -> str:
    """Derive a filesystem-safe, stable stem for upstream stage outputs."""
    stem = Path(str(name)).stem
    stem = _SAFE_STEM.sub("_", stem).strip("._-")
    stem = stem[:limit].strip("._-")
    return stem or "source"


@dataclass(frozen=True)
class JobPaths:
    """Frozen per-job directory contract."""

    root: Path

    @property
    def input(self) -> Path:
        return self.root / "input"

    @property
    def work(self) -> Path:
        return self.root / "work"

    @property
    def output(self) -> Path:
        return self.root / "output"

    @property
    def job_json(self) -> Path:
        return self.root / JOB_JSON_NAME

    @property
    def events_jsonl(self) -> Path:
        return self.root / EVENTS_NAME

    @property
    def cancel_flag(self) -> Path:
        return self.work / CANCEL_FLAG_NAME

    @property
    def runner_state_dir(self) -> Path:
        return self.work / RUNNER_STATE_DIRNAME

    @property
    def stage_state(self) -> Path:
        return self.runner_state_dir / STAGE_STATE_NAME

    def stage_dir(self, stage: str) -> Path:
        """Intermediate directory owned by exactly one stage."""
        return self.work / str(stage)

    def log_path(self, stage: str) -> Path:
        return self.runner_state_dir / "logs" / "{0}.log".format(str(stage))

    def stage_err_log_path(self, stage: str) -> Path:
        return self.runner_state_dir / "logs" / "{0}.stderr.log".format(str(stage))

    def ensure(self) -> "JobPaths":
        """Create the frozen layout plus Runner-internal scratch dirs."""
        for directory in (
            self.input,
            self.work,
            self.output,
            self.runner_state_dir,
            self.runner_state_dir / "logs",
        ):
            directory.mkdir(parents=True, exist_ok=True)
        return self


def job_paths(jobs_root: Path, job_id: str) -> JobPaths:
    if not job_id or any(sep in str(job_id) for sep in ("/", "\\", "..")):
        raise ValueError("invalid job id: {0!r}".format(job_id))
    return JobPaths(Path(jobs_root) / str(job_id))