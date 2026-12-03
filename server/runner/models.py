"""Frozen job/state contracts for the T-004 single-threaded pipeline Runner.

Contract sources (read-only):
  - docs/DESIGN.md §3  : job.json fields, events.jsonl line shape, schema_version
  - docs/DESIGN.md §7.2: job query payload shape (payloads in events.jsonl are
                         byte-identical in structure to GET /api/jobs/{id})
  - docs/tasks/T-004-pipeline-runner.md (stage graph, statuses, cancel)
  - docs/tasks/T-060.md / DESIGN §7.2 增补: ``failed_unit_count:int`` (T-060)

No field may be renamed or added here without a Lead-approved contract change.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

# DESIGN §3: every task file carries integer schema_version == 1.
SCHEMA_VERSION = 1

DEFAULT_VOICE_ID = "voice_odette"

# DESIGN §7.2 / §7.6: only these four artifact kinds are downloadable.
ARTIFACT_KINDS = ("video", "bilingual_srt", "zh_srt", "wav")

# DESIGN §7.6: artifact URL shape owned by T-003; Runner only stores paths.
ARTIFACT_URL_TEMPLATE = "/api/jobs/{job_id}/artifacts/{kind}"


class Status(str, Enum):
    """DESIGN §3 status enum (frozen, 7 values since the 2026-12-06 ruling a).

    ``completed_partial`` (T-060) is the 7th value: the translate stage finished
    with unit-level failures below the systemic threshold, the failed units were
    published with their ``en_text`` fallback and the job produced artifacts.
    It is a **terminal** state and one of the three retryable states.
    """

    QUEUED = "queued"
    RUNNING = "running"
    CANCELLING = "cancelling"
    SUCCEEDED = "succeeded"
    COMPLETED_PARTIAL = "completed_partial"
    FAILED = "failed"
    CANCELLED = "cancelled"


STATUS_VALUES = tuple(status.value for status in Status)

# DESIGN §7.7 / §7.8: only terminal jobs may be deleted or listed as finished.
TERMINAL_STATUSES = frozenset(
    {
        Status.SUCCEEDED.value,
        Status.COMPLETED_PARTIAL.value,
        Status.FAILED.value,
        Status.CANCELLED.value,
    }
)

# SPEC §5 (2026-12-06 ruling a): retry releases failed/cancelled/completed_partial.
RETRYABLE_STATUSES = frozenset(
    {Status.FAILED.value, Status.CANCELLED.value, Status.COMPLETED_PARTIAL.value}
)


class Stage(str, Enum):
    """DESIGN §3 stage enum (frozen) -- includes ``compress`` (T-012/T-004)."""

    SURVEY = "survey"
    ASR = "asr"
    STAGE1 = "stage1"
    TTS = "tts"
    COMPRESS = "compress"
    RENDER = "render"


STAGE_VALUES = tuple(stage.value for stage in Stage)


def make_error(code: str, message: str) -> Dict[str, str]:
    """DESIGN §7: unified error body {code, message}."""
    return {"code": str(code), "message": str(message)}


def coerce_failed_unit_count(value: Any) -> int:
    """DESIGN §7.2 (T-060): ``failed_unit_count`` is a non-negative int.

    A ``job.json`` written before T-060 has no key at all, and a hand-edited or
    corrupt value must never fail the load: anything unusable reads as ``0``
    (backwards compatible), negatives are clamped to ``0``.
    """
    if isinstance(value, bool):
        return 0
    try:
        count = int(float(value))
    except (TypeError, ValueError):  # includes NaN / non-numeric strings
        return 0
    return max(0, int(count))


def clamp_percent(value: float) -> float:
    """DESIGN §3: percent is a 0-100 number."""
    try:
        num = float(value)
    except (TypeError, ValueError):
        num = 0.0
    if num != num or num in (float("inf"), float("-inf")):  # NaN / inf guard
        num = 0.0
    num = min(100.0, max(0.0, num))
    num = round(num, 1)
    return int(num) if float(num).is_integer() else num


@dataclass
class JobState:
    """Authoritative job state persisted in ``resource/jobs/{id}/job.json``.

    job.json keeps ``{kind, path}`` artifacts (DESIGN §3); the API/SSE payload
    shape (DESIGN §7.2) exposes ``{kind, url}`` instead, produced by
    :meth:`to_payload` without touching the stored schema.
    """

    id: str
    status: str = Status.QUEUED.value
    stage: Optional[str] = None
    percent: float = 0.0
    # T-060 / DESIGN §7.2: number of translation units that failed validation
    # and were published with the ``en_text`` fallback (>0 iff the job ends
    # ``completed_partial``; 0 for every other state, missing key reads 0).
    failed_unit_count: int = 0
    error: Optional[Dict[str, str]] = None
    voice_id: str = DEFAULT_VOICE_ID
    artifacts: List[Dict[str, str]] = field(default_factory=list)
    schema_version: int = SCHEMA_VERSION

    # ---------------------------------------------------------------- state ---

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES

    def advance_percent(self, value: float) -> float:
        """Progress is monotonic (DESIGN §3): never move backwards."""
        current = clamp_percent(self.percent)
        target = clamp_percent(value)
        if float(target) > float(current):
            self.percent = target
        else:
            self.percent = current
        return self.percent

    # ------------------------------------------------------------- contract ---

    def to_job_dict(self) -> Dict[str, Any]:
        """job.json body: DESIGN §3 field order, frozen keys."""
        return {
            "schema_version": int(self.schema_version),
            "id": self.id,
            "status": self.status,
            "stage": self.stage,
            "percent": clamp_percent(self.percent),
            "failed_unit_count": coerce_failed_unit_count(self.failed_unit_count),
            "error": None if self.error is None else {
                "code": str(self.error.get("code", "")),
                "message": str(self.error.get("message", "")),
            },
            "voice_id": self.voice_id,
            "artifacts": [
                {"kind": str(item.get("kind", "")), "path": str(item.get("path", ""))}
                for item in self.artifacts
                if item.get("kind") in ARTIFACT_KINDS
            ],
        }

    def to_payload(self) -> Dict[str, Any]:
        """API/SSE payload: exactly DESIGN §7.2, same structure everywhere."""
        return {
            "id": self.id,
            "status": self.status,
            "stage": self.stage,
            "percent": clamp_percent(self.percent),
            "failed_unit_count": coerce_failed_unit_count(self.failed_unit_count),
            "error": None if self.error is None else {
                "code": str(self.error.get("code", "")),
                "message": str(self.error.get("message", "")),
            },
            "artifacts": [
                {
                    "kind": str(item.get("kind", "")),
                    "url": ARTIFACT_URL_TEMPLATE.format(
                        job_id=self.id, kind=str(item.get("kind", ""))
                    ),
                }
                for item in self.artifacts
                if item.get("kind") in ARTIFACT_KINDS
            ],
        }

    @classmethod
    def from_job_dict(cls, data: Dict[str, Any]) -> "JobState":
        """Load job.json defensively; unknown/extra keys are ignored."""
        artifacts = []
        for item in data.get("artifacts") or []:
            if isinstance(item, dict) and item.get("kind") in ARTIFACT_KINDS:
                artifacts.append(
                    {"kind": str(item["kind"]), "path": str(item.get("path", ""))}
                )
        schema_version = data.get("schema_version", SCHEMA_VERSION)
        try:
            schema_version = int(schema_version)
        except (TypeError, ValueError):
            schema_version = SCHEMA_VERSION
        if schema_version != SCHEMA_VERSION:
            raise ValueError(
                "unsupported job.json schema_version {0} (expected {1})".format(
                    schema_version, SCHEMA_VERSION
                )
            )
        error = data.get("error")
        if not isinstance(error, dict):
            error = None
        else:
            error = {
                "code": str(error.get("code", "")),
                "message": str(error.get("message", "")),
            }
        return cls(
            id=str(data["id"]),
            status=str(data.get("status", Status.QUEUED.value)),
            stage=None if data.get("stage") is None else str(data.get("stage")),
            percent=clamp_percent(data.get("percent", 0)),
            failed_unit_count=coerce_failed_unit_count(data.get("failed_unit_count", 0)),
            error=error,
            voice_id=str(data.get("voice_id", DEFAULT_VOICE_ID)),
            artifacts=artifacts,
            schema_version=schema_version,
        )