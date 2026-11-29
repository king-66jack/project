"""Upload plumbing: size cap (400), disk pre-check (507) and streaming write.

Upload size cap (Lead decision): a single upload may not exceed 1 GiB
(``1073741824`` bytes).  It is enforced twice so a missing or lying
``Content-Length`` cannot slip through:

1. ``ensure_upload_size`` - declared body pre-check, before the multipart body
   is parsed and before any job directory exists;
2. ``write_upload`` - accumulates the bytes actually received and aborts as soon
   as the cap is crossed (the partial file and job directory are removed).

Both raise ``ApiError(400, "upload_too_large", ...)``: DESIGN §7 freezes the
semantic error statuses to 400/404/409/507, so the cap reuses 400 with its own
``code`` instead of introducing an unfrozen 413 (see the task report).

DESIGN §7.1: "先在保存文件前检查可用磁盘，不足返回 507，不创建可执行任务".
The space required is derived from the request itself:

    required_free = declared_upload_bytes * UPLOAD_SPACE_FACTOR + DISK_RESERVE

``UPLOAD_SPACE_FACTOR = 3`` covers the upload plus per-job intermediates and
final deliverables; ``DISK_RESERVE_BYTES`` keeps the rest of the machine usable.
Both are env-tunable and reported as an implementation assumption (not a frozen
contract value).
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Optional

from fastapi import UploadFile

from .errors import ApiError

CHUNK_SIZE = 1024 * 1024  # 1 MiB streaming chunks

# ASR batch entry (and therefore T-004's Runner.create_job) accepts .mp4 only.
VIDEO_SUFFIXES = (".mp4",)


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return int(default)
    try:
        return int(float(str(raw).strip()))
    except ValueError:
        return int(default)


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return float(default)
    try:
        return float(str(raw).strip())
    except ValueError:
        return float(default)


DISK_RESERVE_BYTES = _env_int("STUDYHACK_DISK_RESERVE_BYTES", 1 << 30)  # 1 GiB
UPLOAD_SPACE_FACTOR = _env_float("STUDYHACK_UPLOAD_SPACE_FACTOR", 3.0)

# Lead decision: hard server-side upload cap, 1 GiB = 1024^3 bytes.  Env-tunable
# so verification can lower it; raising it is a contract decision, not a knob
# users are meant to touch.
MAX_UPLOAD_BYTES = _env_int("STUDYHACK_MAX_UPLOAD_BYTES", 1 << 30)

# Multipart framing (boundaries, part headers, the voice_id field) adds a few
# hundred bytes on top of the file, so the early pre-check tolerates this much
# extra request body; the streaming counter is authoritative for the file size.
MULTIPART_OVERHEAD_BYTES = _env_int("STUDYHACK_UPLOAD_OVERHEAD_BYTES", 64 * 1024)

UPLOAD_TOO_LARGE_CODE = "upload_too_large"


def max_request_bytes() -> int:
    """Largest accepted ``Content-Length`` (cap plus multipart overhead)."""
    return max(0, int(MAX_UPLOAD_BYTES)) + max(0, int(MULTIPART_OVERHEAD_BYTES))


def _too_large(received_bytes: int) -> ApiError:
    limit = max(0, int(MAX_UPLOAD_BYTES))
    hint = " (1 GiB)" if limit == (1 << 30) else ""
    return ApiError(
        400,
        UPLOAD_TOO_LARGE_CODE,
        "uploaded video is too large: {0} bytes received, the limit is {1} "
        "bytes{2}".format(max(0, int(received_bytes or 0)), limit, hint),
    )


def ensure_upload_size(declared_bytes: int = 0) -> None:
    """400 ``upload_too_large`` when the declared body already exceeds the cap.

    Runs before the multipart body is parsed, so an oversized request never
    creates a job directory nor writes a byte.
    """
    declared = max(0, int(declared_bytes or 0))
    if declared > max_request_bytes():
        raise _too_large(declared)


def existing_ancestor(path: Path) -> Path:
    """Nearest existing directory so disk usage works before jobs/ exists."""
    candidate = Path(path)
    while not candidate.exists() and candidate != candidate.parent:
        candidate = candidate.parent
    return candidate


def free_bytes(path: Path) -> int:
    return int(shutil.disk_usage(str(existing_ancestor(Path(path)))).free)


def required_free_bytes(incoming_bytes: int = 0) -> int:
    incoming = max(0, int(incoming_bytes or 0))
    return int(incoming * UPLOAD_SPACE_FACTOR) + int(DISK_RESERVE_BYTES)


def ensure_disk_space(target: Path, incoming_bytes: int = 0) -> None:
    """Raise 507 when accepting ``incoming_bytes`` would leave too little room."""
    required = required_free_bytes(incoming_bytes)
    available = free_bytes(target)
    if available < required:
        raise ApiError(
            507,
            "insufficient_disk",
            "not enough free disk space for this upload: {0} bytes available, "
            "{1} bytes required ({2} byte upload)".format(
                available, required, max(0, int(incoming_bytes or 0))
            ),
        )


async def write_upload(upload: UploadFile, tmp_path: Path, disk_root: Path) -> int:
    """Stream the multipart file to ``tmp_path``.

    400 ``upload_too_large`` as soon as the bytes actually received cross
    ``MAX_UPLOAD_BYTES`` (a missing or understated ``Content-Length`` cannot
    bypass the cap); 507 if the disk fills up.  The partial file is always
    removed on failure, and the caller removes the job directory.
    """
    tmp_path = Path(tmp_path)
    tmp_path.parent.mkdir(parents=True, exist_ok=True)
    limit = max(0, int(MAX_UPLOAD_BYTES))
    total = 0
    try:
        with open(tmp_path, "wb") as handle:
            while True:
                chunk = await upload.read(CHUNK_SIZE)
                if not chunk:
                    break
                next_total = total + len(chunk)
                if next_total > limit:
                    raise _too_large(next_total)
                if free_bytes(disk_root) - len(chunk) < int(DISK_RESERVE_BYTES):
                    raise ApiError(
                        507,
                        "insufficient_disk",
                        "disk filled up while receiving the upload; "
                        "at least {0} bytes must stay free".format(int(DISK_RESERVE_BYTES)),
                    )
                handle.write(chunk)
                total = next_total
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        discard_file(tmp_path)
        raise
    return total


def discard_file(path: Optional[Path]) -> None:
    if path is None:
        return
    try:
        Path(path).unlink()
    except OSError:
        pass


def video_suffix_error(filename: str) -> Optional[str]:
    """``None`` when acceptable, else the human-readable reason (-> 400)."""
    name = str(filename or "").strip()
    if not name:
        return "uploaded video must have a filename"
    suffix = Path(name).suffix.lower()
    if suffix not in VIDEO_SUFFIXES:
        return "unsupported video type {0!r}; only {1} is accepted".format(
            suffix or "(none)", ", ".join(VIDEO_SUFFIXES)
        )
    return None


__all__ = [
    "CHUNK_SIZE",
    "DISK_RESERVE_BYTES",
    "MAX_UPLOAD_BYTES",
    "MULTIPART_OVERHEAD_BYTES",
    "UPLOAD_SPACE_FACTOR",
    "UPLOAD_TOO_LARGE_CODE",
    "VIDEO_SUFFIXES",
    "discard_file",
    "ensure_disk_space",
    "ensure_upload_size",
    "existing_ancestor",
    "free_bytes",
    "max_request_bytes",
    "required_free_bytes",
    "video_suffix_error",
    "write_upload",
]