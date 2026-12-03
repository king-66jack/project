"""DESIGN §7.9 course glossary API (T-057), modelled on the §7.4 voice routes.

Routes (Lead-frozen shape):

    GET    /api/glossaries              {glossaries:[{course,term_count,videos,
                                          updated_at,kind}]}
    POST   /api/glossaries/{course}     multipart file(.json<=5MiB)+videos?
                                        -> 201 {course,term_count,skipped,kind:"imported"}
    DELETE /api/glossaries/{course}     -> 200 {course,deleted:true}
                                        missing 404 glossary_not_found

Error statuses stay inside the frozen 201/400/404/507 set: an invalid course
name, extension, size, JSON body or an all-rejected table is 400
``glossary_invalid`` (message carries the reason), a short disk is 507.  A
glossary is an optional read-only resource consumed at job start, so DELETE
never checks job ownership (DESIGN §7.9).

No model code is imported (DESIGN §1/§4).
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.datastructures import UploadFile

from . import glossary_store
from .errors import ApiError
from .storage import MULTIPART_OVERHEAD_BYTES, ensure_disk_space

GLOSSARY_INVALID_CODE = "glossary_invalid"
GLOSSARY_NOT_FOUND_CODE = "glossary_not_found"
# Extra request body allowed for the multipart framing and the optional
# ``videos`` field; the streaming counter stays authoritative for the file.
REQUEST_OVERHEAD_BYTES = MULTIPART_OVERHEAD_BYTES

router = APIRouter(tags=["glossaries"])


def _invalid(reason: str) -> ApiError:
    return ApiError(400, GLOSSARY_INVALID_CODE, reason)


def _require_course(course: str) -> str:
    value = str(course or "")
    if not glossary_store.is_valid_course(value):
        raise _invalid(
            "invalid course id {0!r}: it must match ^[a-z0-9][a-z0-9_]{{0,31}}$".format(value)
        )
    return value


def _declared_upload_bytes(request: Request) -> int:
    raw = request.headers.get("content-length")
    if not raw:
        return 0
    try:
        return max(0, int(raw))
    except ValueError:
        return 0


# ------------------------------------------------------------ list glossaries ---


@router.get("/api/glossaries")
async def list_glossaries() -> JSONResponse:
    return JSONResponse({"glossaries": glossary_store.describe_glossaries()})


# --------------------------------------------------------------- import table ---


@router.post("/api/glossaries/{course}", status_code=201)
async def upload_glossary(course: str, request: Request) -> JSONResponse:
    """§7.9 POST: multipart ``file`` (+ optional ``videos``) -> 201 imported item.

    Order: course id -> declared size -> disk pre-check (507) -> extension ->
    streamed size -> JSON parse -> tolerant per-entry normalization.  Nothing is
    written under the glossary root before the whole table has been accepted;
    the table (``save_table``) is written before the ``courses.yaml`` mapping so
    a mapping failure (507) never leaves the mapping pointing at a course whose
    glossary table was never stored.
    """
    target_course = _require_course(course)
    root = glossary_store.glossary_root()
    declared = _declared_upload_bytes(request)
    if declared > glossary_store.MAX_GLOSSARY_BYTES + REQUEST_OVERHEAD_BYTES:
        raise _too_large(declared)
    ensure_disk_space(root, min(declared, glossary_store.MAX_GLOSSARY_BYTES))

    tmp: Optional[Any] = None
    try:
        async with request.form() as form:
            upload, videos_raw = _validate_form(form)
            tmp = glossary_store.temp_upload_path(root)
            written = await glossary_store.stream_glossary_upload(upload, tmp, root)
            if written <= 0:
                raise _invalid("the uploaded glossary file is empty")
            terms, skipped, table = glossary_store.normalize_table(
                glossary_store.decode_upload(tmp), target_course
            )
    except ApiError:
        raise
    except glossary_store.GlossaryTooLarge as exc:
        raise _too_large(exc.received) from exc
    except glossary_store.GlossaryInvalid as exc:
        raise _invalid(str(exc)) from exc
    except OSError as exc:  # disk full / permission problems while storing
        raise ApiError(
            507, "insufficient_disk", "cannot store the glossary upload: {0}".format(exc)
        ) from exc
    except Exception as exc:  # malformed multipart / stream aborted by client
        raise _invalid("could not read the glossary upload: {0}".format(exc)) from exc
    finally:
        glossary_store.discard_file(tmp)

    try:
        glossary_store.save_table(target_course, table, skipped, root)
    except OSError as exc:
        raise ApiError(
            507, "insufficient_disk", "cannot store the glossary upload: {0}".format(exc)
        ) from exc

    if videos_raw is not None:
        videos = glossary_store.parse_videos_field(videos_raw)
        if videos:
            try:
                updated = glossary_store.update_course_videos(target_course, videos)
            except OSError as exc:
                raise ApiError(
                    507,
                    "insufficient_disk",
                    "cannot update the course mapping: {0}".format(exc),
                ) from exc
            if not updated:
                raise _invalid(
                    "cannot write the 'videos' list back to courses.yaml "
                    "({0}); the glossary table was imported but the mapping "
                    "was not updated".format(glossary_store.courses_path())
                )

    return JSONResponse(
        {
            "course": target_course,
            "term_count": len(terms),
            "skipped": int(skipped),
            "kind": glossary_store.KIND_IMPORTED,
        },
        status_code=201,
    )


def _too_large(received: int) -> ApiError:
    return _invalid(
        "glossary file is too large: {0} bytes received, the limit is {1} bytes "
        "(5 MiB)".format(max(0, int(received or 0)), glossary_store.MAX_GLOSSARY_BYTES)
    )


def _validate_form(form: Any) -> "tuple[UploadFile, Optional[str]]":
    upload = form.get("file")
    if upload is None:
        raise _invalid("multipart field 'file' is required")
    if not isinstance(upload, UploadFile):
        raise _invalid("multipart field 'file' must be a file")
    filename = str(upload.filename or "").strip()
    if not filename:
        raise _invalid("the uploaded glossary file must have a filename")
    suffix = filename[filename.rfind(".") :].lower() if "." in filename else ""
    if suffix != ".json":
        raise _invalid(
            "unsupported glossary file type {0!r}; only .json is accepted".format(
                suffix or "(none)"
            )
        )

    raw_videos = form.get("videos")
    if isinstance(raw_videos, UploadFile):
        raise _invalid("multipart field 'videos' must be text")
    videos = str(raw_videos) if raw_videos is not None else None
    return upload, videos


# ------------------------------------------------------------- delete table ---


@router.delete("/api/glossaries/{course}")
async def delete_glossary(course: str) -> JSONResponse:
    """§7.9 DELETE: remove ``glossary/{course}/``; no job-occupancy check."""
    target_course = str(course or "")
    if not glossary_store.is_valid_course(target_course):
        raise _not_found(target_course)
    try:
        removed = glossary_store.delete_table(target_course)
    except OSError as exc:
        raise ApiError(
            507,
            "insufficient_disk",
            "cannot remove the glossary {0!r}: {1}".format(target_course, exc),
        ) from exc
    if not removed:
        raise _not_found(target_course)
    return JSONResponse({"course": target_course, "deleted": True})


def _not_found(course: str) -> ApiError:
    return ApiError(
        404,
        GLOSSARY_NOT_FOUND_CODE,
        "glossary {0!r} does not exist".format(str(course or "")),
    )


__all__ = [
    "GLOSSARY_INVALID_CODE",
    "GLOSSARY_NOT_FOUND_CODE",
    "delete_glossary",
    "list_glossaries",
    "router",
    "upload_glossary",
]
