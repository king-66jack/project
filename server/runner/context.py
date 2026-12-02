"""Per-job execution context: paths, venv interpreters, derived stage config.

The Runner never imports pipeline/model code; it only builds command lines for
the two venvs (DESIGN §1/§4).  Upstream stages take their numeric parameters
from ``pipeline/config.yaml`` -- the Runner derives a *per-job* copy of that file
inside ``work/`` so no stage is ever pointed at another job's data and
``pipeline/`` stays read-only.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .models import JobState
from .paths import JobPaths
from .store import atomic_write_json

try:  # backend venv dependency (server/pyproject.toml: pyyaml)
    import yaml
except ImportError:  # pragma: no cover - reported by the Runner preflight
    yaml = None  # type: ignore[assignment]

VENV_RELATIVE = {
    "asr": ("server", "asr", ".venv"),
    "tts": ("server", "tts", ".venv"),
}

# Same env override as api.voice_store (tests/verification isolation).
VOICES_ROOT_ENV = "STUDYHACK_VOICES_ROOT"
PROJECT_ROOT_ENV = "STUDYHACK_PROJECT_ROOT"

# T-036 frozen contract 1: installed layout is
# ``<runtime_root>/{asr,tts}/Scripts/python.exe`` where ``<runtime_root>`` is
# ``STUDYHACK_RUNTIME_ROOT`` or ``%APPDATA%\studyHack\runtime``.  The source
# tree venvs are only a developer fallback.
RUNTIME_ROOT_ENV = "STUDYHACK_RUNTIME_ROOT"
# T-036 frozen contract 2: single authoritative model root for the stages.
MODELS_DIR_ENV = "STUDYHACK_MODELS_DIR"

# Subdirectories every stage expects under the effective model root (T-036).
MODEL_SUBDIRS = (
    ("asr", "Qwen3-ASR-1.7B-hf"),
    ("aligner", "Qwen3-ForcedAligner-0.6B-hf"),
    ("tts", "Fun-CosyVoice3-0.5B-2512"),
)


class VoiceResolutionError(RuntimeError):
    """Uploaded voice assets vanished/corrupted; the job must fail loudly.

    DESIGN §7.4: a job whose voice cannot be resolved is an explicit job
    error -- never a silent fallback to the default builtin voice.
    """


def voices_root(repo_root: Path) -> Path:
    """``resource/voices`` or an isolated root via ``STUDYHACK_VOICES_ROOT``.

    ``STUDYHACK_PROJECT_ROOT`` adapts source/venv paths only.  Uploaded voice
    data therefore stays at the backend project's existing library unless the
    data-specific override is explicitly supplied.
    """
    raw = (os.environ.get(VOICES_ROOT_ENV) or "").strip()
    if raw:
        return Path(raw).expanduser()
    if (os.environ.get(PROJECT_ROOT_ENV) or "").strip():
        return Path(__file__).resolve().parents[2] / "resource" / "voices"
    return Path(repo_root) / "resource" / "voices"


def default_runtime_root() -> Path:
    """``STUDYHACK_RUNTIME_ROOT`` else ``%APPDATA%\\studyHack\\runtime``.

    Same semantics as ``runtime_bootstrap.default_runtime_root()`` (T-035
    frozen contract 4); kept as an equivalent local implementation so the
    Runner package never imports the bootstrap module's side effects.
    """
    configured = (os.environ.get(RUNTIME_ROOT_ENV) or "").strip()
    if configured:
        return Path(configured).expanduser()
    appdata = (os.environ.get("APPDATA") or "").strip()
    if appdata:
        return Path(appdata) / "studyHack" / "runtime"
    return Path.home() / "studyHack" / "runtime"


def _python_in(base: Path) -> Path:
    for candidate in (base / "Scripts" / "python.exe", base / "bin" / "python"):
        if candidate.is_file():
            return candidate
    # Report the install target even when missing so preflight names the path.
    return base / "Scripts" / "python.exe"


def runtime_venv_python(runtime_root: Path, name: str) -> Path:
    """``<runtime_root>/{asr|tts}/Scripts/python.exe`` (``bin/python`` on POSIX)."""
    return _python_in(Path(runtime_root) / name)


def dev_venv_python(repo_root: Path, name: str) -> Path:
    """Source-tree fallback: ``<repo_root>/server/{asr|tts}/.venv``."""
    return _python_in(Path(repo_root).joinpath(*VENV_RELATIVE[name]))


def resolve_venv_python(
    repo_root: Path, name: str, runtime_root: Optional[Path] = None
) -> tuple[Path, str]:
    """Resolve an interpreter as ``(path, source)`` with source runtime|dev|missing.

    Order is frozen (T-036 contract 1): installed runtime first, developer
    source tree second, otherwise ``missing`` -- never a builtin/system python.
    Existence alone decides (no import probe: a 5G venv probe is too slow).
    """
    root = Path(runtime_root) if runtime_root is not None else default_runtime_root()
    candidate = runtime_venv_python(root, name)
    if candidate.is_file():
        return candidate, "runtime"
    candidate = dev_venv_python(repo_root, name)
    if candidate.is_file():
        return candidate, "dev"
    # Nothing installed: keep the installed-layout target, preflight refuses.
    return runtime_venv_python(root, name), "missing"


def resolve_models_dir(repo_root: Path, models_dir: Optional[Path] = None) -> tuple[Path, str]:
    """Resolve the model root as ``(path, source)`` with source env|dev.

    ``STUDYHACK_MODELS_DIR`` is authoritative when non-empty (frozen contract
    2); it is never second-guessed back to ``<repo_root>/models``.
    """
    if models_dir is not None:
        return Path(models_dir).expanduser(), "env"
    raw = (os.environ.get(MODELS_DIR_ENV) or "").strip()
    if raw:
        return Path(raw).expanduser(), "env"
    return Path(repo_root) / "models", "dev"


def venv_python(repo_root: Path, name: str, runtime_root: Optional[Path] = None) -> Path:
    """Resolve ``server/{asr,tts}/.venv`` or the installed runtime interpreter."""
    return resolve_venv_python(repo_root, name, runtime_root)[0]


@dataclass
class RunnerSettings:
    repo_root: Path
    jobs_root: Path
    base_config: Path
    asr_python: Path
    tts_python: Path
    media_python: Path
    voice_map: Dict[str, str] = field(default_factory=dict)
    runtime_root: Optional[Path] = None
    models_dir: Optional[Path] = None
    # T-036: runtime|dev|missing, reported by preflight and app startup logs.
    asr_source: str = "missing"
    tts_source: str = "missing"
    media_source: str = "missing"
    models_dir_source: str = "dev"

    @classmethod
    def default(
        cls,
        repo_root: Optional[Path] = None,
        *,
        runtime_root: Optional[Path] = None,
        models_dir: Optional[Path] = None,
    ) -> "RunnerSettings":
        root = Path(repo_root) if repo_root else Path(__file__).resolve().parents[2]
        resolved_runtime = (
            Path(runtime_root).expanduser()
            if runtime_root is not None
            else default_runtime_root()
        )
        asr_python, asr_source = resolve_venv_python(root, "asr", resolved_runtime)
        tts_python, tts_source = resolve_venv_python(root, "tts", resolved_runtime)
        resolved_models, models_source = resolve_models_dir(root, models_dir)
        return cls(
            repo_root=root,
            jobs_root=root / "resource" / "jobs",
            base_config=root / "pipeline" / "config.yaml",
            asr_python=asr_python,
            tts_python=tts_python,
            # Compress/Render are pure CPU ffmpeg stages (DESIGN §4): the ASR
            # venv provides a Python 3.12 + ffmpeg-capable runtime without CUDA.
            media_python=asr_python,
            voice_map={
                "voice_odette": "odette",
                "odette": "odette",
                "voice_default": "default",
                "default": "default",
            },
            runtime_root=resolved_runtime,
            models_dir=resolved_models,
            asr_source=asr_source,
            tts_source=tts_source,
            media_source=asr_source,
            models_dir_source=models_source,
        )

    def effective_models_dir(self) -> Path:
        """Model root used by the stages (env override or ``<repo_root>/models``)."""
        if self.models_dir is not None:
            return Path(self.models_dir)
        return Path(self.repo_root) / "models"

    def interpreter_sources(self) -> Dict[str, str]:
        media = self.media_source or self.asr_source
        return {"asr": self.asr_source, "tts": self.tts_source, "media": media}

    def python_for(self, venv: str) -> Path:
        if venv == "asr":
            return self.asr_python
        if venv == "tts":
            return self.tts_python
        if venv == "media":
            return self.media_python
        raise ValueError("unknown venv key: {0!r}".format(venv))


@dataclass
class JobContext:
    """Everything a stage command needs, derived from frozen job state."""

    settings: RunnerSettings
    paths: JobPaths
    state: JobState
    video: Path
    stem: str

    @property
    def repo_root(self) -> Path:
        return self.settings.repo_root

    @property
    def settings_config(self) -> Path:
        return self.settings.base_config

    @property
    def stage_config(self) -> Path:
        return self.paths.work / "config.yaml"

    def stage_dir(self, stage: str) -> Path:
        directory = self.paths.stage_dir(stage)
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def python_for(self, venv: str) -> Path:
        return self.settings.python_for(venv)

    def voice_arg(self) -> str:
        return self.settings.voice_map.get(self.state.voice_id, "odette")

    def uploaded_voice_prompt(self) -> Optional[Path]:
        """Zero-shot prompt wav for an uploaded voice; ``None`` for builtin.

        ``voice_id`` was validated against the merged catalogue when the job
        was created (api.jobs -> voices.is_known_voice), so an id outside the
        frozen builtin ``voice_map`` can only be an uploaded voice living in
        ``resource/voices/{id}/`` (DESIGN §7.4).  If that directory was
        removed/corrupted after registration, raise so the stage fails
        cleanly through the existing runner failure path -- falling back to
        a builtin voice and faking success is forbidden.
        """
        if self.state.voice_id in self.settings.voice_map:
            return None  # builtin: keep the existing ``--voice`` path
        voice_dir = voices_root(self.repo_root) / self.state.voice_id
        if not (voice_dir / "voice.json").is_file():
            raise VoiceResolutionError(
                "uploaded voice {0!r} is missing or corrupt (expected {1}); "
                "refusing to fall back to a builtin voice".format(
                    self.state.voice_id, voice_dir
                )
            )
        return voice_dir / "prompt.wav"


def build_context(settings: RunnerSettings, paths: JobPaths, state: JobState) -> JobContext:
    video = find_input_video(paths.input)
    return JobContext(
        settings=settings,
        paths=paths,
        state=state,
        video=video,
        stem=video.stem if video is not None else "source",
    )


def find_input_video(input_dir: Path) -> Optional[Path]:
    if not Path(input_dir).is_dir():
        return None
    candidates = sorted(
        (p for p in Path(input_dir).iterdir() if p.is_file() and p.suffix.lower() == ".mp4"),
        key=lambda p: p.name.lower(),
    )
    return candidates[0] if candidates else None


def prepare_stage_config(ctx: JobContext) -> Path:
    """Derive ``work/config.yaml`` from the frozen pipeline config.

    Only the paths section is rewritten (``video.*`` / ``output.*``); every
    numeric parameter keeps coming from ``pipeline/config.yaml`` (single source,
    F-05).  Stages receive this file through their existing ``--config`` flag,
    so no upstream interface is extended or changed.
    """
    if yaml is None:  # pragma: no cover
        raise RuntimeError("pyyaml is required by the Runner (server/pyproject.toml)")
    with open(ctx.settings_config, "r", encoding="utf-8") as handle:
        config = yaml.safe_load(handle)
    if not isinstance(config, dict):
        raise ValueError(
            "pipeline/config.yaml top level must be a mapping: {0}".format(ctx.settings_config)
        )
    subtitle = asr_subtitle_path(ctx)
    video_section = dict(config.get("video") or {})
    video_section.update(
        {
            "name": ctx.stem,
            "input": _posix(ctx.video) if ctx.video else "",
            "subtitle": _posix(subtitle) if subtitle else "",
            "bilingual": True,
        }
    )
    output_section = dict(config.get("output") or {})
    output_section.update(
        {
            "audio": _posix(ctx.paths.output / "final.wav"),
            "subtitle": _posix(ctx.paths.output / "bilingual.srt"),
            "video": _posix(ctx.paths.output / "dubbed.mp4"),
            "work_dir": _posix(ctx.paths.work),
        }
    )
    config["video"] = video_section
    config["output"] = output_section
    atomic_write_json(ctx.stage_config, config)
    return ctx.stage_config


def _posix(path: Path) -> str:
    return str(path).replace("\\", "/")


def asr_subtitle_path(ctx: JobContext) -> Optional[Path]:
    """Bilingual source SRT produced by the ASR stage (``<stem>.srt``)."""
    candidate = ctx.paths.stage_dir("asr") / "subtitle" / "{0}.srt".format(ctx.stem)
    return candidate


# T-052 A5 (DESIGN §5.16): the stage fingerprint is a *content* identity.  It
# used to include ``mtime_ns``, so merely touching/copying an input made every
# stage rerun.  Hashing is streamed in 1 MiB blocks; a small memo keeps one run
# from re-reading the same multi-GiB input for every stage (the memo key uses
# size+mtime only to decide *whether to rehash* -- neither value reaches the
# fingerprint itself).
FINGERPRINT_CHUNK_BYTES = 1024 * 1024
_SHA_MEMO_MIN_BYTES = 8 * 1024 * 1024
_SHA_MEMO_LIMIT = 256
_SHA_MEMO: Dict[Tuple[str, int, int], str] = {}
_SHA_MEMO_LOCK = threading.Lock()


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(FINGERPRINT_CHUNK_BYTES), b""):
            digest.update(block)
    return digest.hexdigest()


def file_sha256(path: Path) -> str:
    """SHA-256 of one file's bytes (streamed; large files memoised per run)."""
    path = Path(path)
    stat = path.stat()
    if int(stat.st_size) < _SHA_MEMO_MIN_BYTES:
        return _hash_file(path)
    key = (str(path), int(stat.st_size), int(stat.st_mtime_ns))
    with _SHA_MEMO_LOCK:
        cached = _SHA_MEMO.get(key)
    if cached is not None:
        return cached
    digest = _hash_file(path)
    with _SHA_MEMO_LOCK:
        if len(_SHA_MEMO) >= _SHA_MEMO_LIMIT:
            _SHA_MEMO.clear()
        _SHA_MEMO[key] = digest
    return digest


def file_fingerprint(path: Path) -> Dict[str, Any]:
    """``{path, exists, size, sha256}`` -- no mtime, so touching is a no-op."""
    path = Path(path)
    if not path.is_file():
        return {"path": str(path), "exists": False}
    for _attempt in range(2):
        try:
            size = int(path.stat().st_size)
            digest = file_sha256(path)
            # A concurrently rewritten file must not pair one size with another
            # content hash: re-read once when the size moved under us.
            if int(path.stat().st_size) == size:
                break
        except FileNotFoundError:
            # Vanished mid-hash: report "not there" so the stage simply reruns.
            return {"path": str(path), "exists": False}
    return {
        "path": str(path),
        "exists": True,
        "size": size,
        "sha256": digest,
    }


def stage_fingerprint(
    ctx: JobContext,
    stage: str,
    argv: Sequence[str],
    requires: Sequence[Path],
) -> str:
    """Input fingerprint: retries skip stages whose inputs did not change."""
    payload = {
        "stage": str(stage),
        "argv": [str(part) for part in argv],
        "requires": [file_fingerprint(Path(item)) for item in requires],
        "base_config": file_fingerprint(ctx.settings_config),
    }
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def ensure_runner_supported(require_yaml: bool = True) -> List[str]:
    """Preflight problems returned as human-readable strings (empty == OK)."""
    problems: List[str] = []
    if sys.version_info < (3, 9):
        problems.append("python >= 3.9 required, got {0}".format(sys.version.split()[0]))
    if require_yaml and yaml is None:
        problems.append("pyyaml missing from the Runner interpreter")
    return problems


__all__ = [
    "JobContext",
    "MODELS_DIR_ENV",
    "MODEL_SUBDIRS",
    "PROJECT_ROOT_ENV",
    "RUNTIME_ROOT_ENV",
    "RunnerSettings",
    "VoiceResolutionError",
    "VOICES_ROOT_ENV",
    "asr_subtitle_path",
    "build_context",
    "default_runtime_root",
    "dev_venv_python",
    "ensure_runner_supported",
    "file_fingerprint",
    "file_sha256",
    "find_input_video",
    "prepare_stage_config",
    "resolve_models_dir",
    "resolve_venv_python",
    "runtime_venv_python",
    "stage_fingerprint",
    "venv_python",
    "voices_root",
]