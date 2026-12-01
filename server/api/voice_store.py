"""Uploaded zero-shot voice storage (T-013, DESIGN §3 / §7.4).

Owns the ``resource/voices/{voice_id}/`` layout on disk:

    prompt.wav   reference audio, converted to 16 kHz mono PCM16 when ffmpeg
                 is available (the original bytes are kept as a fallback so a
                 machine without ffmpeg never loses an otherwise valid upload)
    prompt.lab   the reference text, exactly as submitted
    voice.json   {schema_version: 1, id, name, kind: "uploaded", prompt_text,
                 created_at}  (DESIGN §3 "at least" set)

No model code is imported here (DESIGN §1/§4): duration checks use the
stdlib ``wave`` reader (ffprobe subprocess fallback) and the conversion is a
plain CPU ffmpeg subprocess, mirroring how ``pipeline/stage0_survey.py``
resolves its ffmpeg binary (``shutil.which`` + the known build path).

Atomicity: the three files are written into a hidden staging directory and the
directory is moved into place with ``os.replace``; a crash can never expose a
half-written voice directory, and any failure removes the staging directory.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import uuid
import wave
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from runner.store import atomic_write_json

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_VOICES_ROOT = REPO_ROOT / "resource" / "voices"
VOICES_ROOT_ENV = "STUDYHACK_VOICES_ROOT"

# Lead-frozen upload limits (DESIGN §7.4 / SPEC §5).
MAX_VOICE_WAV_BYTES = 20 * 1024 * 1024  # 20 MiB = 20971520
VOICE_MIN_SECONDS = 3.0
VOICE_MAX_SECONDS = 30.0
VOICE_TEXT_MAX_CHARS = 500
VOICE_NAME_MAX_CHARS = 40
VOICE_SCHEMA_VERSION = 1

# Same shape as the builtin catalogue id pattern (api/voices.py _VOICE_DIR):
# the generated ids must sort/scan identically on both sides.
VOICE_ID_RE = re.compile(r"^voice_[0-9A-Za-z][0-9A-Za-z_]*$")

# id = voice_<slug>_<4 hex>; the slug separator must be "_" because the id
# pattern only allows [0-9A-Za-z_] (same shape as the builtin catalogue ids).
_SLUG_KEEP = re.compile(r"[^0-9a-z]+")
_SLUG_LIMIT = 24
_GENERIC_SLUG = "custom"
_ID_COLLISION_TRIES = 8

# ffmpeg/ffprobe resolution, mirroring pipeline/stage0_survey.py: PATH first,
# then the known local build.  Env override for tests/verification.
FFMPEG_FALLBACK = Path(r"D:\ffmpeg-8.0.1-essentials_build\bin\ffmpeg.exe")
FFPROBE_FALLBACK = Path(r"D:\ffmpeg-8.0.1-essentials_build\bin\ffprobe.exe")
TOOL_ENV = "STUDYHACK_FFMPEG_BIN"

_STREAM_CHUNK = 1024 * 1024  # 1 MiB, like api/storage.py


class VoiceAudioError(Exception):
    """The uploaded file is not a parseable WAV (-> 400 invalid_audio)."""


def voices_root() -> Path:
    """``resource/voices`` or an isolated root via ``STUDYHACK_VOICES_ROOT``."""
    raw = (os.environ.get(VOICES_ROOT_ENV) or "").strip()
    return Path(raw).expanduser() if raw else DEFAULT_VOICES_ROOT


def _utc_now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


# ------------------------------------------------------------------ identity ---


def safe_slug(name: str) -> str:
    slug = _SLUG_KEEP.sub("_", str(name or "").lower()).strip("_")
    slug = slug[:_SLUG_LIMIT].strip("_")
    return slug or _GENERIC_SLUG


def generate_voice_id(name: str) -> str:
    return "voice_{0}_{1}".format(safe_slug(name), uuid.uuid4().hex[:4])


def is_valid_voice_id(voice_id: str) -> bool:
    return bool(VOICE_ID_RE.match(str(voice_id or "")))


# --------------------------------------------------------------------- tools ---


def _find_tool(name: str, fallback: Path) -> Optional[Path]:
    raw = (os.environ.get(TOOL_ENV) or "").strip()
    if raw:
        candidate = Path(raw).expanduser()
        return candidate if candidate.is_file() else None
    found = shutil.which(name)
    if found:
        return Path(found)
    return fallback if fallback.is_file() else None


def _tool_env() -> Dict[str, str]:
    """Keep the desktop HTTP credential out of FFmpeg/ffprobe children."""
    env = dict(os.environ)
    env.pop("STUDYHACK_DESKTOP_TOKEN", None)
    return env


def ffprobe_path() -> Optional[Path]:
    return _find_tool("ffprobe", FFPROBE_FALLBACK)


def ffmpeg_path() -> Optional[Path]:
    return _find_tool("ffmpeg", FFMPEG_FALLBACK)


# ---------------------------------------------------------------- validation ---


def wav_suffix_error(filename: str) -> Optional[str]:
    name = str(filename or "").strip()
    if not name:
        return "uploaded voice audio must have a filename"
    if Path(name).suffix.lower() != ".wav":
        return (
            "unsupported voice audio type {0!r}; only .wav is accepted".format(
                Path(name).suffix.lower() or "(none)"
            )
        )
    return None


def _wave_duration(path: Path) -> float:
    with wave.open(str(path), "rb") as handle:
        frame_rate = handle.getframerate()
        frames = handle.getnframes()
        if frame_rate <= 0 or frames < 0:
            raise ValueError("bad frame rate {0} / frame count {1}".format(frame_rate, frames))
        return float(frames) / float(frame_rate)


def _ffprobe_duration(path: Path) -> float:
    tool = ffprobe_path()
    if tool is None:
        raise VoiceAudioError("cannot parse the uploaded audio (no wav reader, no ffprobe)")
    try:
        result = subprocess.run(
            [str(tool), "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(path)],
            capture_output=True, text=True, timeout=15, check=False, env=_tool_env(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise VoiceAudioError("cannot parse the uploaded audio: {0}".format(exc)) from exc
    if result.returncode != 0:
        raise VoiceAudioError("cannot parse the uploaded audio (ffprobe exit {0})".format(
            result.returncode
        ))
    try:
        seconds = float(str(result.stdout).strip())
    except ValueError as exc:
        raise VoiceAudioError("cannot parse the uploaded audio duration") from exc
    if seconds != seconds or seconds in (float("inf"), float("-inf")) or seconds < 0:
        raise VoiceAudioError("invalid audio duration reported for the upload")
    return seconds


def wav_duration_seconds(path: Path) -> float:
    """Duration of a WAV file: stdlib ``wave`` first, ffprobe as fallback."""
    path = Path(path)
    try:
        return _wave_duration(path)
    except (wave.Error, EOFError, ValueError, OSError):
        return _ffprobe_duration(path)


def duration_error(seconds: float) -> Optional[str]:
    if seconds < VOICE_MIN_SECONDS or seconds > VOICE_MAX_SECONDS:
        return "reference audio duration must be {0}-{1} seconds, got {2:.2f}s".format(
            int(VOICE_MIN_SECONDS), int(VOICE_MAX_SECONDS), float(seconds)
        )
    return None


# ------------------------------------------------------------------ streaming ---


async def stream_voice_audio(upload: Any, tmp_path: Path, root: Path) -> int:
    """Stream the multipart ``audio`` part to ``tmp_path`` under the 20 MiB cap.

    The cap is enforced against the bytes actually received, so a missing or
    understated ``Content-Length`` cannot bypass it (same double-check pattern
    as api/storage.py for video uploads).  507 if the disk fills up.
    """
    tmp_path = Path(tmp_path)
    tmp_path.parent.mkdir(parents=True, exist_ok=True)
    from .storage import DISK_RESERVE_BYTES, free_bytes  # local import: no cycle at import time

    total = 0
    try:
        with open(tmp_path, "wb") as handle:
            while True:
                chunk = await upload.read(_STREAM_CHUNK)
                if not chunk:
                    break
                next_total = total + len(chunk)
                if next_total > MAX_VOICE_WAV_BYTES:
                    raise VoiceTooLarge(next_total)
                if free_bytes(root) - len(chunk) < int(DISK_RESERVE_BYTES):
                    raise OSError(
                        "disk filled up while receiving the voice audio; "
                        "at least {0} bytes must stay free".format(int(DISK_RESERVE_BYTES))
                    )
                handle.write(chunk)
                total = next_total
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        discard_file(tmp_path)
        raise
    return total


class VoiceTooLarge(Exception):
    """Actual bytes crossed the 20 MiB cap (-> 400 voice_too_large)."""

    def __init__(self, received: int):
        super().__init__("voice audio too large: {0} bytes received".format(received))
        self.received = int(received)


def discard_file(path: Optional[Path]) -> None:
    if path is None:
        return
    try:
        Path(path).unlink()
    except OSError:
        pass


# --------------------------------------------------------------- conversion ---


def convert_prompt_wav(source: Path, target: Path) -> bool:
    """16 kHz mono PCM16 via a plain CPU ffmpeg subprocess; False on failure.

    The caller decides the fallback (keep the original bytes); no model code
    is ever imported here.
    """
    tool = ffmpeg_path()
    if tool is None:
        return False
    try:
        result = subprocess.run(
            [str(tool), "-y", "-hide_banner", "-loglevel", "error", "-i", str(source),
             "-vn", "-ac", "1", "-ar", "16000", "-acodec", "pcm_s16le", str(target)],
            capture_output=True, text=True, timeout=120, check=False, env=_tool_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and Path(target).is_file() and Path(target).stat().st_size > 0


# --------------------------------------------------------------- persistence ---


def read_voice_meta(voice_dir: Path) -> Optional[Dict[str, Any]]:
    path = Path(voice_dir) / "voice.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def list_uploaded_voices(root: Optional[Path] = None) -> List[Dict[str, str]]:
    """``[{id, name, created_at}]`` sorted by creation order.

    A voice directory with a corrupt ``voice.json`` still shows up (name falls
    back to the id-derived display name) so it can be deleted through the API
    instead of being silently orphaned.
    """
    base = voices_root() if root is None else Path(root)
    entries: List[Dict[str, str]] = []
    if not base.is_dir():
        return entries
    for child in base.iterdir():
        if not VOICE_ID_RE.match(child.name) or not child.is_dir():
            continue
        if not (child / "voice.json").is_file():
            continue  # staging leftovers / foreign files are never listed
        meta = read_voice_meta(child) or {}
        name = str(meta.get("name") or "").strip() or child.name
        created = str(meta.get("created_at") or "").strip()
        entries.append({"id": child.name, "name": name, "created_at": created})
    entries.sort(key=lambda item: (item["created_at"], item["id"]))
    return entries


def uploaded_voice_names(root: Optional[Path] = None) -> List[str]:
    return [str(item["name"]) for item in list_uploaded_voices(root)]


def materialize_voice(
    voice_id: str, name: str, prompt_text: str, source_wav: Path, root: Optional[Path] = None
) -> Path:
    """Atomically create ``{root}/{voice_id}/`` with the three frozen files.

    Everything is written into a hidden staging directory first; the directory
    only becomes visible under its final name via ``os.replace``.  Any failure
    removes the staging directory, so no half-written voice ever exists.
    """
    base = voices_root() if root is None else Path(root)
    base.mkdir(parents=True, exist_ok=True)
    staging = base / ".{0}.{1}.staging".format(voice_id, uuid.uuid4().hex[:8])
    final = base / str(voice_id)
    staging.mkdir(parents=True)
    try:
        prompt_wav = staging / "prompt.wav"
        if not convert_prompt_wav(source_wav, prompt_wav):
            shutil.copyfile(source_wav, prompt_wav)
        (staging / "prompt.lab").write_bytes(str(prompt_text).encode("utf-8"))
        atomic_write_json(
            staging / "voice.json",
            {
                "schema_version": VOICE_SCHEMA_VERSION,
                "id": str(voice_id),
                "name": str(name),
                "kind": "uploaded",
                "prompt_text": str(prompt_text),
                "created_at": _utc_now(),
            },
        )
        os.replace(staging, final)
        return final
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


__all__ = [
    "DEFAULT_VOICES_ROOT",
    "MAX_VOICE_WAV_BYTES",
    "TOOL_ENV",
    "VOICE_ID_RE",
    "VOICE_MAX_SECONDS",
    "VOICE_MIN_SECONDS",
    "VOICE_NAME_MAX_CHARS",
    "VOICE_SCHEMA_VERSION",
    "VOICE_TEXT_MAX_CHARS",
    "VOICES_ROOT_ENV",
    "VoiceAudioError",
    "VoiceTooLarge",
    "convert_prompt_wav",
    "discard_file",
    "duration_error",
    "generate_voice_id",
    "is_valid_voice_id",
    "list_uploaded_voices",
    "materialize_voice",
    "read_voice_meta",
    "safe_slug",
    "stream_voice_audio",
    "uploaded_voice_names",
    "voices_root",
    "wav_duration_seconds",
    "wav_suffix_error",
]
