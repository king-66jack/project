"""DESIGN §7.1/§7.2/§7.3/§7.5/§7.7/§7.8/§7.10: create, query, cancel, stream,
history, manual retry and the read-only translation-failure list.

All state lives in the T-004 Runner (``job.json`` + ``events.jsonl``); this
module only validates input, maps states to the frozen payload and streams
events.  No model code is imported here (DESIGN §1/§4).
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
from pathlib import Path
from typing import Any, AsyncIterator, Dict, Optional, Tuple

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.datastructures import UploadFile

from runner import (
    JobConflict,
    JobNotFound,
    JobState,
    Runner,
    new_job_id,
)
from runner.paths import safe_stem

from .deps import get_runner_service, load_job_state, validate_job_id
from .errors import ApiError
from .storage import (
    discard_file,
    ensure_disk_space,
    ensure_upload_size,
    video_suffix_error,
    write_upload,
)
from .voices import DEFAULT_VOICE_ID, is_known_voice

router = APIRouter(tags=["jobs"])

# SSE tuning: polling interval of the events.jsonl source and the keep-alive
# comment interval.  Both are implementation details (not API fields).
SSE_POLL_SECONDS = 0.4
SSE_HEARTBEAT_SECONDS = 15.0


# --------------------------------------------------------------- create job ---


@router.post("/api/jobs", status_code=202)
async def create_job(
    request: Request, runner: Runner = Depends(get_runner_service)
) -> JSONResponse:
    """§7.1: multipart ``video`` (required) + ``voice_id`` (default Odette)."""
    jobs_root = Path(runner.store.jobs_root)
    declared = _declared_upload_bytes(request)

    # Two body-free checks, in this order, before a single byte is persisted
    # and before any job directory exists:
    #   1. 400 upload_too_large - Lead-fixed 1 GiB upload cap (Content-Length);
    #   2. 507 insufficient_disk - 3x declared + 1 GiB reservation (DESIGN §7.1).
    # write_upload() re-checks the cap against the bytes actually received.
    ensure_upload_size(declared)
    ensure_disk_space(jobs_root, declared)

    try:
        async with request.form() as form:
            video, voice_id = _validate_form(form)
            state = await _persist_upload(runner, video, voice_id, jobs_root)
    except ApiError:
        raise
    except OSError as exc:  # disk full / permission problems while storing
        raise ApiError(
            507, "storage_unavailable", "cannot store the upload: {0}".format(exc)
        ) from exc
    except Exception as exc:  # malformed multipart / stream aborted by client
        raise ApiError(
            400, "invalid_request", "could not read multipart upload: {0}".format(exc)
        ) from exc

    return JSONResponse(
        {"id": state.id, "status": state.status}, status_code=202
    )


def _declared_upload_bytes(request: Request) -> int:
    raw = request.headers.get("content-length")
    if not raw:
        return 0
    try:
        return max(0, int(raw))
    except ValueError:
        return 0


def _validate_form(form: Any) -> Tuple[UploadFile, str]:
    video = form.get("video")
    if video is None:
        raise ApiError(400, "missing_video", "multipart field 'video' is required")
    if not isinstance(video, UploadFile):
        raise ApiError(400, "invalid_video", "multipart field 'video' must be a file")

    reason = video_suffix_error(str(video.filename or ""))
    if reason is not None:
        raise ApiError(400, "invalid_video", reason)

    raw_voice = form.get("voice_id")
    if raw_voice is None:
        voice_id = DEFAULT_VOICE_ID
    elif isinstance(raw_voice, UploadFile):
        raise ApiError(400, "invalid_voice", "multipart field 'voice_id' must be text")
    else:
        voice_id = str(raw_voice).strip() or DEFAULT_VOICE_ID
    if not is_known_voice(voice_id):
        raise ApiError(
            400,
            "invalid_voice",
            "unknown voice_id {0!r}; see GET /api/voices".format(voice_id),
        )
    return video, voice_id


async def _persist_upload(
    runner: Runner, video: UploadFile, voice_id: str, jobs_root: Path
) -> JobState:
    """Write the upload straight into the job's ``input/`` (one copy, no temp dir).

    Uses the frozen T-004 layout (``resource/jobs/{id}/input``) and public store
    API; the job becomes visible/queued only after the file is complete, so a
    failed upload never leaves a runnable job behind.
    """
    job_id = new_job_id()
    try:
        paths = runner.store.paths(job_id).ensure()
    except (OSError, ValueError) as exc:
        raise ApiError(
            507, "storage_unavailable", "cannot create the job directory: {0}".format(exc)
        ) from exc

    stem = safe_stem(str(video.filename or "source"))
    tmp_path = paths.input / ".{0}.upload.tmp".format(stem)
    target = paths.input / "{0}.mp4".format(stem)
    try:
        written = await write_upload(video, tmp_path, jobs_root)
        if written <= 0:
            raise ApiError(400, "invalid_video", "uploaded video is empty")
        os.replace(tmp_path, target)
        state = runner.store.create(job_id, voice_id=voice_id)
        runner.submit(job_id)
        return state
    except BaseException:
        discard_file(tmp_path)
        shutil.rmtree(paths.root, ignore_errors=True)
        raise


# ------------------------------------------------------------- list history ---


@router.get("/api/jobs")
async def list_jobs(runner: Runner = Depends(get_runner_service)) -> JSONResponse:
    """§7.7: every job as a §7.2 payload, newest (highest id) first.

    Source is a ``resource/jobs/`` directory scan (no database); corrupt job
    directories are skipped and logged instead of failing the listing; an
    empty jobs root returns ``{"jobs": []}``.
    """
    states = await asyncio.to_thread(runner.store.list_states)
    return JSONResponse({"jobs": [state.to_payload() for state in states]})


# ---------------------------------------------------------------- query job ---


@router.get("/api/jobs/{job_id}")
async def get_job(
    job_id: str, runner: Runner = Depends(get_runner_service)
) -> JSONResponse:
    """§7.2: exactly the frozen payload (artifacts: path -> url)."""
    state = load_job_state(runner, job_id)
    return JSONResponse(state.to_payload())


# --------------------------------------------------------------- cancel job ---


@router.post("/api/jobs/{job_id}/cancel")
async def cancel_job(
    job_id: str, runner: Runner = Depends(get_runner_service)
) -> JSONResponse:
    """§7.3: write ``cancel.flag``, kill the running tree, return current status."""
    status = await asyncio.to_thread(_cancel_blocking, runner, str(job_id))
    return JSONResponse({"status": status})


def _cancel_blocking(runner: Runner, job_id: str) -> str:
    validate_job_id(job_id)
    try:
        state = runner.cancel(job_id)  # writes work/cancel.flag + emits status
    except JobNotFound as exc:
        raise ApiError(
            404, "job_not_found", "job {0!r} does not exist".format(job_id)
        ) from exc
    except JobConflict as exc:
        raise ApiError(409, "job_not_cancellable", str(exc)) from exc

    # The Runner supervisor also honours the flag; kill immediately so the
    # user-facing cancel does not wait for the next poll.  Guard: never kill a
    # child that belongs to another job (single worker, FIFO).
    if runner.active_job_id == state.id:
        runner.kill_active_child()

    try:
        return runner.status(job_id).status
    except JobNotFound:  # pragma: no cover - job dir removed underneath us
        return state.status


# -------------------------------------------------------------- delete job ---


@router.delete("/api/jobs/{job_id}")
async def delete_job(
    job_id: str, runner: Runner = Depends(get_runner_service)
) -> JSONResponse:
    """§7.7: user-initiated removal; terminal states only, whole directory."""
    await asyncio.to_thread(_delete_blocking, runner, str(job_id))
    return JSONResponse({"id": str(job_id), "deleted": True})


def _delete_blocking(runner: Runner, job_id: str) -> None:
    validate_job_id(job_id)
    try:
        runner.delete(job_id)  # refuses non-terminal, removes resource/jobs/{id}/
    except JobNotFound as exc:
        raise ApiError(
            404, "job_not_found", "job {0!r} does not exist".format(job_id)
        ) from exc
    except JobConflict as exc:
        raise ApiError(409, "job_not_deletable", str(exc)) from exc
    except ValueError as exc:
        # job.json present but unreadable: refuse instead of guessing terminality.
        raise ApiError(
            409,
            "job_not_deletable",
            "job {0!r} state is unreadable, refusing delete: {1}".format(job_id, exc),
        ) from exc
    except OSError as exc:  # locked file / permission problem during removal
        raise ApiError(
            507, "storage_unavailable", "cannot remove the job directory: {0}".format(exc)
        ) from exc


# ----------------------------------------------------------------- retry job ---


@router.post("/api/jobs/{job_id}/retry")
async def retry_job(
    job_id: str, runner: Runner = Depends(get_runner_service)
) -> JSONResponse:
    """§7.8: requeue a ``failed``/``cancelled`` job, return the §7.2 payload.

    Resumption is owned by the Runner (``stage_state`` fingerprints skip finished
    stages); this route only validates the id, calls ``Runner.retry`` and maps the
    two frozen errors.  The trigger time is recorded in the appended ``queued``
    event (``seq``/``ts`` of ``events.jsonl``), not added to the payload.
    """
    state = await asyncio.to_thread(_retry_blocking, runner, str(job_id))
    return JSONResponse(state.to_payload())


def _retry_blocking(runner: Runner, job_id: str) -> JobState:
    """State check + enqueue happen inside ``Runner.retry`` (single lock)."""
    validate_job_id(job_id)
    try:
        return runner.retry(job_id)  # resets stage/percent/error, clears cancel.flag
    except JobNotFound as exc:
        raise ApiError(
            404, "job_not_found", "job {0!r} does not exist".format(job_id)
        ) from exc
    except JobConflict as exc:
        raise ApiError(409, "job_not_retryable", str(exc)) from exc


# ------------------------------------------------------- translation failures ---

# DESIGN §7.10 (T-061): read-only view of the translate stage's failures.json.
# Frozen shape; nothing here is ever added to the §7.2 payload.
FAILURES_SCHEMA_VERSION = 1
FAILURES_STATUSES = ("completed_partial", "systemic")
# Job statuses that own the list: ``completed_partial``/``failed`` are the two
# outcomes §7.10 documents for ``failures.json``.  Anything else (queued /
# running / cancelling / cancelled / succeeded) gets the neutral shape, so a
# list that is still being rewritten can never masquerade as an outcome.
FAILURES_LIST_STATUSES = ("completed_partial", "failed")


def _empty_failures() -> Dict[str, Any]:
    """DESIGN §7.10 empty shape: a missing/broken list is not an error."""
    return {
        "schema_version": FAILURES_SCHEMA_VERSION,
        "status": "none",
        "failed_unit_count": 0,
        "units": [],
        "video": None,
        "generated_at": None,
    }


@router.get("/api/jobs/{job_id}/failures")
async def job_failures(
    job_id: str, runner: Runner = Depends(get_runner_service)
) -> JSONResponse:
    """§7.10: unit-level translation failures of one job (read-only).

    Three shapes, all **200**: ``status="none"`` (no/unreadable failures.json, or
    a job that is not ``completed_partial``/``failed`` yet), ``"completed_partial"``
    (published fallbacks) and ``"systemic"`` (whole-job failure).  A missing job
    is the only error: 404 ``job_not_found``.
    """
    payload = await asyncio.to_thread(_failures_blocking, runner, str(job_id))
    return JSONResponse(payload)


def _failures_blocking(runner: Runner, job_id: str) -> Dict[str, Any]:
    """Read ``work/.../translate/failures.json`` inside the job directory only.

    ``load_job_state`` validates the id and maps a missing job to 404 before any
    path is resolved, so the endpoint can never read outside ``resource/jobs``.
    The *job* status decides whether the list may be surfaced: the pipeline
    rewrites ``failures.json`` after every failed unit, so a ``queued``/
    ``running`` job (or a job that was cancelled mid-translate) can carry a
    half-written list whose own ``status`` field already says
    ``completed_partial``.  Reporting that as the job's outcome would turn a
    cancelled run into a "partly finished" one.
    """
    state = load_job_state(runner, job_id)  # 404 job_not_found
    paths = runner.store.paths(job_id)
    data = _read_failures_json(_failures_json_path(paths.work))
    if data is None:
        return _empty_failures()
    if state.status not in FAILURES_LIST_STATUSES:
        # not the run that owns the list: neutral "in progress / none" shape.
        return _empty_failures()

    raw_units = data.get("units")
    units = (
        [item for item in raw_units if isinstance(item, dict)]
        if isinstance(raw_units, list)
        else []
    )
    status = str(data.get("status") or "")
    if status not in FAILURES_STATUSES:
        # Unknown/missing status: the list itself decides between the two legal
        # non-empty shapes; an empty list is the "none" shape.
        status = "completed_partial" if units else "none"
    raw_count = data.get("failed_unit_count")
    count = len(units) if raw_count is None else _coerce_count(raw_count)
    if status == "none":
        count = 0
    return {
        "schema_version": _coerce_count(
            data.get("schema_version"), FAILURES_SCHEMA_VERSION
        ),
        "status": status,
        "failed_unit_count": count,
        "units": units,  # passed through verbatim (§7.10)
        "video": _optional_text(data.get("video")),
        "generated_at": _optional_text(data.get("generated_at")),
    }


def _failures_json_path(work: Path) -> Optional[Path]:
    """Newest ``<stage>/refine/<stem>/translate/failures.json`` of this job."""
    try:
        candidates = [
            item
            for item in Path(work).glob("*/refine/*/translate/failures.json")
            if item.is_file()
        ]
    except OSError:  # pragma: no cover - unreadable work tree
        return None
    if not candidates:
        return None
    try:
        return max(candidates, key=lambda item: item.stat().st_mtime)
    except OSError:  # pragma: no cover - vanished between glob and stat
        return candidates[0]


def _read_failures_json(path: Optional[Path]) -> Optional[Dict[str, Any]]:
    """Parse failures.json defensively; ``None`` means "use the empty shape"."""
    if path is None:
        return None
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _coerce_count(value: Any, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


def _optional_text(value: Any) -> Optional[str]:
    return None if value is None else str(value)


# ---------------------------------------------------------------- SSE events ---


@router.get("/api/jobs/{job_id}/events")
async def job_events(
    request: Request,
    job_id: str,
    runner: Runner = Depends(get_runner_service),
) -> StreamingResponse:
    """§7.5: ``id: {seq}`` + ``data: {same JSON as GET /api/jobs/{id}}``."""
    load_job_state(runner, job_id)  # 404 before the stream starts
    after_seq = _last_event_id(request)
    return StreamingResponse(
        _event_stream(runner, job_id, after_seq),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


async def _event_stream(
    runner: Runner, job_id: str, after_seq: int
) -> AsyncIterator[str]:
    """Replay **every** recorded event, then follow live; end at a terminal state.

    T-067 / DESIGN §7.5: the old loop returned on the first terminal payload it
    replayed, so a retried job (old ``failed`` event, then ``queued`` onward)
    ended the stream at the *stale* failure and the browser never saw the new
    run.  Replay therefore runs to the newest recorded event; only the job's
    current state decides whether the stream ends.  ``events.jsonl`` stays
    append-only and each frame keeps the §7.5 ``id: {seq}``/identical payload
    shape.
    """
    store = runner.store
    last_seq = max(0, int(after_seq))
    last_output = time.monotonic()
    last_status: Optional[str] = None
    while True:
        for event in store.events(job_id, after_seq=last_seq):
            seq = int(event.get("seq") or (last_seq + 1))
            payload = event.get("payload")
            if seq <= last_seq or not isinstance(payload, dict):
                continue
            last_seq = seq
            last_output = time.monotonic()
            last_status = payload.get("status")
            yield _sse_frame(seq, payload)

        try:
            state = store.load(job_id)
        except (KeyError, ValueError, OSError):
            return
        if state.is_terminal:
            if last_status != state.status:
                # Terminal state that never reached events.jsonl (e.g. crash
                # between the atomic job.json replace and the event append)
                # still gets one final frame.
                last_seq += 1
                yield _sse_frame(last_seq, state.to_payload())
            return

        if time.monotonic() - last_output >= SSE_HEARTBEAT_SECONDS:
            last_output = time.monotonic()
            yield ": keep-alive\n\n"
        await asyncio.sleep(SSE_POLL_SECONDS)


def _sse_frame(seq: int, payload: Dict[str, Any]) -> str:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
    return "id: {0}\ndata: {1}\n\n".format(int(seq), data)


def _last_event_id(request: Request) -> int:
    """Standard SSE reconnection header (``Last-Event-ID``), 0 when absent."""
    raw: Optional[str] = request.headers.get("last-event-id")
    if not raw:
        return 0
    try:
        return max(0, int(str(raw).strip()))
    except ValueError:
        return 0


__all__ = [
    "cancel_job",
    "create_job",
    "delete_job",
    "get_job",
    "job_events",
    "job_failures",
    "list_jobs",
    "retry_job",
    "router",
]