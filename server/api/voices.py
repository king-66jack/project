"""DESIGN §7.4 voice catalogue + management API (T-013).

The builtin catalogue is derived from the actual voice assets
(``server/tts/voice_*`` containing ``prompt.wav``), so a newly added voice
asset becomes selectable without touching this file.  Uploaded zero-shot
voices live under ``resource/voices/{voice_id}/`` (see :mod:`api.voice_store`)
and are merged into ``GET /api/voices`` with ``kind: "uploaded"``, ordered by
creation time after all builtin entries.

Routes (DESIGN §7.4, Lead-frozen):

    GET    /api/voices            {default_voice_id, voices:[{id,name,default,kind}]}
    POST   /api/voices            multipart audio(.wav<=20MiB,3-30s)+text(<=500)+name(<=40)
                                  -> 201 {id,name,default:false,kind:"uploaded"}
    DELETE /api/voices/{id}       uploaded only -> 200 {id,deleted:true}
                                  builtin 409 voice_not_deletable / missing 404
                                  voice_not_found / in use 409 voice_in_use

No model code is imported (DESIGN §1/§4).
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from starlette.datastructures import UploadFile

from runner import Status

from . import voice_store
from .deps import get_runner_service
from .errors import ApiError
from .storage import MULTIPART_OVERHEAD_BYTES, ensure_disk_space

DEFAULT_VOICE_ID = "voice_odette"
DEFAULT_VOICE_NAME = "Odette"

SERVER_DIR = Path(__file__).resolve().parents[1]
TTS_DIR = SERVER_DIR / "tts"
VOICE_DIR_ENV = "STUDYHACK_TTS_DIR"

_VOICE_DIR = re.compile(r"^voice_([0-9A-Za-z][0-9A-Za-z_]*)$")
_PROMPT_FILES = ("prompt.wav", "prompt.lab")

# Multipart parts other than the audio file (name/text fields, boundaries)
# add a little body size on top of the wav; the streaming counter stays
# authoritative for the audio itself.
VOICE_REQUEST_OVERHEAD_BYTES = MULTIPART_OVERHEAD_BYTES

# A voice referenced by any of these statuses cannot be deleted (the running
# pipeline still needs its prompt.wav); terminal jobs never block deletion.
VOICE_IN_USE_STATUSES = frozenset(
    {Status.QUEUED.value, Status.RUNNING.value, Status.CANCELLING.value}
)

router = APIRouter(tags=["voices"])


def tts_dir() -> Path:
    raw = (os.environ.get(VOICE_DIR_ENV) or "").strip()
    return Path(raw).expanduser() if raw else TTS_DIR


def _display_name(slug: str, voice_id: str) -> str:
    if voice_id == DEFAULT_VOICE_ID:
        return DEFAULT_VOICE_NAME
    words = [part for part in slug.replace("_", " ").split() if part]
    return " ".join(word[:1].upper() + word[1:] for word in words) or slug


def builtin_voices() -> List[Dict[str, object]]:
    """Builtin catalogue entries ``{id, name, default, kind:"builtin"}``."""
    entries: List[Dict[str, object]] = []
    root = tts_dir()
    if root.is_dir():
        for child in sorted(root.iterdir(), key=lambda item: item.name.lower()):
            match = _VOICE_DIR.match(child.name)
            if not match or not child.is_dir():
                continue
            if not any((child / name).is_file() for name in _PROMPT_FILES):
                continue
            entries.append(
                {
                    "id": child.name,
                    "name": _display_name(match.group(1), child.name),
                    "default": child.name == DEFAULT_VOICE_ID,
                    "kind": "builtin",
                }
            )
    if not any(str(item["id"]) == DEFAULT_VOICE_ID for item in entries):
        # The frozen default must always be offered, even before assets exist.
        entries.insert(
            0,
            {"id": DEFAULT_VOICE_ID, "name": DEFAULT_VOICE_NAME, "default": True, "kind": "builtin"},
        )
    entries.sort(key=lambda item: (not bool(item["default"]), str(item["id"]).lower()))
    return entries


def builtin_voice_ids() -> Set[str]:
    return {str(item["id"]) for item in builtin_voices()}


def uploaded_voice_entries() -> List[Dict[str, object]]:
    """Uploaded entries, creation order, frozen item shape with kind."""
    return [
        {
            "id": str(item["id"]),
            "name": str(item["name"]),
            "default": False,
            "kind": "uploaded",
        }
        for item in voice_store.list_uploaded_voices()
    ]


def discover_voices() -> List[Dict[str, object]]:
    """Merged catalogue: builtin first, then uploaded in creation order."""
    entries: List[Dict[str, object]] = list(builtin_voices())
    entries.extend(uploaded_voice_entries())
    return entries


def voice_ids() -> Set[str]:
    return {str(item["id"]) for item in discover_voices()}


def is_known_voice(voice_id: str) -> bool:
    return str(voice_id) in voice_ids()


# --------------------------------------------------------------- list voices ---


@router.get("/api/voices")
async def list_voices() -> JSONResponse:
    return JSONResponse(
        {
            "default_voice_id": DEFAULT_VOICE_ID,
            "voices": discover_voices(),
        }
    )


# ------------------------------------------------------------- create voice ---


@router.post("/api/voices", status_code=201)
async def create_voice(request: Request) -> JSONResponse:
    """§7.4 POST: multipart ``audio`` + ``text`` + ``name`` -> 201 uploaded item.

    Checks run cheapest-first and nothing touches ``resource/voices/`` before
    the audio has passed the size and duration validation:

      1. 400 ``voice_too_large`` - declared Content-Length already over cap
         (re-checked against the bytes actually received while streaming);
      2. 507 ``insufficient_disk`` - pre-save disk pre-check (DESIGN §7.1);
      3. 400 field validation (audio/.wav, name 1-40, text non-empty <=500);
      4. 400 ``voice_too_large`` / ``invalid_audio`` - actual size, duration;
      5. 409 ``voice_exists`` - duplicate display name or id collisions;
      6. atomic materialization (staging dir + os.replace).
    """
    root = voice_store.voices_root()
    declared = _declared_upload_bytes(request)
    if declared > voice_store.MAX_VOICE_WAV_BYTES + VOICE_REQUEST_OVERHEAD_BYTES:
        raise _too_large(declared)
    ensure_disk_space(root, min(declared, voice_store.MAX_VOICE_WAV_BYTES))

    try:
        async with request.form() as form:
            audio, name, text = _validate_voice_form(form)
            tmp = root / ".incoming-{0}.wav".format(uuid.uuid4().hex[:8])
            try:
                written = await voice_store.stream_voice_audio(audio, tmp, root)
                if written <= 0:
                    raise ApiError(400, "invalid_audio", "uploaded voice audio is empty")
                item = await asyncio.to_thread(_finalize_voice, root, name, text, tmp)
            finally:
                voice_store.discard_file(tmp)
    except ApiError:
        raise
    except voice_store.VoiceTooLarge as exc:
        raise _too_large(exc.received) from exc
    except OSError as exc:  # disk full / permission problems while storing
        raise ApiError(
            507, "insufficient_disk", "cannot store the voice upload: {0}".format(exc)
        ) from exc
    except Exception as exc:  # malformed multipart / stream aborted by client
        raise ApiError(
            400, "invalid_request", "could not read the voice upload: {0}".format(exc)
        ) from exc

    return JSONResponse(item, status_code=201)


def _too_large(received: int) -> ApiError:
    return ApiError(
        400,
        "voice_too_large",
        "voice audio is too large: {0} bytes received, the limit is {1} bytes (20 MiB)".format(
            max(0, int(received or 0)), voice_store.MAX_VOICE_WAV_BYTES
        ),
    )


def _declared_upload_bytes(request: Request) -> int:
    raw = request.headers.get("content-length")
    if not raw:
        return 0
    try:
        return max(0, int(raw))
    except ValueError:
        return 0


def _validate_voice_form(form: Any) -> Tuple[UploadFile, str, str]:
    audio = form.get("audio")
    if audio is None:
        raise ApiError(400, "missing_audio", "multipart field 'audio' is required")
    if not isinstance(audio, UploadFile):
        raise ApiError(400, "invalid_audio", "multipart field 'audio' must be a file")
    reason = voice_store.wav_suffix_error(str(audio.filename or ""))
    if reason is not None:
        raise ApiError(400, "invalid_audio", reason)

    raw_name = form.get("name")
    if isinstance(raw_name, UploadFile):
        raise ApiError(400, "invalid_name", "multipart field 'name' must be text")
    name = str(raw_name or "").strip()
    if not name or len(name) > voice_store.VOICE_NAME_MAX_CHARS:
        raise ApiError(
            400,
            "invalid_name",
            "voice name must be 1-{0} characters".format(voice_store.VOICE_NAME_MAX_CHARS),
        )

    raw_text = form.get("text")
    if raw_text is None or isinstance(raw_text, UploadFile):
        raise ApiError(400, "missing_text", "multipart field 'text' is required")
    text = str(raw_text)
    if not text.strip():
        raise ApiError(400, "missing_text", "reference text must not be empty")
    if len(text) > voice_store.VOICE_TEXT_MAX_CHARS:
        raise ApiError(
            400,
            "invalid_text",
            "reference text must be at most {0} characters".format(
                voice_store.VOICE_TEXT_MAX_CHARS
            ),
        )
    return audio, name, text


def _finalize_voice(
    root: Path, name: str, text: str, tmp_wav: Path
) -> Dict[str, object]:
    """Blocking tail of POST: duration validation, id, atomic save. 400/409."""
    try:
        seconds = voice_store.wav_duration_seconds(tmp_wav)
    except voice_store.VoiceAudioError as exc:
        raise ApiError(400, "invalid_audio", str(exc)) from exc
    reason = voice_store.duration_error(seconds)
    if reason is not None:
        raise ApiError(400, "invalid_audio", reason)

    # Duplicate display name (builtin or uploaded) -> 409 (DESIGN §7.4).
    taken = {str(item["name"]).casefold() for item in builtin_voices()}
    taken.update(str(item).casefold() for item in voice_store.uploaded_voice_names(root))
    if name.casefold() in taken:
        raise ApiError(
            409, "voice_exists", "a voice named {0!r} already exists".format(name)
        )

    builtin_ids = builtin_voice_ids()
    voice_id = ""
    for _ in range(voice_store._ID_COLLISION_TRIES):
        candidate = voice_store.generate_voice_id(name)
        if candidate in builtin_ids or (root / candidate).exists():
            continue
        voice_id = candidate
        break
    if not voice_id:
        raise ApiError(
            409,
            "voice_exists",
            "could not derive a free voice id for name {0!r}; try another name".format(name),
        )

    try:
        voice_store.materialize_voice(voice_id, name, text, tmp_wav, root)
    except OSError as exc:
        raise ApiError(
            507, "insufficient_disk", "cannot store the voice upload: {0}".format(exc)
        ) from exc
    return {"id": voice_id, "name": name, "default": False, "kind": "uploaded"}


# ------------------------------------------------------------- delete voice ---


@router.delete("/api/voices/{voice_id}")
async def delete_voice(
    voice_id: str, runner: Any = Depends(get_runner_service)
) -> JSONResponse:
    """§7.4 DELETE: only uploaded voices; builtin 409, missing 404, in-use 409."""
    target_id = str(voice_id or "")
    if not voice_store.is_valid_voice_id(target_id):
        raise ApiError(
            404, "voice_not_found", "voice {0!r} does not exist".format(target_id)
        )
    if target_id in builtin_voice_ids():
        raise ApiError(
            409,
            "voice_not_deletable",
            "voice {0!r} is builtin and cannot be deleted".format(target_id),
        )
    root = voice_store.voices_root()
    target_dir = root / target_id
    if not (target_dir / "voice.json").is_file():
        raise ApiError(
            404, "voice_not_found", "voice {0!r} does not exist".format(target_id)
        )

    blocker = await asyncio.to_thread(_find_in_use_job, runner, target_id)
    if blocker is not None:
        raise ApiError(
            409,
            "voice_in_use",
            "voice {0!r} is used by job {1!r} ({2}); delete the job or wait for it "
            "to finish first".format(target_id, blocker[0], blocker[1]),
        )

    try:
        shutil.rmtree(target_dir)
    except OSError as exc:
        raise ApiError(
            507, "insufficient_disk", "cannot remove voice {0!r}: {1}".format(target_id, exc)
        ) from exc
    return JSONResponse({"id": target_id, "deleted": True})


def _find_in_use_job(runner: Any, voice_id: str) -> Optional[Tuple[str, str]]:
    """First queued/running/cancelling job referencing ``voice_id``, if any."""
    try:
        job_ids = runner.store.list_job_ids()
    except OSError:
        return None
    for job_id in job_ids:
        try:
            state = runner.store.load(job_id)
        except (KeyError, ValueError, OSError):
            continue
        if str(state.voice_id) == voice_id and str(state.status) in VOICE_IN_USE_STATUSES:
            return (str(job_id), str(state.status))
    return None


__all__ = [
    "DEFAULT_VOICE_ID",
    "DEFAULT_VOICE_NAME",
    "builtin_voice_ids",
    "builtin_voices",
    "create_voice",
    "delete_voice",
    "discover_voices",
    "is_known_voice",
    "list_voices",
    "router",
    "tts_dir",
    "voice_ids",
    "voices_root",
]
