"""DESIGN §7.1/§7.2/§7.3/§7.5/§7.7/§7.8: create, query, cancel, stream, history
and manual retry.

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
    TERMINAL_STATUSES,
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
    """Replay ``after_seq``+ events, then follow ``events.jsonl`` until terminal."""
    store = runner.store
    last_seq = max(0, int(after_seq))
    last_output = time.monotonic()
    while True:
        for event in store.events(job_id, after_seq=last_seq):
            seq = int(event.get("seq") or (last_seq + 1))
            payload = event.get("payload")
            if seq <= last_seq or not isinstance(payload, dict):
                continue
            last_seq = seq
            last_output = time.monotonic()
            yield _sse_frame(seq, payload)
            if payload.get("status") in TERMINAL_STATUSES:
                return

        # Terminal state that never reached events.jsonl (e.g. crash between the
        # atomic job.json replace and the event append) still gets one final frame.
        try:
            state = store.load(job_id)
        except (KeyError, ValueError, OSError):
            return
        if state.is_terminal:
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
    "list_jobs",
    "retry_job",
    "router",
]