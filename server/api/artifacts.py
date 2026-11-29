"""DESIGN §7.6 whitelisted artifact file service.

Only the four frozen artifact kinds registered by the Runner are servable, and
only from inside that job's own directory (no traversal, no arbitrary reads).
``Range`` handling (206) comes from Starlette's ``FileResponse``.
"""

from __future__ import annotations

import urllib.parse
from pathlib import Path
from typing import Dict

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse

from runner import ARTIFACT_KINDS, Runner

from .deps import get_runner_service, load_job_state
from .errors import ApiError

router = APIRouter(tags=["artifacts"])

DISPOSITION_VALUES = ("inline", "attachment")

MEDIA_TYPES: Dict[str, str] = {
    "video": "video/mp4",
    "bilingual_srt": "application/x-subrip; charset=utf-8",
    "zh_srt": "application/x-subrip; charset=utf-8",
    "wav": "audio/wav",
}


@router.get("/api/jobs/{job_id}/artifacts/{kind}")
async def download_artifact(
    job_id: str,
    kind: str,
    disposition: str = "inline",
    runner: Runner = Depends(get_runner_service),
) -> FileResponse:
    """Serve one whitelisted artifact (``inline`` by default, §7.6)."""
    if kind not in ARTIFACT_KINDS:
        raise ApiError(
            400,
            "invalid_kind",
            "invalid artifact kind {0!r}; allowed: {1}".format(
                kind, ", ".join(ARTIFACT_KINDS)
            ),
        )
    mode = str(disposition or "").strip()
    if mode not in DISPOSITION_VALUES:
        raise ApiError(
            400,
            "invalid_disposition",
            "invalid disposition {0!r}; allowed: inline, attachment".format(disposition),
        )

    state = load_job_state(runner, job_id)
    registered = {
        str(item.get("kind")): str(item.get("path") or "")
        for item in state.artifacts
        if isinstance(item, dict)
    }
    raw_path = registered.get(kind)
    if not raw_path:
        if state.is_terminal:
            raise ApiError(
                404,
                "artifact_not_found",
                "job {0!r} has no {1} artifact".format(str(job_id), kind),
            )
        raise ApiError(
            409,
            "artifact_not_ready",
            "artifact {0!r} of job {1!r} is not ready yet (status {2})".format(
                kind, str(job_id), state.status
            ),
        )

    path = _whitelisted_path(Path(runner.store.jobs_root), job_id, raw_path)
    filename = path.name or kind
    return FileResponse(
        path,
        media_type=MEDIA_TYPES.get(kind, "application/octet-stream"),
        headers={"Content-Disposition": content_disposition(mode, filename)},
    )


def _whitelisted_path(jobs_root: Path, job_id: str, raw_path: str) -> Path:
    """Resolve the registered path and prove it lives inside this job's dir."""
    job_root = (Path(jobs_root) / str(job_id)).resolve()
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = job_root / candidate
    try:
        resolved = candidate.resolve(strict=False)
    except OSError as exc:  # pragma: no cover - defensive
        raise ApiError(404, "artifact_not_found", "artifact path is unreadable") from exc

    if resolved != job_root and job_root not in resolved.parents:
        raise ApiError(
            404, "artifact_not_found", "artifact path is outside the job directory"
        )
    if not resolved.is_file():
        raise ApiError(404, "artifact_not_found", "artifact file is missing")
    try:
        if resolved.stat().st_size <= 0:
            raise ApiError(404, "artifact_not_found", "artifact file is empty")
    except OSError as exc:  # pragma: no cover - defensive
        raise ApiError(404, "artifact_not_found", "artifact file is unreadable") from exc
    return resolved


def content_disposition(mode: str, filename: str) -> str:
    """RFC 6266/5987 header, ASCII-safe for any uploaded/output file name."""
    ascii_name = filename.encode("ascii", "replace").decode("ascii").replace('"', "_")
    quoted = urllib.parse.quote(filename, safe="")
    return "{0}; filename=\"{1}\"; filename*=UTF-8''{2}".format(
        mode, ascii_name, quoted
    )


__all__ = ["DISPOSITION_VALUES", "MEDIA_TYPES", "content_disposition", "download_artifact", "router"]