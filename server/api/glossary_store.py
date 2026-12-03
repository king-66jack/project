"""Course glossary storage (T-057, DESIGN §7.9 / SPEC §5).

Owns the ``{glossary_root}/{course}/glossary.json`` layout:

    glossary.json   {course, source_repo, source_commit, terms:[...]} - the exact
                    shape the pipeline consumes (``pipeline.nlp_a.resolve_glossary``
                    + ``glossary_engine.schema.validate_glossary``)
    _meta.json      {"kind": "imported", "imported_at": ..., "skipped": n} -
                    only written by an API import; absence means "builtin"
                    (shipped with the installer and never overwritten)

Roots mirror ``voice_store.voices_root()``: an explicit ``STUDYHACK_GLOSSARY_ROOT``
wins (development override + tests), otherwise ``<project root>/glossary`` -
``<repo>/glossary`` in a source tree and ``<install dir>/resources/glossary``
when the sidecar hands over ``STUDYHACK_PROJECT_ROOT=resources`` (same rule the
pipeline's ``config.GLOSSARY_DIR`` uses).  The course mapping follows the same
project root (``pipeline/asr/courses.yaml``), with ``STUDYHACK_COURSES_PATH`` as
the development/test override.

No model code is imported here (DESIGN §1/§4).
"""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from runner.store import atomic_write_bytes, atomic_write_json

REPO_ROOT = Path(__file__).resolve().parents[2]
GLOSSARY_ROOT_ENV = "STUDYHACK_GLOSSARY_ROOT"
COURSES_PATH_ENV = "STUDYHACK_COURSES_PATH"

MAX_GLOSSARY_BYTES = 5 * 1024 * 1024  # 5 MiB = 5242880 (frozen, SPEC §5)
COURSE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,31}$")
GLOSSARY_FILENAME = "glossary.json"
META_FILENAME = "_meta.json"

KIND_BUILTIN = "builtin"
KIND_IMPORTED = "imported"

# Defaults for the tolerant import path (SPEC §5, frozen values).
TERM_DEFAULTS = {
    "type": "term",
    "tier": "C",
    "source": "user",
    "definition": "",
}
TERM_TIERS = ("A", "B", "C")
TERM_POLICIES = ("keep", "translate")
DIFFICULTY_POLICY_TRANSLATE = "translate"
DIFFICULTY_POLICY_KEEP = "keep"

_STREAM_CHUNK = 1024 * 1024  # 1 MiB, like api/storage.py


class GlossaryTooLarge(Exception):
    """Actual bytes crossed the 5 MiB cap (-> 400 glossary_invalid)."""

    def __init__(self, received: int):
        super().__init__("glossary file too large: {0} bytes received".format(received))
        self.received = int(received)


class GlossaryInvalid(Exception):
    """The uploaded table cannot be imported (-> 400 glossary_invalid)."""


# ---------------------------------------------------------------------- roots ---


def _project_root() -> Optional[Path]:
    """``STUDYHACK_PROJECT_ROOT`` (install sidecar) when it names a directory."""
    raw = (os.environ.get("STUDYHACK_PROJECT_ROOT") or "").strip()
    if not raw:
        return None
    candidate = Path(raw).expanduser()
    return candidate if candidate.is_dir() else None


def glossary_root() -> Path:
    """``<project root>/glossary`` or the ``STUDYHACK_GLOSSARY_ROOT`` override."""
    raw = (os.environ.get(GLOSSARY_ROOT_ENV) or "").strip()
    if raw:
        return Path(raw).expanduser()
    return (_project_root() or REPO_ROOT) / "glossary"


def courses_path() -> Path:
    """``<project root>/pipeline/asr/courses.yaml`` (``STUDYHACK_COURSES_PATH``)."""
    raw = (os.environ.get(COURSES_PATH_ENV) or "").strip()
    if raw:
        return Path(raw).expanduser()
    return (_project_root() or REPO_ROOT) / "pipeline" / "asr" / "courses.yaml"


def is_valid_course(course: str) -> bool:
    return bool(COURSE_ID_RE.match(str(course or "")))


def course_dir(course: str, root: Optional[Path] = None) -> Path:
    return (glossary_root() if root is None else Path(root)) / str(course)


def _utc_stamp(moment: Optional[float] = None) -> str:
    when = (
        datetime.now(timezone.utc)
        if moment is None
        else datetime.fromtimestamp(float(moment), timezone.utc)
    )
    return when.isoformat(timespec="seconds").replace("+00:00", "Z")


# ------------------------------------------------------------------- integers ---


def read_meta(directory: Path) -> Dict[str, Any]:
    try:
        data = json.loads((Path(directory) / META_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def read_glossary_table(path: Path) -> Optional[Dict[str, Any]]:
    """Parsed ``glossary.json`` or ``None`` when missing/unreadable/not a mapping."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def term_count_of(table: Optional[Dict[str, Any]]) -> int:
    terms = (table or {}).get("terms")
    return len(terms) if isinstance(terms, list) else 0


def glossaries_in(course: str, root: Optional[Path] = None) -> bool:
    return (course_dir(course, root) / GLOSSARY_FILENAME).is_file()


def describe_glossaries(root: Optional[Path] = None) -> List[Dict[str, Any]]:
    """``[{course, term_count, videos, updated_at, kind}]`` for every stored table.

    Only directories that actually carry a table are listed (mirroring the voice
    catalogue: the list reflects real assets).  A corrupt table still appears
    with ``term_count: 0`` so a user can delete it instead of being stuck.
    """
    base = glossary_root() if root is None else Path(root)
    mapping = read_course_videos()
    entries: List[Dict[str, Any]] = []
    if not base.is_dir():
        return entries
    for child in sorted(base.iterdir(), key=lambda item: item.name.lower()):
        if not child.is_dir() or not is_valid_course(child.name):
            continue
        table_path = child / GLOSSARY_FILENAME
        if not table_path.is_file():
            continue  # staging leftovers / foreign files are never listed
        table = read_glossary_table(table_path)
        try:
            mtime = table_path.stat().st_mtime
        except OSError:
            mtime = None
        meta = read_meta(child)
        kind = KIND_IMPORTED if str(meta.get("kind") or "") == KIND_IMPORTED else KIND_BUILTIN
        entries.append(
            {
                "course": child.name,
                "term_count": term_count_of(table),
                "videos": list(mapping.get(child.name, [])),
                "updated_at": _utc_stamp(mtime) if mtime is not None else None,
                "kind": kind,
            }
        )
    return entries


# ---------------------------------------------------------------- tolerance ---


def _text(value: Any, default: str) -> str:
    return value if isinstance(value, str) else default


def normalize_term(entry: Any) -> Optional[Dict[str, Any]]:
    """One raw entry -> the frozen 8-field term dict, or ``None`` when invalid.

    Only ``term`` is mandatory (non-empty string).  Everything else falls back to
    the SPEC §5 defaults, so a hand-written table never has to be complete.
    Wrongly typed optional fields are coerced rather than rejecting the row; a
    row without a usable ``term`` is the only thing dropped.
    """
    if not isinstance(entry, dict):
        return None
    term = entry.get("term")
    if not isinstance(term, str) or not term.strip():
        return None

    raw_aliases = entry.get("aliases")
    if isinstance(raw_aliases, list):
        aliases = [item for item in raw_aliases if isinstance(item, str)]
    elif isinstance(raw_aliases, str) and raw_aliases.strip():
        aliases = [raw_aliases]
    elif raw_aliases in (None, ""):
        aliases = []
    else:
        return None  # a number/object here is a broken row, not a missing field

    zh = _text(entry.get("zh"), "")
    tier = _text(entry.get("tier"), TERM_DEFAULTS["tier"]).strip()
    if tier not in TERM_TIERS:
        tier = TERM_DEFAULTS["tier"]
    policy = _text(entry.get("policy"), "").strip()
    if policy not in TERM_POLICIES:
        policy = DIFFICULTY_POLICY_TRANSLATE if zh.strip() else DIFFICULTY_POLICY_KEEP

    row: Dict[str, Any] = {
        "term": term,
        "aliases": aliases,
        "type": _text(entry.get("type"), TERM_DEFAULTS["type"]).strip() or TERM_DEFAULTS["type"],
        "source": _text(entry.get("source"), TERM_DEFAULTS["source"]).strip()
        or TERM_DEFAULTS["source"],
        "tier": tier,
        "definition": _text(entry.get("definition"), TERM_DEFAULTS["definition"]),
        "zh": zh,
        "policy": policy,
    }
    return row


def normalize_table(
    payload: Any, course: str
) -> Tuple[List[Dict[str, Any]], int, Dict[str, Any]]:
    """Whole upload -> ``(terms, skipped, header)``; raises when nothing survives."""
    if isinstance(payload, dict):
        header = payload
        terms = payload.get("terms")
    elif isinstance(payload, list):
        header, terms = {}, payload
    else:
        raise GlossaryInvalid(
            "the uploaded JSON must be an object with a 'terms' list, got {0}".format(
                type(payload).__name__
            )
        )
    if not isinstance(terms, list):
        raise GlossaryInvalid("'terms' must be a list, got {0}".format(type(terms).__name__))

    normalized: List[Dict[str, Any]] = []
    skipped = 0
    for entry in terms:
        row = normalize_term(entry)
        if row is None:
            skipped += 1
            continue
        normalized.append(row)
    if not normalized:
        raise GlossaryInvalid(
            "no usable term found in the upload ({0} entr{1} rejected)".format(
                len(terms), "y" if len(terms) == 1 else "ies"
            )
        )

    table = {
        "course": str(course),
        "source_repo": _text(header.get("source_repo"), "user"),
        "source_commit": _text(header.get("source_commit"), ""),
        "terms": normalized,
    }
    return normalized, skipped, table


# ------------------------------------------------------------------ streaming ---


async def stream_glossary_upload(upload: Any, tmp_path: Path, root: Path) -> int:
    """Stream the multipart ``file`` part to ``tmp_path`` under the 5 MiB cap.

    The cap is enforced against the bytes actually received, so a missing or
    understated ``Content-Length`` cannot bypass it (same pattern as
    ``api/storage.write_upload``).  ``OSError`` means the disk filled up (-> 507).
    """
    tmp_path = Path(tmp_path)
    tmp_path.parent.mkdir(parents=True, exist_ok=True)
    from .storage import DISK_RESERVE_BYTES, free_bytes  # local import: no cycle

    total = 0
    try:
        with open(tmp_path, "wb") as handle:
            while True:
                chunk = await upload.read(_STREAM_CHUNK)
                if not chunk:
                    break
                next_total = total + len(chunk)
                if next_total > MAX_GLOSSARY_BYTES:
                    raise GlossaryTooLarge(next_total)
                if free_bytes(root) - len(chunk) < int(DISK_RESERVE_BYTES):
                    raise OSError(
                        "disk filled up while receiving the glossary file; "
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


def discard_file(path: Optional[Path]) -> None:
    if path is None:
        return
    try:
        Path(path).unlink()
    except OSError:
        pass


def temp_upload_path(root: Path) -> Path:
    return Path(root) / ".incoming-{0}.json".format(uuid.uuid4().hex[:8])


def decode_upload(path: Path) -> Any:
    """Parse the received bytes; UTF-8 (BOM tolerated) only, else ``GlossaryInvalid``."""
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise GlossaryInvalid("cannot read the uploaded file: {0}".format(exc)) from exc
    if not raw.strip():
        raise GlossaryInvalid("the uploaded file is empty")
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except UnicodeDecodeError as exc:
        raise GlossaryInvalid("the uploaded file is not UTF-8 JSON: {0}".format(exc)) from exc
    except ValueError as exc:
        raise GlossaryInvalid("the uploaded file is not valid JSON: {0}".format(exc)) from exc


# --------------------------------------------------------------- persistence ---


def save_table(
    course: str, table: Dict[str, Any], skipped: int, root: Optional[Path] = None
) -> Path:
    """Atomically write ``{course}/glossary.json`` plus the ``imported`` marker."""
    directory = course_dir(course, root)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / GLOSSARY_FILENAME
    atomic_write_json(target, table)
    atomic_write_json(
        directory / META_FILENAME,
        {"kind": KIND_IMPORTED, "imported_at": _utc_stamp(), "skipped": int(skipped)},
    )
    return target


def delete_table(course: str, root: Optional[Path] = None) -> bool:
    """Remove ``{course}/`` entirely; ``False`` when the table does not exist."""
    import shutil

    directory = course_dir(course, root)
    if not (directory / GLOSSARY_FILENAME).is_file():
        return False
    shutil.rmtree(directory)
    return True


# ------------------------------------------------------------- course mapping ---


def read_course_videos(path: Optional[Path] = None) -> Dict[str, List[str]]:
    """``{course: [video stems]}`` from ``courses.yaml``; ``{}`` when unreadable."""
    import yaml  # declared server dependency (pyproject: pyyaml)

    target = courses_path() if path is None else Path(path)
    try:
        data = yaml.safe_load(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    courses = data.get("courses") if isinstance(data, dict) else None
    if not isinstance(courses, dict):
        return {}
    mapping: Dict[str, List[str]] = {}
    for name, config in courses.items():
        videos = config.get("videos") if isinstance(config, dict) else None
        if isinstance(videos, list):
            mapping[str(name)] = [str(item) for item in videos if str(item).strip()]
    return mapping


def _flow_list(items: List[str]) -> str:
    return "[{0}]".format(", ".join(items))


def update_course_videos(
    course: str, videos: List[str], path: Optional[Path] = None
) -> bool:
    """Write ``videos`` for ``course`` back into ``courses.yaml`` (line edit).

    Keeps every other course, the ``domain`` value and the surrounding comments:
    the file is edited line by line (no re-serialization) and only the
    ``videos:`` line of the target course is replaced.  A missing course block is
    appended with only a ``videos`` key (``domain`` stays absent, which the
    pipeline reports as its documented "missing domain" warning).
    Returns ``False`` when the file is missing or the edit cannot be validated.
    """
    import yaml  # declared server dependency (pyproject: pyyaml)

    target = courses_path() if path is None else Path(path)
    try:
        original = target.read_text(encoding="utf-8")
    except OSError:
        return False
    newline = "\r\n" if "\r\n" in original else "\n"
    lines = original.splitlines()
    value = _flow_list([str(item) for item in videos])

    def indent_of(line: str) -> int:
        return len(line) - len(line.lstrip(" "))

    course_line = next(
        (
            i
            for i, line in enumerate(lines)
            if line.strip()
            and not line.strip().startswith("#")
            and line.strip().split(":")[0] == course
        ),
        None,
    )
    if course_line is None:
        # Append a new course entry at the end of the mapping (2-space indent).
        if lines and lines[-1].strip():
            lines.append("")
        lines.append("  {0}:".format(course))
        lines.append("    videos: {0}".format(value))
        candidate = newline.join(lines) + newline
    else:
        base_indent = indent_of(lines[course_line])
        key_indent = base_indent + 2
        end = len(lines)
        for index in range(course_line + 1, len(lines)):
            stripped = lines[index].strip()
            if not stripped or stripped.startswith("#"):
                continue
            if indent_of(lines[index]) <= base_indent:
                end = index
                break
        videos_line = None
        for index in range(course_line + 1, end):
            stripped = lines[index].strip()
            if stripped.split(":")[0].strip() == "videos" and ":" in stripped:
                videos_line = index
                break

        if videos_line is None:
            lines.insert(course_line + 1, " " * key_indent + "videos: " + value)
        else:
            line = lines[videos_line]
            comment = ""
            hash_at = line.find("  #")
            if hash_at < 0:
                hash_at = line.find("#")
            if hash_at > 0:
                comment = line[hash_at:]
            prefix = line[: len(line) - len(line.lstrip(" "))]
            lines[videos_line] = "{0}videos: {1}{2}".format(
                prefix, value, ("  " + comment.strip()) if comment else ""
            )
            # Drop any block-style "- item" lines that belonged to this key.
            following = videos_line + 1
            while following < len(lines):
                stripped = lines[following].strip()
                if not stripped.startswith("- ") or indent_of(lines[following]) <= key_indent:
                    break
                del lines[following]
        candidate = newline.join(lines) + newline

    try:
        parsed = yaml.safe_load(candidate)
    except ValueError:
        return False
    courses = parsed.get("courses") if isinstance(parsed, dict) else None
    config = courses.get(course) if isinstance(courses, dict) else None
    if not isinstance(config, dict):
        return False
    if [str(item) for item in (config.get("videos") or [])] != [
        str(item) for item in videos
    ]:
        return False
    atomic_write_bytes(target, candidate.encode("utf-8"))
    return True


def parse_videos_field(raw: str) -> List[str]:
    """Comma/whitespace separated stems -> list, keeping order, dropping blanks."""
    parts = re.split(r"[,\s]+", str(raw or "").strip())
    return [part for part in parts if part]


__all__ = [
    "COURSES_PATH_ENV",
    "COURSE_ID_RE",
    "GLOSSARY_FILENAME",
    "GLOSSARY_ROOT_ENV",
    "GlossaryInvalid",
    "GlossaryTooLarge",
    "KIND_BUILTIN",
    "KIND_IMPORTED",
    "MAX_GLOSSARY_BYTES",
    "META_FILENAME",
    "course_dir",
    "courses_path",
    "decode_upload",
    "delete_table",
    "describe_glossaries",
    "discard_file",
    "glossaries_in",
    "glossary_root",
    "is_valid_course",
    "normalize_table",
    "normalize_term",
    "parse_videos_field",
    "read_course_videos",
    "read_glossary_table",
    "read_meta",
    "save_table",
    "stream_glossary_upload",
    "temp_upload_path",
    "term_count_of",
    "update_course_videos",
]
