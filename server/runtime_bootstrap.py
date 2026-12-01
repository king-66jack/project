"""T-035 bundled-runtime bootstrap: consented venv install + model download.

This module is the *executor* that T-034's consent gate hands control to.  It
owns every side effect of the first-run install and nothing else:

* three isolated venvs under ``%APPDATA%\\studyHack\\runtime``
  (``server``/``asr``/``tts``; never merged, never the developer venvs),
* model snapshots from ``HF_ENDPOINT`` (default ``https://hf-mirror.com``) into
  the model root: ``--models-dir`` when given (install layout:
  ``<install>\\models``), otherwise the compatible ``<data directory>/models``
  (T-039),
* the default voice prompt copy into ``<data directory>/voices/voice_odette``.

Contract notes (frozen by ``docs/tasks/T-035-bundled-runtime-packaging.md``):

* every event is ``{"event": "progress" | "result", "payload": {...}}`` and the
  progress payload is exactly the T-034 channel shape
  (``run_id/step_id/step_index/step_total/phase/percent/message``),
* ``percent`` is monotonic and never decreases for a run,
* ordinary packages come from the Tsinghua PyPI mirror; the torch cu124 index is
  *probed* before use and only falls back to the official index when every
  candidate is unreachable (no unverified URL is ever hardcoded as the source),
* SHA-256 in ``manifest.json`` is computed from the bytes on disk, never copied
  from upstream,
* this module is imported by the *bundled slim python*, which has no third-party
  packages: the model download therefore runs in ``runtime\\server\\Scripts\\
  python.exe`` as a child process (``HF_CHILD_FLAG``) and the parent only forwards
  progress, hashes the child-reported paths and maps failures to stable codes,
* nothing is written and no subprocess is started before an explicit
  ``accepted=true`` plus the matching ``plan_id``,
* T-042 write-path ownership: venvs, ``logs/`` and the scoped pip cache
  (``<runtime_root>/cache/pip``) live under the runtime root; model snapshots and
  the HF child's staging files live under the model root.  A write denied by the
  install-dir ACL (``resources\\`` and every other non-whitelisted path) is mapped
  to ``install_dir_readonly`` naming the absolute target path, never swallowed,
  redirected or retried.
"""

from __future__ import annotations

import argparse
import errno
import fnmatch
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

SCHEMA_VERSION = 1
MANIFEST_SCHEMA_VERSION = 1

SERVER_DIR = Path(__file__).resolve().parent
DEFAULT_PROJECT_ROOT = SERVER_DIR.parent
DEFAULT_RUNTIME_ROOT = Path("%APPDATA%") / "studyHack" / "runtime"

# Primary package index.  Its value is frozen: it is an input of
# ``requirements_fingerprint`` (see below), so editing one character would make
# every already-installed venv look stale and force a full reinstall.
PYPI_INDEX_URL = "https://pypi.tuna.tsinghua.edu.cn/simple"
# Fallback indexes, appended to every pip pass as ``--extra-index-url`` by
# ``RuntimeBootstrap._pip``.  A mirror can answer pip with
# "403 Client Error: Forbidden" (seen on the Tsinghua mirror while plain HTTP
# clients still got 200), which leaves pip with no candidate at all; the extras
# let resolution degrade to another mirror / official PyPI instead of failing
# the whole runtime install.  Deliberately NOT part of
# ``requirements_fingerprint``: a mirror outage must not invalidate venvs.
PYPI_FALLBACK_INDEXES: Tuple[str, ...] = (
    "https://mirrors.aliyun.com/pypi/simple/",
    "https://pypi.org/simple/",
)
# Single source of truth for the pip *build-isolation* pin (T-044).  The pin
# lives in exactly one file, ``server/runtime_constraints.txt``, whose content
# is only ``setuptools<81``; it is passed to *every* pip install by ``_pip``.
#
# Why: ``openai-whisper==20231117`` is sdist-only and its ``setup.py`` imports
# ``pkg_resources``, which setuptools>=81 removed.  pip's isolated build env
# always installs the newest setuptools, so the build died with
# ``Preparing metadata (setup.py) ... error``; pre-installing the pin into the
# venv does not help (isolation does not inherit venv packages).
#
# A missing file is a hard error (``runtime_constraint_missing``): there is no
# inline/text fallback and no remote fetch, so a trimmed tree can never fall
# back to an unconstrained (and therefore broken) install.
RUNTIME_CONSTRAINTS_PATH = SERVER_DIR / "runtime_constraints.txt"
# torch build constraints are a *separate* file on purpose: a ``+cu124`` local
# version is only resolvable against the official cu124 index, so the file is
# passed (``--constraint``) to the torch pass alone.  Every other pass keeps the
# build constraints above (which must not name torch, or the Tsinghua mirror --
# no cu124 wheels there -- would fail resolution).
TORCH_CONSTRAINTS_PATH = SERVER_DIR / "constraints-torch.txt"
TORCH_BUILD_TAG = "cu124"
TORCH_CUDA_TAG = "12.4"
TORCH_CONSTRAINTS_FALLBACK = (
    "torch==2.6.0+{0}\ntorchaudio==2.6.0+{0}\ntorchvision==0.21.0+{0}\n".format(TORCH_BUILD_TAG)
)
HF_ENDPOINT_DEFAULT = "https://hf-mirror.com"
OFFICIAL_TORCH_INDEX = "https://download.pytorch.org/whl/cu124"
# Fallback for torch itself when the official index is unusable.  Explicit URL
# (not "pip's default") so the log and the command line always name the source.
DEFAULT_PYPI_INDEX = "https://pypi.org/simple"
# torch/torchaudio/torchvision come from the official cu124 wheel index only:
# the domestic "pytorch-wheels" mirrors answer HTTP 200 but do not reliably
# serve usable CUDA wheels.  The official index is probed by *content*; when it
# is unusable the install falls back to default PyPI and logs the switch.
TORCH_INDEX_CANDIDATES: Tuple[str, ...] = (OFFICIAL_TORCH_INDEX,)
PROBE_TIMEOUT_SECONDS = 8

SERVER_PACKAGES: Tuple[str, ...] = (
    "fastapi>=0.115,<0.116",
    "uvicorn>=0.30,<0.31",
    "python-multipart>=0.0.9",
    "pyyaml>=6.0",
    "huggingface_hub>=0.30",
)

# Pins mirrored from server/asr/pyproject.toml and server/tts/pyproject.toml.
# torch/torchaudio/torchvision are installed in a *separate, first* pass because
# they need the cu124 index: the package pass must never resolve torch itself
# (conformer / x-transformers declare a bare ``torch`` dependency, and pip would
# otherwise pull the newest CPU wheel from the Tsinghua mirror before the
# pinned CUDA build is installed).  e.g. "torch==2.6.0" plus the cu124
# constraint resolves to the 2.6.0+cu124 wheel on the official index.
ASR_REQUIREMENTS: Tuple[str, ...] = (
    "accelerate>=1.15.0",
    # Imported by the ASR env's pipeline child (pipeline/asr): pysbd = sentence
    # boundary (pipeline/nlp_b.py), rapidfuzz = glossary fuzzy scoring
    # (pipeline/nlp_a.py, glossary_engine/match.py), httpx = Ollama HTTP
    # (pipeline/ollama_client.py, glossary_engine/zh_compile.py).
    "httpx>=0.28.1",
    "librosa>=1.0.0",
    "pysbd>=0.3.4",
    "rapidfuzz>=3.14.6",
    "silero-vad>=6.2.3",
    "soundfile>=0.14.0",
    "transformers>=5.13",
)
ASR_TORCH_REQUIREMENTS: Tuple[str, ...] = ("torch==2.6.0", "torchaudio==2.6.0", "torchvision==0.21.0")
TTS_REQUIREMENTS: Tuple[str, ...] = (
    "aiohttp==3.14.5",
    "conformer==0.3.2",
    # contourpy pinned: matplotlib's dependency range allows contourpy>=1.4,
    # whose wheels require numpy>=2 -- pip would then upgrade numpy off 1.26.4
    # and break CosyVoice.  matplotlib==3.8.4 + contourpy==1.3.3 + numpy==1.26.4
    # is the combination verified against pipeline/subtitle_to_audio.py.
    "contourpy==1.3.3",
    "diffusers==0.29.0",
    "einops==0.8.2",
    "einx==0.4.3",
    "gdown==6.5.2",
    "huggingface-hub==0.36.2",
    "httpx==0.28.1",
    "hydra-core==1.3.2",
    "hyperpyyaml==1.2.3",
    # CosyVoice front end (text normalization) imports inflect directly; without
    # it `import pipeline.subtitle_to_audio` dies in the CosyVoice import chain.
    "inflect==7.3.1",
    "kaldifst==1.9.2",
    "librosa==0.10.2",
    "lightning==2.2.4",
    # Pinned below both numpy 1.26.4 and contourpy 1.3.3; see contourpy note.
    "matplotlib==3.8.4",
    "modelscope==1.20.0",
    "networkx==3.7",
    "numpy==1.26.4",
    "omegaconf==2.3.0",
    "onnx==1.16.0",
    "onnxruntime-gpu==1.20.2",
    "openai-whisper==20231117",
    "protobuf==4.25.0",
    # Declared by server/tts/CosyVoice/requirements.txt (dataset/training code
    # imported at module scope by the CosyVoice package tree).
    "pyarrow==18.1.0",
    "pydantic==2.7.0",
    "python-dotenv==1.2.4",
    "pyworld==0.3.5",
    "pyyaml==6.0.4",
    "pysbd==0.3.4",
    "rapidfuzz==3.14.6",
    "rich==13.7.1",
    # CosyVoice utilities import rootutils (project root discovery).
    "rootutils==1.0.7",
    "safetensors==0.8.0",
    "scipy==1.17.1",
    "setuptools<81",
    "soundfile==0.12.1",
    "soxr==1.1.0",
    "tiktoken==0.14.0",
    "tokenizers==0.21.4",
    "transformers==4.51.3",
    "typeguard==4.6.1",
    "unidecode==1.4.0",
    "wetext==0.0.4",
    # Declared by CosyVoice/requirements.txt (asset download helper).
    "wget==3.2",
    "x-transformers==2.11.24",
)
TTS_TORCH_REQUIREMENTS: Tuple[str, ...] = (
    "torch==2.6.0",
    "torchaudio==2.6.0",
    "torchvision==0.21.0",
)

# Measured sizes from the task card (bytes).  Used for the *pre-flight* only; the
# install never reports these as actual usage.
GIB = 1024 * 1024 * 1024
DISK_RESERVE_BYTES = 2 * GIB
STAGE_BYTES: Dict[str, int] = {
    "runtime_server": 17 * 1000 * 1000,
    "runtime_asr": 5_000_000_000,
    "runtime_tts": 6_000_000_000,
    "model_asr": 5_700_000_000,
    "model_tts": 9_100_000_000,
}
RUNTIME_STEPS = ("runtime_server", "runtime_asr", "runtime_tts")
MODEL_STEPS = ("model_asr", "model_tts")
# Written by the venv installer once a runtime step finished; the plan's
# lightweight ``ready`` hint reads the same file (see ``_runtime_step_ready``).
MARKER_FILENAME = ".bootstrap_ok.json"

MODEL_REPOS: Dict[str, str] = {
    "model_asr": "Qwen/Qwen3-ASR-1.7B-hf",
    "model_tts": "FunAudioLLM/Fun-CosyVoice3-0.5B-2512",
}
ALIGNER_REPO = "Qwen/Qwen3-ForcedAligner-0.6B-hf"
MODEL_DIR_NAMES: Dict[str, str] = {
    "Qwen/Qwen3-ASR-1.7B-hf": "Qwen3-ASR-1.7B-hf",
    ALIGNER_REPO: "Qwen3-ForcedAligner-0.6B-hf",
    "FunAudioLLM/Fun-CosyVoice3-0.5B-2512": "Fun-CosyVoice3-0.5B-2512",
}
# model_asr unlocks both ASR and the forced aligner (one workflow: ASR side).
ASR_WORKFLOW_REPOS = ("Qwen/Qwen3-ASR-1.7B-hf", ALIGNER_REPO)
TTS_WORKFLOW_REPOS = ("FunAudioLLM/Fun-CosyVoice3-0.5B-2512",)

VOICE_ID = "voice_odette"
VOICE_PROMPT_MIN_BYTES = 10 * 1024
VOICE_LAB_MIN_BYTES = 10


class BootstrapError(RuntimeError):
    """A step failed with a stable code, a Chinese message and a log path."""

    def __init__(self, code: str, message: str, log_path: Optional[Path] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.log_path = log_path

    def as_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "log_path": str(self.log_path) if self.log_path else None,
        }


class ConsentError(BootstrapError):
    """The caller did not accept the current plan (nothing was executed)."""


# --------------------------------------------------------------------------
# T-042 write-path ownership: a denied write is an install-dir failure
# --------------------------------------------------------------------------
#
# The installed layout makes only ``<install>\runtime`` and ``<install>\models``
# writable for the current user; code, ``resources\`` and the payload stay
# read-only.  Every write entry point below therefore funnels ``PermissionError``
# / ``OSError(EACCES|EPERM)`` through ``map_write_error`` so the wizard (③) gets
# the frozen code plus the *absolute* path instead of a bare exception.  A
# non-permission ``OSError`` is re-raised untouched: this card classifies, it
# does not swallow.
READONLY_INSTALL_CODE = "install_dir_readonly"
READONLY_INSTALL_KEYWORD = "安装目录只读"
READONLY_INSTALL_HINT = "仅 runtime 与 models 可写；代码、resources 与载荷为只读"
# Child report token used when the *destination* of a snapshot cannot be created
# (the parent turns it into ``install_dir_readonly`` with the absolute path).
MODEL_STAGING_DIRNAME = ".staging"
# T-042 scoped pip cache, relative to ``<runtime_root>``.  Kept as one relative
# fragment so the single pip argv literal stays where the T-044 constraint is
# injected (one call site, one command).
PIP_CACHE_SUBDIR = "cache/pip"


def _is_write_denied(exc: BaseException) -> bool:
    """True when ``exc`` is a permission/EACCES failure (Windows or POSIX)."""
    if isinstance(exc, PermissionError):
        return True
    return isinstance(exc, OSError) and getattr(exc, "errno", None) in (
        errno.EACCES,
        errno.EPERM,
    )


def readonly_write_error(
    target: Path,
    exc: Optional[BaseException] = None,
    *,
    log_path: Optional[Path] = None,
) -> BootstrapError:
    """``install_dir_readonly`` naming the absolute target and the frozen keyword."""
    path = Path(target).expanduser().absolute()
    message = "{0} 写入被拒绝：{1}（{2}）".format(
        path, READONLY_INSTALL_KEYWORD, READONLY_INSTALL_HINT
    )
    if exc is not None:
        message += "；原始错误 {0}: {1}".format(type(exc).__name__, exc)
    return BootstrapError(READONLY_INSTALL_CODE, message, log_path)


def map_write_error(
    target: Path,
    exc: BaseException,
    *,
    log_path: Optional[Path] = None,
) -> Optional[BootstrapError]:
    """``install_dir_readonly`` for a denied write, ``None`` for any other error."""
    if not _is_write_denied(exc):
        return None
    return readonly_write_error(target, exc, log_path=log_path)


def ensure_writable_dir(
    directory: Path,
    *,
    log_path: Optional[Path] = None,
    purpose: str = "",
) -> Path:
    """``mkdir -p`` with the T-042 mapping (denied -> ``install_dir_readonly``)."""
    directory = Path(directory)
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        denied = map_write_error(directory, exc, log_path=log_path)
        if denied is not None:
            raise denied from exc
        raise
    return directory


# Markers that only appear when the OS refused a write for the current user; used
# where the failure surfaces as a child exit code instead of an exception.
_WRITE_DENIED_MARKERS: Tuple[str, ...] = (
    "permission denied",
    "access is denied",
    "拒绝访问",
    "errno 13",
    "winerror 5",
)


def _stderr_is_write_denied(text: str) -> bool:
    lowered = (text or "").lower()
    return any(marker in lowered for marker in _WRITE_DENIED_MARKERS)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def default_runtime_root() -> Path:
    configured = (os.environ.get("STUDYHACK_RUNTIME_ROOT") or "").strip()
    if configured:
        return Path(configured).expanduser()
    appdata = (os.environ.get("APPDATA") or "").strip()
    if appdata:
        return Path(appdata) / "studyHack" / "runtime"
    return Path.home() / "studyHack" / "runtime"


def progress_event(
    run_id: str,
    *,
    step_id: str,
    step_index: int,
    step_total: int,
    phase: str,
    percent: float,
    message: str,
) -> Dict[str, Any]:
    """Frozen T-034 §7 payload.  Identical to desktop_check._progress_event."""
    if phase not in ("start", "progress", "done", "error"):
        raise ValueError("invalid phase: {0}".format(phase))
    return {
        "event": "progress",
        "payload": {
            "run_id": run_id,
            "step_id": step_id,
            "step_index": int(step_index),
            "step_total": int(step_total),
            "phase": phase,
            "percent": float(percent),
            "message": message,
        },
    }


def result_event(payload: Dict[str, Any]) -> Dict[str, Any]:
    return {"event": "result", "payload": payload}


class ProgressTracker:
    """Emit T-034 progress events with a monotonic percent and a JSONL log."""

    def __init__(
        self,
        run_id: str,
        step_ids: Sequence[str],
        emit: Optional[Callable[[Dict[str, Any]], None]] = None,
        *,
        log_path: Optional[Path] = None,
    ):
        self.run_id = run_id
        self.step_ids = list(step_ids)
        self.step_total = max(1, len(self.step_ids))
        self._emit = emit or (lambda event: None)
        self.log_path = Path(log_path) if log_path else None
        self.last_percent = 0.0
        self.events: List[Dict[str, Any]] = []
        # T-042: set once a write to the log sink was denied by the install-dir
        # ACL.  The first denial is raised (an unwritable ``runtime\logs`` means
        # the run cannot proceed); later reporting calls stay quiet instead of
        # raising a second time from inside an error path.
        self.write_error: Optional[BootstrapError] = None

    # -- internals ---------------------------------------------------------
    def _percent_for(self, step_index: int, fraction: float) -> float:
        fraction = min(max(float(fraction), 0.0), 1.0)
        value = (float(step_index - 1) + fraction) / float(self.step_total) * 100.0
        return max(self.last_percent, round(value, 2))

    def _write_log(self, event: Dict[str, Any]) -> None:
        if self.log_path is None:
            return
        if self.write_error is not None:
            # Already reported once: the sink is read-only, so neither retrying
            # nor raising again (that would mask the reported failure) helps.
            return
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(event, ensure_ascii=False) + "\n")
        except OSError as exc:
            # T-042: a denied log write is an install-dir failure (the sink lives
            # under ``runtime\logs``), surfaced with the code and its real path.
            denied = map_write_error(self.log_path, exc, log_path=self.log_path)
            if denied is not None:
                self.write_error = denied
                raise denied from exc
            # Other I/O errors must never mask the real install outcome.
            pass

    # -- public ------------------------------------------------------------
    def emit(
        self,
        step_id: str,
        phase: str,
        fraction: float,
        message: str,
        *,
        step_index: Optional[int] = None,
    ) -> Dict[str, Any]:
        index = step_index
        if index is None:
            if step_id not in self.step_ids:
                # Tolerate an ad-hoc tracker (single-step callers/tests).
                self.step_ids.append(step_id)
                self.step_total = max(1, len(self.step_ids))
            index = self.step_ids.index(step_id) + 1
        percent = self._percent_for(index, fraction)
        if phase == "error":
            # An error keeps the position reached instead of rewinding.
            percent = max(percent, self.last_percent)
        self.last_percent = percent
        event = progress_event(
            self.run_id,
            step_id=step_id,
            step_index=index,
            step_total=self.step_total,
            phase=phase,
            percent=percent,
            message=message,
        )
        self.events.append(event)
        self._write_log(event)
        self._emit(event)
        return event

    def step_start(self, step_id: str, message: str) -> None:
        self.emit(step_id, "start", 0.0, message)

    def step_progress(self, step_id: str, fraction: float, message: str) -> None:
        self.emit(step_id, "progress", fraction, message)

    def step_done(self, step_id: str, message: str) -> None:
        self.emit(step_id, "done", 1.0, message)

    def step_error(self, step_id: str, message: str) -> None:
        self.emit(step_id, "error", 1.0, message)


# --------------------------------------------------------------------------
# small utilities
# --------------------------------------------------------------------------

def sha256_file(path: Path, chunk_size: int = 1 << 20) -> Tuple[str, int]:
    """Return ``(hexdigest, size)`` computed from the bytes on disk."""
    digest = hashlib.sha256()
    size = 0
    with Path(path).open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def file_purpose(relative: str) -> str:
    """Map a model file to the T-029 ``purpose`` vocabulary."""
    name = relative.replace("\\", "/").lower()
    base = name.rsplit("/", 1)[-1]
    if base.endswith((".safetensors", ".pt", ".pth", ".bin", ".onnx", ".ckpt")):
        return "weights"
    if "tokenizer" in name or base.endswith(".model") or base == "vocab.json":
        return "tokenizer"
    if base.endswith((".yaml", ".yml", ".json")) and "config" in name:
        return "config"
    if base.endswith((".yaml", ".yml")):
        return "config"
    if base.endswith(".json"):
        return "config"
    if base.endswith((".wav", ".lab", ".flac", ".mp3")):
        return "audio_prompt"
    if base.endswith((".py", ".md", ".txt")):
        return "metadata"
    return "asset"


def _run(
    args: Sequence[str],
    *,
    timeout: Optional[float] = None,
    env: Optional[Dict[str, str]] = None,
    cwd: Optional[Path] = None,
) -> subprocess.CompletedProcess:
    kwargs: Dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "check": False,
        "env": env,
        "cwd": str(cwd) if cwd else None,
    }
    if timeout is not None:
        kwargs["timeout"] = timeout
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run([str(part) for part in args], **kwargs)


def probe_http(url: str, timeout: float = PROBE_TIMEOUT_SECONDS) -> Dict[str, Any]:
    """HEAD-probe one index URL and return the evidence recorded in the log."""
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "studyhack-bootstrap"})
    started = time.time()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 0) or 0)
        return {
            "url": url,
            "command": "HTTP HEAD {0} (timeout={1}s)".format(url, timeout),
            "reachable": 200 <= status < 400,
            "detail": "HTTP {0}".format(status),
            "elapsed_ms": int((time.time() - started) * 1000),
        }
    except (urllib.error.URLError, socket.timeout, OSError, ValueError) as exc:
        return {
            "url": url,
            "command": "HTTP HEAD {0} (timeout={1}s)".format(url, timeout),
            "reachable": False,
            "detail": type(exc).__name__,
            "elapsed_ms": int((time.time() - started) * 1000),
        }


def probe_torch_index_page(url: str, timeout: float = PROBE_TIMEOUT_SECONDS) -> Dict[str, Any]:
    """Content-checked probe of a pip wheel index (HTTP 200 is not enough).

    Domestic ``pytorch-wheels`` mirrors answer 200 without serving usable CUDA
    wheels, so the PEP 503 project page ``<index>/torch/`` is fetched and must
    actually list ``.whl`` links before the index is accepted.
    """
    page = url.rstrip("/") + "/torch/"
    command = "HTTP GET {0} (timeout={1}s)".format(page, timeout)
    request = urllib.request.Request(
        page, method="GET", headers={"User-Agent": "studyhack-bootstrap"}
    )
    started = time.time()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 0) or 0)
            body = response.read(200_000).decode("utf-8", "replace").lower()
    except (urllib.error.URLError, socket.timeout, OSError, ValueError) as exc:
        return {
            "url": url,
            "command": command,
            "reachable": False,
            "detail": type(exc).__name__,
            "elapsed_ms": int((time.time() - started) * 1000),
        }
    wheels = body.count(".whl")
    ok = 200 <= status < 400 and "links for" in body and wheels > 0
    return {
        "url": url,
        "command": command,
        "reachable": ok,
        "detail": "HTTP {0}，torch wheel 链接 {1} 个".format(status, wheels),
        "elapsed_ms": int((time.time() - started) * 1000),
    }


def probe_torch_index(
    candidates: Sequence[str] = TORCH_INDEX_CANDIDATES,
    *,
    prober: Callable[[str], Dict[str, Any]] = probe_torch_index_page,
) -> Dict[str, Any]:
    """Probe the official cu124 index; fall back to default PyPI when unusable.

    Returns ``{"index_url", "fallback", "extra_index_url", "probes"}``: torch
    resolves against ``index_url``, while its pure-Python deps (filelock,
    typing-extensions, sympy, networkx, jinja2, ...) still come from the
    Tsinghua mirror named by ``extra_index_url``.
    """
    probes: List[Dict[str, Any]] = []
    for candidate in candidates:
        result = prober(candidate)
        probes.append(result)
        if result.get("reachable"):
            return {
                "index_url": candidate,
                "fallback": False,
                "extra_index_url": PYPI_INDEX_URL,
                "probes": probes,
            }
    return {
        "index_url": DEFAULT_PYPI_INDEX,
        "fallback": True,
        "extra_index_url": PYPI_INDEX_URL,
        "probes": probes,
    }


# --------------------------------------------------------------------------
# disk pre-flight
# --------------------------------------------------------------------------

def check_disk_for(
    paths: Dict[str, Path],
    steps: Sequence[str],
    free_bytes_getter: Callable[[Path], int],
) -> Dict[str, Any]:
    """Check each target disk independently; fail before any subprocess starts.

    ``paths`` maps a step id to the directory the step writes, so a data
    directory on another volume is measured on its own volume rather than
    inheriting the runtime volume's headroom.
    """
    volumes: Dict[str, Dict[str, Any]] = {}
    for step_id in steps:
        target = paths[step_id]
        probe = target
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        key = str(probe.anchor or probe)
        entry = volumes.setdefault(
            key, {"anchor": key, "sample": str(probe), "required": 0, "steps": []}
        )
        entry["required"] += STAGE_BYTES.get(step_id, 0)
        entry["steps"].append(step_id)
    failures: List[Dict[str, Any]] = []
    for entry in volumes.values():
        free = int(free_bytes_getter(Path(entry["sample"])))
        entry["free"] = free
        entry["required_total"] = entry["required"] + DISK_RESERVE_BYTES
        entry["shortfall"] = max(0, entry["required_total"] - free)
        if entry["shortfall"] > 0:
            failures.append(
                {
                    "volume": entry["anchor"],
                    "required_bytes": entry["required_total"],
                    "free_bytes": free,
                    "shortfall_bytes": entry["shortfall"],
                    "steps": entry["steps"],
                }
            )
    return {"ok": not failures, "volumes": list(volumes.values()), "failures": failures}


def _dir_free_bytes(path: Path) -> int:
    probe = Path(path)
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return int(shutil.disk_usage(str(probe)).free)


def _format_gib(value: float) -> str:
    return "{0:.2f} GiB".format(float(value) / GIB)


def describe_disk_failure(result: Dict[str, Any]) -> str:
    parts: List[str] = []
    for failure in result.get("failures", []):
        parts.append(
            "{0} 需要 {1}，可用 {2}（缺 {3}）".format(
                failure["volume"],
                _format_gib(failure["required_bytes"]),
                _format_gib(failure["free_bytes"]),
                _format_gib(failure["shortfall_bytes"]),
            )
        )
    return "；".join(parts)


# --------------------------------------------------------------------------
# install target descriptions
# --------------------------------------------------------------------------

VENV_SPECS: Dict[str, Dict[str, Any]] = {
    "runtime_server": {
        "dirname": "server",
        "title": "服务端运行时（runtime\\server）",
        "packages": SERVER_PACKAGES,
        "torch": (),
        "imports": ("fastapi", "uvicorn", "yaml", "multipart", "huggingface_hub"),
    },
    "runtime_asr": {
        "dirname": "asr",
        "title": "ASR 运行时（runtime\\asr）",
        "packages": ASR_REQUIREMENTS,
        "torch": ASR_TORCH_REQUIREMENTS,
        # Probed at the module the ASR child actually imports (module name, not
        # distribution name: ``silero-vad`` -> ``silero_vad``).  The probe is
        # what stops "installed successfully, fails on first use": pysbd /
        # rapidfuzz / httpx / silero_vad are imported at module scope by
        # pipeline/asr and the glossary engine, so a missing one must fail the
        # step instead of surfacing later as a run-time traceback.
        "imports": (
            "torch",
            "torchaudio",
            "transformers",
            "librosa",
            "pysbd",
            "rapidfuzz",
            "httpx",
            "silero_vad",
        ),
        "distributions": (
            ("torch", "2.6.0"),
            ("torchaudio", "2.6.0"),
            ("transformers", None),
        ),
    },
    "runtime_tts": {
        "dirname": "tts",
        "title": "TTS 运行时（runtime\\tts）",
        "packages": TTS_REQUIREMENTS,
        "torch": TTS_TORCH_REQUIREMENTS,
        # Torch/transformers/numpy/soundfile alone were all green while the
        # CosyVoice import chain still died on the first dub (missing inflect,
        # matplotlib, pyarrow, ...): every pinned package below is imported at
        # module scope by pipeline/subtitle_to_audio.py or the CosyVoice tree,
        # so it has to be probed too.  matplotlib/pyarrow cost ~1-2 s each in
        # the child, which the 180 s probe timeout absorbs.
        "imports": (
            "torch",
            "transformers",
            "numpy",
            "soundfile",
            "inflect",
            "matplotlib",
            "omegaconf",
            "pyarrow",
            "rich",
            "wetext",
            "conformer",
            "diffusers",
        ),
        "distributions": (
            ("torch", "2.6.0"),
            ("transformers", "4.51.3"),
            ("numpy", "1.26.4"),
        ),
    },
}


def requirements_fingerprint(spec: Dict[str, Any]) -> str:
    payload = {
        "packages": list(spec["packages"]),
        "torch": list(spec["torch"]),
        "index": PYPI_INDEX_URL,
    }
    if spec["torch"]:
        # Torch steps are keyed to the cu124 build: a marker written by the old
        # packages-first installer (or by a run that ended on CPU torch) no
        # longer matches, so the step is reinstalled with the CUDA wheels.  The
        # torch-free server step keeps its old fingerprint (no needless reinstall).
        payload["torch_build"] = TORCH_BUILD_TAG
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=True, sort_keys=True).encode("utf-8")
    ).hexdigest()[:32]


def torch_build_ok(state: Dict[str, Any]) -> bool:
    """True when the venv's torch is the cu124 build (not a CPU wheel)."""
    version = str(state.get("version") or "")
    cuda = str(state.get("cuda") or "")
    if state.get("error") or not version:
        return False
    return ("+" + TORCH_BUILD_TAG) in version or cuda == TORCH_CUDA_TAG


def describe_torch_build(state: Dict[str, Any]) -> str:
    if state.get("error"):
        return "torch 不可用（{0}）".format(state["error"])
    version = state.get("version") or "未知版本"
    cuda = state.get("cuda")
    if cuda:
        return "torch {0} (CUDA {1})".format(version, cuda)
    return "torch {0}（无 CUDA，CPU 构建）".format(version)


class RuntimeBootstrap:
    """Consented executor for runtime venvs, models and the default voice."""

    def __init__(
        self,
        python_exe: Path,
        data_directory: Path,
        runtime_root: Optional[Path] = None,
        *,
        models_dir: Optional[Path] = None,
        project_root: Optional[Path] = None,
        emit: Optional[Callable[[Dict[str, Any]], None]] = None,
        run_id: Optional[str] = None,
        log_path: Optional[Path] = None,
        pip_retries: int = 2,
        free_bytes_getter: Callable[[Path], int] = _dir_free_bytes,
        prober: Callable[[str], Dict[str, Any]] = probe_torch_index_page,
        hf_endpoint: Optional[str] = None,
    ):
        self.python_exe = Path(python_exe)
        self.data_directory = Path(data_directory)
        self.runtime_root = Path(runtime_root) if runtime_root else default_runtime_root()
        # T-039: explicit ``models_dir`` is the only model root; otherwise the
        # compatible ``<data-dir>/models`` stays.  The source is recorded once
        # so the plan/log can state where models are written.
        self.models_root_source = "cli" if models_dir is not None else "data_dir"
        self.models_root = model_root(self.data_directory, models_dir)
        self.project_root = Path(project_root) if project_root else DEFAULT_PROJECT_ROOT
        self.run_id = run_id or uuid.uuid4().hex
        self.log_path = Path(log_path) if log_path else (
            self.runtime_root / "logs" / "bootstrap-{0}.jsonl".format(self.run_id)
        )
        self.pip_retries = max(0, int(pip_retries))
        self._free = free_bytes_getter
        self._probing = prober
        self.hf_endpoint = hf_endpoint or os.environ.get("HF_ENDPOINT") or HF_ENDPOINT_DEFAULT
        self._torch_index: Optional[Dict[str, Any]] = None
        self._emit = emit or (lambda event: None)
        self.tracker = ProgressTracker(self.run_id, (), self._emit)
        self.tracker.log_path = self.log_path

    # -- logging helpers ---------------------------------------------------
    def log(self, step_id: str, kind: str, **fields: Any) -> None:
        """Non-progress audit line; keeps the frozen progress payload untouched."""
        record = {
            "event": "log",
            "payload": {"run_id": self.run_id, "step_id": step_id, "kind": kind, **fields},
        }
        self.tracker._write_log(record)

    def _venv_dir(self, step_id: str) -> Path:
        return self.runtime_root / VENV_SPECS[step_id]["dirname"]

    def _venv_python(self, step_id: str) -> Path:
        directory = self._venv_dir(step_id)
        if os.name == "nt":
            return directory / "Scripts" / "python.exe"
        return directory / "bin" / "python"

    def server_python(self) -> Path:
        """The only interpreter that has ``huggingface_hub`` (``runtime\\server``).

        The bootstrapper itself runs on the bundled slim python and must never
        import the download library in-process.
        """
        return self._venv_python("runtime_server")

    def _marker_path(self, step_id: str) -> Path:
        return self._venv_dir(step_id) / MARKER_FILENAME

    # -- T-042 write paths (runtime root owns venv/logs/pip cache) ---------
    def pip_cache_dir(self) -> Path:
        """``<runtime_root>/cache/pip`` -- the scoped pip cache of this installer.

        Passed as ``--cache-dir`` to every pip pass (T-042) instead of exporting
        a global ``PIP_CACHE_DIR``: the developer environment and other tools keep
        their own cache, and nothing extra lands in ``%LOCALAPPDATA%\\pip\\Cache``.
        """
        return pip_cache_root(self.runtime_root)

    def logs_dir(self) -> Path:
        """Directory of the bootstrap JSONL log (``<runtime_root>/logs``)."""
        if self.log_path is not None:
            return Path(self.log_path).expanduser().absolute().parent
        return (self.runtime_root / "logs").expanduser().absolute()

    def write_paths(self) -> Dict[str, Path]:
        """The actual absolute locations this run writes to (T-042 audit)."""
        return {
            "runtime_root": self.runtime_root.expanduser().absolute(),
            "logs": self.logs_dir(),
            "pip_cache": self.pip_cache_dir(),
            "models_root": self.models_root.expanduser().absolute(),
            "staging": (self.models_root / MODEL_STAGING_DIRNAME).expanduser().absolute(),
            "data_directory": self.data_directory.expanduser().absolute(),
        }

    def ensure_runtime_layout(self, step_id: str = "bootstrap") -> Dict[str, Path]:
        """Create the log sink before any step and log the real write paths.

        Covers the T-042 "log write" entry: a read-only ``runtime\\logs`` fails
        here, once, as ``install_dir_readonly`` naming the absolute log path,
        instead of surfacing mid-install.  The pip cache directory is created
        lazily by ``_pip`` (a run that installs nothing must not create it).
        """
        layout = self.write_paths()
        ensure_writable_dir(layout["logs"], log_path=self.log_path, purpose="logs")
        if self.log_path is not None:
            log_file = Path(self.log_path)
            try:
                log_file.parent.mkdir(parents=True, exist_ok=True)
                with log_file.open("a", encoding="utf-8", newline="\n"):
                    pass
            except OSError as exc:
                denied = map_write_error(log_file, exc, log_path=self.log_path)
                if denied is not None:
                    raise denied from exc
                raise
        self.log(step_id, "write_paths", **{key: str(value) for key, value in layout.items()})
        return layout

    # -- idempotency -------------------------------------------------------
    def venv_installed(self, step_id: str) -> Tuple[bool, str]:
        """Ready only when the marker fingerprint matches *and* imports work."""
        spec = VENV_SPECS[step_id]
        python = self._venv_python(step_id)
        if not python.is_file():
            return False, "未创建 venv"
        marker = self._marker_path(step_id)
        try:
            recorded = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False, "缺少安装标记"
        if recorded.get("fingerprint") != requirements_fingerprint(spec):
            return False, "依赖清单已变化，需要更新"
        if spec["torch"] and not recorded.get("torch_fallback"):
            # Trust the venv, not the marker: an old marker (or a run that fell
            # back to PyPI) may describe a CPU torch build.  Reinstalling the
            # torch pass is the only way off the CPU wheel.  A run that already
            # recorded the (unreachable official index) fallback is accepted as
            # is, otherwise every launch would re-download ~200 MB.
            state = self._torch_state(python)
            if not torch_build_ok(state):
                self.log(
                    step_id,
                    "torch_build_stale",
                    version=state.get("version"),
                    cuda=state.get("cuda"),
                    error=state.get("error"),
                )
                return False, "torch 非 {0} 构建（{1}），需要重装 torch".format(
                    TORCH_BUILD_TAG, describe_torch_build(state)
                )
        probe = self._probe_imports(python, spec, step_id)
        if not probe["ok"]:
            return False, "依赖导入校验失败（{0}）".format(probe["detail"])
        return True, "已安装，跳过"

    def _probe_imports(self, python: Path, spec: Dict[str, Any], step_id: str) -> Dict[str, Any]:
        modules = list(spec.get("imports", ()))
        code = "import " + ", ".join(modules)
        try:
            completed = _run([str(python), "-c", code], timeout=180)
        except (OSError, subprocess.SubprocessError) as exc:
            return {"ok": False, "detail": type(exc).__name__}
        if completed.returncode != 0:
            self.log(step_id, "import_probe", ok=False, tail=_tail(completed.stderr))
            # Name the offending module: the combined `import a, b, c` returns
            # one exit code, so without this the caller only sees "退出码 1".
            missing = _missing_module(completed.stderr)
            detail = (
                "缺少模块 {0}".format(missing)
                if missing
                else "import 退出码 {0}".format(completed.returncode)
            )
            return {"ok": False, "detail": detail}
        distributions = spec.get("distributions") or ()
        if distributions:
            check = (
                "import importlib.metadata as m, json\n"
                "names = {names!r}\n"
                "out = {{}}\n"
                "for name in names:\n"
                "    try:\n"
                "        out[name] = m.version(name)\n"
                "    except Exception:\n"
                "        out[name] = None\n"
                "print(json.dumps(out))\n"
            ).format(names=[name for name, _ in distributions])
            second = _run([str(python), "-c", check], timeout=180)
            if second.returncode != 0:
                return {"ok": False, "detail": "版本查询失败"}
            try:
                versions = json.loads((second.stdout or "").strip() or "{}")
            except ValueError:
                return {"ok": False, "detail": "版本输出不可解析"}
            for name, expected in distributions:
                if expected is None:
                    if not versions.get(name):
                        return {"ok": False, "detail": "{0} 未安装".format(name)}
                    continue
                actual = str(versions.get(name) or "")
                if not actual.startswith(expected):
                    return {
                        "ok": False,
                        "detail": "{0}={1} 期望 {2}".format(name, actual or "缺失", expected),
                    }
        return {"ok": True, "detail": "ok"}

    def _torch_state(self, python: Path) -> Dict[str, Any]:
        """Read ``torch.__version__`` / ``torch.version.cuda`` in the venv.

        Runs as a child process (torch is never imported in the bootstrapper),
        so a broken/CPU wheel is reported as data instead of an exception.
        """
        code = (
            "import json\n"
            "try:\n"
            "    import torch\n"
            "    out = {'version': torch.__version__, "
            "'cuda': getattr(torch.version, 'cuda', None)}\n"
            "except Exception as exc:\n"
            "    out = {'error': type(exc).__name__}\n"
            "print(json.dumps(out))\n"
        )
        try:
            completed = _run([str(python), "-c", code], timeout=180)
        except (OSError, subprocess.SubprocessError) as exc:
            return {"error": type(exc).__name__}
        if completed.returncode != 0:
            return {"error": "import 退出码 {0}".format(completed.returncode)}
        try:
            state = json.loads((completed.stdout or "").strip() or "{}")
        except ValueError:
            return {"error": "版本输出不可解析"}
        return state if isinstance(state, dict) else {"error": "版本输出不可解析"}

    # -- venv creation -----------------------------------------------------
    def create_venv(self, step_id: str) -> Path:
        """Create the venv itself (idempotent: an existing venv is reused)."""
        python = self._venv_python(step_id)
        if python.is_file():
            return python
        directory = self._venv_dir(step_id)
        # T-042: the venv lives under ``<runtime_root>``; a denied mkdir is an
        # install-dir problem and must name that directory, not a venv error.
        try:
            directory.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            denied = map_write_error(directory, exc, log_path=self.log_path)
            if denied is not None:
                raise denied from exc
            raise
        try:
            completed = _run(
                [str(self.python_exe), "-m", "venv", str(directory)], timeout=600
            )
        except OSError as exc:
            denied = map_write_error(directory, exc, log_path=self.log_path)
            if denied is not None:
                raise denied from exc
            raise
        if completed.returncode != 0 or not python.is_file():
            if _stderr_is_write_denied(completed.stderr or completed.stdout):
                # The ACL refused the venv's own file writes (denied marker text)
                # even though the parent mkdir succeeded.
                raise readonly_write_error(
                    directory,
                    None,
                    log_path=self.log_path,
                )
            raise BootstrapError(
                "venv_create_failed",
                "无法创建虚拟环境 {0}（退出码 {1}）：{2}".format(
                    directory, completed.returncode, _tail(completed.stderr)
                ),
                self.log_path,
            )
        self.log(step_id, "venv_created", path=str(directory))
        return python

    # -- pip ---------------------------------------------------------------
    def _pip(
        self,
        python: Path,
        args: Sequence[str],
        step_id: str,
        extra_constraint: Optional[Path] = None,
    ) -> subprocess.CompletedProcess:
        # T-042: the pip cache belongs to the runtime root (``cache/pip``) and is
        # created -- hence its write permission proven -- before pip starts, so a
        # read-only install dir fails as ``install_dir_readonly`` with the real
        # path instead of a bare PermissionError deep inside pip.  Never exported
        # as a global ``PIP_CACHE_DIR``: only this installer's argv is scoped.
        cache_dir = ensure_writable_dir(self.pip_cache_dir(), log_path=self.log_path)
        command = [
            str(python),
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            # Every pip install of every venv carries the T-044 constraints, so
            # no isolated build env can pick setuptools>=81.  ``--constraint``
            # stays before ``*args`` on purpose: pip parses it as an option, and
            # the frozen order makes the command assertable.
            *runtime_constraint_args(),
            # T-042: scoped cache directory, immediately after the constraint and
            # still *before* the requirement list (both options stay assertable).
            "--cache-dir",
            str(cache_dir),
        ]
        if extra_constraint is not None:
            # Only the torch pass gets the cu124 pins: they need the official
            # torch index, which no other pass has.
            command += ["--constraint", str(extra_constraint)]
        # Mirror fallbacks on *every* pass.  The primary index can answer pip
        # with 403 while plain HTTP clients still get 200 (Tsinghua), which
        # leaves pip without a single candidate; the extras make that an
        # outage of one mirror instead of a failed install.  They are only
        # extra indexes: the pass's own ``--index-url`` still wins for pinned
        # requirements (the torch pass also pins torch==2.6.0+cu124 through its
        # constraint file, and ``==2.6.0+cu124`` cannot match a plain 2.6.0
        # wheel from PyPI/Aliyun), so torch resolution is not hijacked.
        declared_indexes = {
            args[index + 1]
            for index, token in enumerate(args[:-1])
            if token in ("--index-url", "-i")
        }
        for fallback in PYPI_FALLBACK_INDEXES:
            if fallback in declared_indexes:
                continue
            command += ["--extra-index-url", fallback]
        command += list(args)
        # ``--constraint`` does not reach PEP 517 build isolation (pip's
        # build_env subprocess reads no CLI constraints), but the isolated build
        # is a pip child process, so it inherits PIP_CONSTRAINT from the env.
        # Both names point at the *same* single file (T-044): the torch pins are
        # never exported here, because isolation builds no torch.
        constraint_file = runtime_constraints_file()
        pip_env = dict(os.environ)
        pip_env["PIP_CONSTRAINT"] = str(constraint_file)
        self.log(
            step_id,
            "pip_command",
            command=command,
            pip_constraint=str(constraint_file),
            pip_cache=str(cache_dir),
            extra_constraint=str(extra_constraint) if extra_constraint else None,
        )
        return _run(command, timeout=7200, env=pip_env)

    def install_venv(self, step_id: str, tracker: Optional[ProgressTracker] = None) -> Dict[str, Any]:
        """Create + install one runtime venv; resumable and retried."""
        tracker = tracker or self.tracker
        spec = VENV_SPECS[step_id]
        title = spec["title"]
        tracker.step_start(step_id, "准备{0}".format(title))

        ready, reason = self.venv_installed(step_id)
        if ready:
            tracker.step_done(step_id, "{0}：{1}".format(title, reason))
            return {"step_id": step_id, "status": "skipped", "detail": reason}

        python = self.create_venv(step_id)
        tracker.step_progress(step_id, 0.1, "{0}：venv 就绪，开始安装依赖".format(title))

        packages = list(spec["packages"])
        has_torch = bool(spec["torch"])
        index: Optional[Dict[str, Any]] = None
        if has_torch:
            # torch first: the package pass pulls a bare ``torch`` through
            # conformer / x-transformers, and the mirror would hand it the
            # newest CPU wheel.  Preinstalling the cu124 build makes every
            # later resolver see torch 2.6.0+cu124 as already satisfied.
            index = self.torch_index(step_id)
            self._install_packages(
                step_id,
                python,
                list(spec["torch"]),
                tracker,
                0.1,
                0.55,
                index_url=index["index_url"],
                extra_args=("--extra-index-url", index["extra_index_url"]),
                extra_constraint=(
                    None
                    if index["fallback"]
                    else torch_constraints_file(self.runtime_root / "cache")
                ),
                note="torch 源：{0}；依赖兜底：{1}{2}".format(
                    index["index_url"],
                    index["extra_index_url"],
                    "（官方源不可达，已回退默认 PyPI）" if index["fallback"] else "",
                ),
            )
            torch_state = self._report_torch_build(step_id, python, tracker, title, index)
        else:
            torch_state = {}
        if packages:
            self._install_packages(
                step_id,
                python,
                packages,
                tracker,
                0.55 if has_torch else 0.1,
                0.9,
            )

        probe = self._probe_imports(python, spec, step_id)
        if not probe["ok"]:
            raise BootstrapError(
                "venv_verify_failed",
                "{0} 依赖装完但导入校验失败：{1}".format(title, probe["detail"]),
                self.log_path,
            )
        marker = {
            "step_id": step_id,
            "fingerprint": requirements_fingerprint(spec),
            "index_url": PYPI_INDEX_URL,
            "torch_index": self._torch_index["index_url"] if self._torch_index else None,
            "torch_build": TORCH_BUILD_TAG if has_torch else None,
            "torch_fallback": bool(index["fallback"]) if index else False,
            "torch_version": torch_state.get("version"),
            "torch_cuda": torch_state.get("cuda"),
            "created_at": _now_iso(),
            "python": str(python),
        }
        marker_path = self._marker_path(step_id)
        try:
            marker_path.write_text(
                json.dumps(marker, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
        except OSError as exc:
            # T-042: the marker lives inside the venv under ``runtime_root``; a
            # denied write there is the install-dir ACL, not a marker bug.
            denied = map_write_error(marker_path, exc, log_path=self.log_path)
            if denied is not None:
                raise denied from exc
            raise
        tracker.step_done(step_id, "{0}：依赖安装完成".format(title))
        return {"step_id": step_id, "status": "installed", "detail": probe["detail"]}

    def _report_torch_build(
        self,
        step_id: str,
        python: Path,
        tracker: ProgressTracker,
        title: str,
        index: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Log the installed CUDA build so a CPU wheel can never pass silently."""
        state = self._torch_state(python)
        ok = torch_build_ok(state)
        summary = describe_torch_build(state)
        self.log(
            step_id,
            "torch_build",
            ok=ok,
            version=state.get("version"),
            cuda=state.get("cuda"),
            error=state.get("error"),
            index_url=index["index_url"],
            fallback=index["fallback"],
        )
        tracker.step_progress(step_id, 0.55, "{0}：{1}".format(title, summary))
        if ok or index["fallback"]:
            # A fallback run downloads CPU torch from PyPI; that is the
            # documented degraded path, not a silent success.
            return state
        raise BootstrapError(
            "torch_cuda_missing",
            "torch 未安装为 {0} 构建：{1}；请检查 {2} 的访问后重试".format(
                TORCH_BUILD_TAG, summary, index["index_url"]
            ),
            self.log_path,
        )

    def _install_packages(
        self,
        step_id: str,
        python: Path,
        packages: Sequence[str],
        tracker: ProgressTracker,
        start: float,
        end: float,
        *,
        extra_args: Sequence[str] = (),
        note: str = "",
        index_url: str = PYPI_INDEX_URL,
        extra_constraint: Optional[Path] = None,
    ) -> None:
        base_args = ["--index-url", index_url, "--prefer-binary", *extra_args, *packages]
        attempts = self.pip_retries + 1
        last: Optional[subprocess.CompletedProcess] = None
        for attempt in range(1, attempts + 1):
            tracker.step_progress(
                step_id,
                start + (end - start) * min(0.9, (attempt - 1) / max(1, attempts)),
                "安装 {0} 个依赖（第 {1}/{2} 次）{3}".format(
                    len(packages), attempt, attempts, ("；" + note) if note else ""
                ),
            )
            completed = self._pip(python, base_args, step_id, extra_constraint)
            if completed.returncode == 0:
                self.log(step_id, "pip_ok", attempt=attempt, packages=list(packages))
                return
            last = completed
            excerpt = _tail(completed.stderr or completed.stdout)
            self.log(
                step_id,
                "pip_failed",
                attempt=attempt,
                returncode=completed.returncode,
                tail=excerpt,
            )
            if attempt < attempts:
                tracker.step_progress(
                    step_id,
                    start + (end - start) * min(0.9, attempt / max(1, attempts)),
                    "pip 安装失败，正在重试（{0}/{1}）：{2}".format(
                        attempt + 1, attempts, _tail(excerpt, limit=200)
                    ),
                )
        tail = _tail((last.stderr or last.stdout) if last else "")
        raise BootstrapError(
            "pip_install_failed",
            "依赖安装失败（已重试 {0} 次）：{1}".format(self.pip_retries, tail),
            self.log_path,
        )

    # -- torch index -------------------------------------------------------
    def torch_index(self, step_id: str = "runtime_asr") -> Dict[str, Any]:
        if self._torch_index is not None:
            return self._torch_index
        result = probe_torch_index(prober=self._probing)
        self._torch_index = result
        self.log(
            step_id,
            "torch_index_probe",
            index_url=result["index_url"],
            fallback=result["fallback"],
            extra_index_url=result["extra_index_url"],
            probes=result["probes"],
        )
        if result["probes"]:
            message = "torch 索引探测：" + "；".join(
                "{0} → {1}".format(item["url"], item["detail"]) for item in result["probes"]
            )
            if result["fallback"]:
                message += "；官方源不可达，torch 回退默认 PyPI {0}（依赖仍走 {1}）".format(
                    result["index_url"], result["extra_index_url"]
                )
            else:
                message += "；torch 走 {0}，依赖走 {1}（extra-index）".format(
                    result["index_url"], result["extra_index_url"]
                )
            self.tracker.emit(step_id, "progress", 0.0, message)
        return result


# ``pip`` names the failing requirement near the *top* of its log
# ("Collecting openai-whisper==20231117") and the error type at the *bottom*
# ("Preparing metadata (setup.py) ... error"), so a diagnostic excerpt must keep
# both ends.  The old tail-only slice (last 400 chars) dropped the package name
# and left the wizard with a meaningless last line.
TAIL_HEAD_CHARS = 1200
TAIL_TAIL_CHARS = 2800
TAIL_MAX_CHARS = TAIL_HEAD_CHARS + TAIL_TAIL_CHARS  # 4000
# Markers that must survive truncation even when pip buried them between the
# kept head and tail (a long resolution log can push the failing package to the
# middle); matched case-insensitively.
PIP_FAILURE_MARKERS: Tuple[str, ...] = (
    "collecting ",
    "preparing metadata",
    "no module named",
    "modulenotfounderror",
    "error:",
)


def _tail(text: str, limit: int = TAIL_MAX_CHARS, head_limit: int = TAIL_HEAD_CHARS) -> str:
    """Compact ``text`` keeping head *and* tail (never tail-only).

    ``limit`` is the total budget (default 4000 = 1200 head + 2800 tail); the
    default call sites keep passing only ``text``.  When the collapsed text is
    longer, the surviving ends are joined by ``…`` and any pip failure marker
    ("Collecting <pkg>", "Preparing metadata", "No module named", ...) that only
    exists in the dropped middle is spliced back in, so the excerpt always names
    the failing package *and* the error type while staying within ``limit``.
    """
    compact = " ".join((text or "").split())
    if len(compact) <= limit:
        return compact
    marker = " … "
    if limit <= len(marker) + 2:
        return compact[-limit:]
    budget = limit - len(marker)
    head_chars = min(head_limit, budget // 2)
    tail_chars = budget - head_chars
    head = compact[:head_chars]
    tail = compact[-tail_chars:]
    lowered = compact.lower()
    middle_end = len(compact) - tail_chars
    rescued: List[str] = []
    for token in PIP_FAILURE_MARKERS:
        if token in head.lower() or token in tail.lower():
            continue  # already visible in one of the kept ends
        position = lowered.find(token, head_chars, middle_end)
        if position < 0:
            continue
        window = compact[max(head_chars, position - 60):position + 120].strip()
        if window and window not in rescued:
            rescued.append(window)
        if len(rescued) >= 2:  # more windows than this cannot stay in budget
            break
    if not rescued:
        return head + marker + tail
    # Re-budget the tail so the rescued windows and their separators fit.
    tail_room = tail_chars - sum(len(window) + len(marker) for window in rescued)
    if tail_room <= 0:
        return (head + marker + marker.join(rescued))[:limit]
    return head + marker + marker.join(rescued) + marker + tail[-tail_room:]


def _missing_module(stderr: str) -> str:
    """Module name from a child's ``ModuleNotFoundError``, or ``""``.

    The probe imports every module in one child process, so the exit code alone
    cannot say *which* package is absent; the traceback can.
    """
    for line in reversed((stderr or "").splitlines()):
        marker = "No module named"
        if marker in line:
            return line.split(marker, 1)[1].strip().strip("'\"")
    return ""


def runtime_constraints_file() -> Path:
    """Absolute path of the shipped T-044 pip constraints (never skipped).

    ``server/runtime_constraints.txt`` is copied verbatim into the payload by
    the installer, so the path is resolved from ``__file__`` (cwd-free).  A
    missing file aborts the install with ``runtime_constraint_missing``: it is
    never replaced by inline text, a temp copy or a remote fetch.
    """
    if RUNTIME_CONSTRAINTS_PATH.is_file():
        return RUNTIME_CONSTRAINTS_PATH
    raise BootstrapError(
        "runtime_constraint_missing",
        "缺少 pip 约束文件 {0}；首装必须带 setuptools<81 约束，已中止".format(
            RUNTIME_CONSTRAINTS_PATH
        ),
    )


def runtime_constraint_args() -> List[str]:
    """``["--constraint", <file>]`` for every pip install (resolved from cwd-free path)."""
    return ["--constraint", str(runtime_constraints_file())]


def torch_constraints_file(fallback_dir: Optional[Path] = None) -> Path:
    """Path of the torch cu124 pins (torch pass only, official index only).

    A ``+cu124`` local version only resolves against the official cu124 index,
    so this file must never reach a mirror-only pip pass; when the shipped file
    is missing the same content is materialised in ``fallback_dir``.  T-042: the
    installer passes ``<runtime_root>/cache`` so this scoped temp file stays under
    the runtime root instead of the system temp directory.
    """
    if TORCH_CONSTRAINTS_PATH.is_file():
        return TORCH_CONSTRAINTS_PATH
    directory = (
        Path(fallback_dir).expanduser().absolute()
        if fallback_dir is not None
        else Path(tempfile.gettempdir())
    )
    fallback = directory / "studyhack-torch-constraints-{0}.txt".format(
        hashlib.sha256(TORCH_CONSTRAINTS_FALLBACK.encode("utf-8")).hexdigest()[:12]
    )
    try:
        ensure_writable_dir(directory)
        if not fallback.is_file() or fallback.read_text(encoding="utf-8") != TORCH_CONSTRAINTS_FALLBACK:
            fallback.write_text(TORCH_CONSTRAINTS_FALLBACK, encoding="utf-8")
    except OSError as exc:
        denied = map_write_error(fallback, exc)
        if denied is not None:
            raise denied from exc
        raise BootstrapError(
            "torch_constraints_missing",
            "缺少 torch 约束文件 {0}，且无法写入临时回退文件（{1}）：{2}".format(
                TORCH_CONSTRAINTS_PATH, type(exc).__name__, exc
            ),
            TORCH_CONSTRAINTS_PATH,
        ) from exc
    return fallback


# pip failure diagnostics go through ``_tail`` (head + tail, T-044): the
# package name sits near the top of pip's log and the error type at the bottom,
# so the old 400-char tail slice left the wizard with nothing usable.



# --------------------------------------------------------------------------
# models + default voice
# --------------------------------------------------------------------------

def workflow_repos(step_id: str) -> Tuple[str, ...]:
    return ASR_WORKFLOW_REPOS if step_id == "model_asr" else TTS_WORKFLOW_REPOS


def pip_cache_root(runtime_root: Path) -> Path:
    """``<runtime_root>/cache/pip`` -- the scoped pip cache (T-042).

    Single source of truth: the plan reports this path and ``_pip`` passes the
    same value as ``--cache-dir``, so the wizard, the log and the real command
    can never disagree.
    """
    return (Path(runtime_root) / PIP_CACHE_SUBDIR).expanduser().absolute()


def model_root(data_directory: Path, models_dir: Optional[Path] = None) -> Path:

    """Absolute model root (T-039): explicit ``models_dir`` wins, else data dir.

    An explicit root is the *sole* model root: the install layout passes
    ``--models-dir <install>\\models`` while voices/jobs stay in the data
    directory.  Without it the compatible default ``<data-dir>/models`` is kept;
    the source is never rewritten silently (no ``%APPDATA%`` fallback here).
    """
    root = Path(models_dir) if models_dir is not None else Path(data_directory) / "models"
    return root.expanduser().absolute()


# --------------------------------------------------------------------------
# model snapshot: huggingface_hub runs in ``runtime\server``, never here
# --------------------------------------------------------------------------
#
# The interpreter that runs *this* module is the bundled slim python from the
# install directory, which has no third-party packages at all.  ``huggingface_hub``
# only exists inside ``%APPDATA%\studyHack\runtime\server``, so importing it here
# would break every clean-machine install.  The parent therefore spawns the venv
# python as a child, forwards its progress events and hashes the files the child
# reports; the child does nothing but download.
HF_CHILD_FLAG = "--hf-snapshot"
HF_CHILD_PREFIX = "@@HF "
HF_CHILD_EXIT_HUB_MISSING = 3
HF_CHILD_EXIT_DOWNLOAD_FAILED = 4


def _child_report(report_path: Path, payload: Dict[str, Any]) -> None:
    """Write the child's result file atomically enough for a single reader."""
    try:
        Path(report_path).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    except OSError:
        pass


def _child_emit(payload: Dict[str, Any]) -> None:
    sys.stdout.write(HF_CHILD_PREFIX + json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _dir_bytes(directory: Path) -> int:
    total = 0
    for path in Path(directory).rglob("*"):
        try:
            if path.is_file() and not path.name.endswith(".incomplete"):
                total += path.stat().st_size
        except OSError:
            continue
    return total


def _matches_pattern(name: str, allow_patterns: Optional[Sequence[str]]) -> bool:
    if not allow_patterns:
        return True
    return any(fnmatch.fnmatch(name, pattern) for pattern in allow_patterns)


def _hf_target_bytes(
    repo_id: str, endpoint: str, allow_patterns: Optional[Sequence[str]]
) -> int:
    """Best-effort total size for the byte-level progress bar."""
    try:
        from huggingface_hub import HfApi  # child-only import

        info = HfApi(endpoint=endpoint).model_info(repo_id, files_metadata=True)
        total = 0
        for sibling in getattr(info, "siblings", None) or ():
            name = str(getattr(sibling, "rfilename", "") or "")
            if not name or name.startswith(".") or not _matches_pattern(name, allow_patterns):
                continue
            total += int(getattr(sibling, "size", 0) or 0)
        return total
    except Exception:  # noqa: BLE001 - progress stays indeterminate, download continues
        return 0


def hf_child_main(argv: Optional[Sequence[str]] = None) -> int:
    """Child entry point: executed by ``runtime\\server\\Scripts\\python.exe``."""
    import inspect

    parser = argparse.ArgumentParser(prog="runtime_bootstrap " + HF_CHILD_FLAG)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--dest", type=Path, required=True)
    parser.add_argument("--endpoint", default=HF_ENDPOINT_DEFAULT)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--allow-pattern", action="append", default=[])
    parser.add_argument("--poll", type=float, default=1.0)
    args = parser.parse_args(argv)

    destination = Path(args.dest)
    report: Dict[str, Any] = {
        "ok": False,
        "repo_id": args.repo,
        "endpoint": args.endpoint,
        "destination": str(destination),
        "files": [],
        "revision": None,
        "revision_source": None,
        "huggingface_hub": None,
        "code": None,
        "detail": None,
    }
    try:
        destination.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        # T-042: the model root is the only writable area for snapshots; a denied
        # create is reported to the parent, which raises ``install_dir_readonly``
        # with the absolute path (the child cannot import the error class chain).
        report["code"] = READONLY_INSTALL_CODE if _is_write_denied(exc) else "model_dir_unwritable"
        report["detail"] = "{0}: {1}".format(type(exc).__name__, exc)
        _child_report(args.report, report)
        return HF_CHILD_EXIT_DOWNLOAD_FAILED
    try:
        import huggingface_hub
        from huggingface_hub import snapshot_download
    except ImportError as exc:
        report["code"] = "huggingface_hub_missing"
        report["detail"] = type(exc).__name__
        _child_report(args.report, report)
        return HF_CHILD_EXIT_HUB_MISSING
    report["huggingface_hub"] = getattr(huggingface_hub, "__version__", None)

    os.environ["HF_ENDPOINT"] = args.endpoint
    patterns = list(args.allow_pattern)
    total = _hf_target_bytes(args.repo, args.endpoint, patterns)
    stop = threading.Event()

    def monitor() -> None:
        while not stop.wait(max(0.2, args.poll)):
            try:
                _child_emit(
                    {
                        "event": "bytes",
                        "repo_id": args.repo,
                        "bytes": _dir_bytes(destination),
                        "total": total,
                    }
                )
            except (OSError, ValueError):
                return

    _child_emit({"event": "start", "repo_id": args.repo, "total": total})
    thread = threading.Thread(target=monitor, name="hf-progress", daemon=True)
    thread.start()

    kwargs: Dict[str, Any] = {
        "repo_id": args.repo,
        "local_dir": str(destination),
        "endpoint": args.endpoint,
    }
    parameters = inspect.signature(snapshot_download).parameters
    if "resume_download" in parameters:
        kwargs["resume_download"] = True
    if patterns:
        kwargs["allow_patterns"] = patterns
    try:
        snapshot_download(**kwargs)
    except Exception as exc:  # noqa: BLE001 - the parent owns the user-facing error
        stop.set()
        report["code"] = "download_failed"
        report["detail"] = "{0}: {1}".format(type(exc).__name__, _tail(str(exc)))
        _child_report(args.report, report)
        return HF_CHILD_EXIT_DOWNLOAD_FAILED
    stop.set()
    thread.join(timeout=5.0)

    files: List[Dict[str, Any]] = []
    for path in sorted(destination.rglob("*")):
        try:
            if not path.is_file():
                continue
            relative = path.relative_to(destination).as_posix()
            if relative.startswith(".") or "/." in relative or relative == "manifest.json":
                continue
            files.append({"path": relative, "size": path.stat().st_size})
        except OSError:
            continue
    sha = None
    try:
        from huggingface_hub import HfApi

        info = HfApi(endpoint=args.endpoint).model_info(args.repo, revision="main")
        sha = getattr(info, "sha", None)
    except Exception:  # noqa: BLE001 - offline installs must still finish
        sha = None
    report.update(
        ok=True,
        files=files,
        revision=str(sha) if sha else None,
        revision_source="upstream" if sha else None,
    )
    _child_report(args.report, report)
    _child_emit(
        {
            "event": "done",
            "repo_id": args.repo,
            "bytes": _dir_bytes(destination),
            "total": total,
            "files": len(files),
        }
    )
    return 0


def _staging_file(directory: Path, *, suffix: str) -> Path:
    """``mkstemp`` inside the model-root staging dir (never ``%TEMP%``/cwd, T-042)."""
    try:
        fd, name = tempfile.mkstemp(prefix="studyhack-hf-", suffix=suffix, dir=str(directory))
    except OSError as exc:
        denied = map_write_error(Path(directory), exc)
        if denied is not None:
            raise denied from exc
        raise
    os.close(fd)
    return Path(name)


def snapshot_via_runtime_python(
    python: Path,
    repo_id: str,
    destination: Path,
    endpoint: str,
    allow_patterns: Optional[Sequence[str]] = None,
    *,
    on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """Download one repo with the venv python; the parent never imports hf.

    ``python`` must be ``runtime\\server\\Scripts\\python.exe``.  The returned
    report carries the files the child actually wrote plus the upstream revision,
    so both the manifest paths and the ``sha256`` come from real bytes on disk.
    """
    python = Path(python)
    if not python.is_file():
        raise BootstrapError(
            "runtime_not_installed",
            "模型下载需要先完成环境安装（缺少 {0}）。".format(python),
        )
    destination = Path(destination)
    # T-042: snapshot target and its staging files live under the model root; a
    # denied create names the absolute path instead of failing as a bare OSError.
    destination = ensure_writable_dir(destination)
    staging = ensure_writable_dir(destination.parent / MODEL_STAGING_DIRNAME)
    report_path = _staging_file(staging, suffix=".json")
    err_path = _staging_file(staging, suffix=".log")

    command = [
        str(python),
        str(Path(__file__).resolve()),
        HF_CHILD_FLAG,
        "--repo",
        repo_id,
        "--dest",
        str(destination),
        "--endpoint",
        endpoint,
        "--report",
        str(report_path),
    ]
    for pattern in list(allow_patterns or ()):
        command.extend(["--allow-pattern", pattern])
    env = dict(os.environ)
    env.update(
        {
            "HF_ENDPOINT": endpoint,
            "PYTHONIOENCODING": "utf-8",
            "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    popen_kwargs: Dict[str, Any] = {
        "stdout": subprocess.PIPE,
        "bufsize": 1,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "env": env,
        "cwd": str(destination),
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    returncode: Optional[int] = None
    tail = ""
    # stderr goes to a temp file: the child's tqdm bars would otherwise fill the
    # pipe and deadlock while the parent reads events from stdout.
    err_handle = open(err_path, "w+", encoding="utf-8", errors="replace")
    try:
        process = subprocess.Popen(command, stderr=err_handle, **popen_kwargs)
        assert process.stdout is not None
        for raw_line in process.stdout:
            line = raw_line.strip()
            if not line.startswith(HF_CHILD_PREFIX):
                continue
            try:
                event = json.loads(line[len(HF_CHILD_PREFIX):])
            except ValueError:
                continue
            if on_progress is not None:
                try:
                    on_progress(event)
                except Exception:  # noqa: BLE001 - progress must not kill the install
                    pass
        returncode = process.wait(timeout=7200)
        err_handle.flush()
        err_handle.seek(0)
        tail = _tail(err_handle.read())
    except subprocess.TimeoutExpired:
        process.kill()
        returncode = -1
        tail = "下载超时"
    finally:
        try:
            err_handle.close()
        except OSError:
            pass

    report: Dict[str, Any] = {}
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        report = {}
    finally:
        for temporary in (report_path, err_path):
            try:
                temporary.unlink()
            except OSError:
                pass
        try:
            # Best effort: keep the model root clean, never fail the download.
            staging.rmdir()
        except OSError:
            pass

    if returncode == HF_CHILD_EXIT_HUB_MISSING:
        raise BootstrapError(
            "huggingface_hub_missing",
            "运行时缺少 huggingface_hub，请先完成环境安装步骤。",
        )
    if report.get("code") == READONLY_INSTALL_CODE:
        # T-042: the child could not create the snapshot directory; name it here
        # so the code/message stay identical to every other denied write.
        raise readonly_write_error(destination)
    if returncode != 0 or not report.get("ok"):
        raise BootstrapError(
            "model_download_failed",
            "下载 {0} 失败（退出码 {1}）：{2}".format(
                repo_id, returncode, report.get("detail") or tail or "子进程无输出"
            ),
        )

    return report


def _model_files(
    directory: Path,
    reported: Optional[Sequence[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Hash what is on disk; ``reported`` limits it to the child's file list."""
    directory = Path(directory)
    if reported:
        paths = []
        for item in reported:
            relative = str(item.get("path") or "").replace("\\", "/")
            if not relative:
                continue
            candidate = directory / relative
            if candidate.is_file():
                paths.append(candidate)
        paths = sorted(paths)
    else:
        paths = [path for path in sorted(directory.rglob("*")) if path.is_file()]
    files: List[Dict[str, Any]] = []
    for path in paths:
        relative = path.relative_to(directory).as_posix()
        if relative.startswith(".") or "/." in relative:
            continue  # huggingface_hub bookkeeping (.cache/…), not model content
        if relative == "manifest.json":
            continue
        digest, size = sha256_file(path)
        files.append(
            {
                "path": relative,
                "size": size,
                "sha256": digest,
                "purpose": file_purpose(relative),
            }
        )
    return files


def _repo_revision(
    repo_id: str,
    endpoint: str,
    files: Sequence[Dict[str, Any]],
    revision: Optional[str] = None,
    revision_source: Optional[str] = None,
) -> Tuple[str, str]:
    """Use the upstream commit id the venv child reported, else a local marker.

    ``huggingface_hub`` is never imported here: the bundled python that runs this
    module has no third-party packages, so the API call belongs to the child.
    """
    if revision:
        return str(revision), str(revision_source or "upstream")
    digest = hashlib.sha256(
        json.dumps([[f["path"], f["size"], f["sha256"]] for f in files], sort_keys=True).encode(
            "utf-8"
        )
    ).hexdigest()
    return "local-{0}".format(digest[:16]), "local"


def build_model_manifest(
    directory: Path,
    repo_id: str,
    endpoint: str,
    files: Sequence[Dict[str, Any]],
    revision: Optional[str] = None,
    revision_source: Optional[str] = None,
) -> Dict[str, Any]:
    revision, revision_source = _repo_revision(
        repo_id, endpoint, files, revision, revision_source
    )
    total = sum(int(item["size"]) for item in files)
    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "revision": revision,
        "revision_source": revision_source,
        "platform": sys.platform,
        "generated_at": _now_iso(),
        "source": {"endpoint": endpoint, "repo_id": repo_id},
        "root": str(directory),
        "verification": "sha256 由本机对落盘字节实算（非上游抄录）",
        "file_count": len(files),
        "total_bytes": total,
        "files": list(files),
    }


class ModelDownloader:
    """Snapshot download + local SHA-256 manifest for one workflow step."""

    def __init__(self, bootstrap: RuntimeBootstrap):
        self.bootstrap = bootstrap

    def download(
        self,
        step_id: str,
        tracker: ProgressTracker,
        allow_patterns: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        endpoint = self.bootstrap.hf_endpoint
        repos = workflow_repos(step_id)
        models_dir = self.bootstrap.models_root
        # huggingface_hub lives in runtime\server only; this process is the
        # bundled slim python, so the download runs there, not here.
        venv_python = self.bootstrap.server_python()
        if not venv_python.is_file():
            raise BootstrapError(
                "runtime_not_installed",
                "模型下载需要先完成环境安装（缺少 {0}）；请先安装服务端运行时。".format(
                    venv_python
                ),
                self.bootstrap.log_path,
            )
        tracker.step_start(step_id, "从 {0} 获取 {1} 个仓库".format(endpoint, len(repos)))
        written: List[Dict[str, Any]] = []
        for position, repo_id in enumerate(repos, start=1):
            name = MODEL_DIR_NAMES[repo_id]
            destination = models_dir / name
            fraction = (position - 1) / len(repos)
            if destination.is_dir() and (destination / "manifest.json").is_file():
                try:
                    existing = json.loads(
                        (destination / "manifest.json").read_text(encoding="utf-8")
                    )
                except (OSError, ValueError):
                    existing = {}
                if existing.get("files") and existing.get("source", {}).get("endpoint"):
                    tracker.step_progress(
                        step_id, fraction, "{0} 已下载并校验，跳过".format(name)
                    )
                    written.append(
                        {
                            "repo_id": repo_id,
                            "name": name,
                            "status": "cached",
                            "manifest": str(destination / "manifest.json"),
                        }
                    )
                    continue
            tracker.step_progress(
                step_id,
                fraction,
                "下载 {0}（{1}/{2}）".format(name, position, len(repos)),
            )

            def forward(
                event: Dict[str, Any],
                _name: str = name,
                _base: float = fraction,
                _pos: int = position,
            ) -> None:
                """Republish the child's progress; the payload stays seven keys."""
                kind = str(event.get("event") or "")
                if kind == "start":
                    return
                total = int(event.get("total") or 0)
                got = int(event.get("bytes") or 0)
                if kind == "done":
                    tracker.step_progress(
                        step_id,
                        (_pos) / len(repos),
                        "{0} 下载完成，正在本地校验".format(_name),
                    )
                    return
                if total > 0:
                    ratio = min(1.0, max(0.0, got / float(total)))
                    message = "下载 {0}：{1:.0f}/{2:.0f} MB".format(
                        _name, got / 1e6, total / 1e6
                    )
                else:
                    ratio = 0.0
                    message = "下载 {0}：已获取 {1:.0f} MB".format(_name, got / 1e6)
                tracker.step_progress(step_id, _base + 0.9 * ratio / len(repos), message)

            try:
                report = snapshot_via_runtime_python(
                    venv_python,
                    repo_id,
                    destination,
                    endpoint,
                    allow_patterns,
                    on_progress=forward,
                )
            except BootstrapError:
                raise
            except Exception as exc:  # noqa: BLE001 - network errors are expected
                raise BootstrapError(
                    "model_download_failed",
                    "下载 {0} 失败（{1}）；已下载分片会保留，可重试续传。".format(
                        repo_id, type(exc).__name__
                    ),
                    self.bootstrap.log_path,
                ) from exc
            self.bootstrap.log(
                step_id,
                "hf_child",
                python=str(venv_python),
                huggingface_hub=report.get("huggingface_hub"),
                repo_id=repo_id,
                endpoint=report.get("endpoint"),
            )
            files = _model_files(destination, report.get("files") or None)
            if not files:
                raise BootstrapError(
                    "model_empty",
                    "{0} 下载完成但目录为空，请重试。".format(repo_id),
                    self.bootstrap.log_path,
                )
            manifest = build_model_manifest(
                destination,
                repo_id,
                endpoint,
                files,
                revision=report.get("revision"),
                revision_source=report.get("revision_source"),
            )
            manifest_path = destination / "manifest.json"
            try:
                manifest_path.write_text(
                    json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                )
            except OSError as exc:
                # T-042: the manifest is part of the model payload; a denied write
                # names the model root instead of a bare PermissionError.
                denied = map_write_error(manifest_path, exc, log_path=self.bootstrap.log_path)
                if denied is not None:
                    raise denied from exc
                raise
            self.bootstrap.log(
                step_id,
                "model_manifest",
                repo_id=repo_id,
                revision=manifest["revision"],
                file_count=manifest["file_count"],
                total_bytes=manifest["total_bytes"],
                manifest=str(destination / "manifest.json"),
            )
            written.append(
                {
                    "repo_id": repo_id,
                    "name": name,
                    "status": "downloaded",
                    "revision": manifest["revision"],
                    "revision_source": manifest["revision_source"],
                    "file_count": manifest["file_count"],
                    "total_bytes": manifest["total_bytes"],
                    "manifest": str(destination / "manifest.json"),
                }
            )
        tracker.step_done(
            step_id,
            "模型就绪：{0}".format("、".join(item["name"] for item in written)),
        )
        return {"step_id": step_id, "status": "downloaded", "repos": written}


def ensure_voice_prompt(
    project_root: Path,
    data_directory: Path,
    tracker: Optional[ProgressTracker] = None,
    step_id: str = "model_tts",
) -> Dict[str, Any]:
    """Copy the bundled ``voice_odette`` prompt into the data directory."""
    source = Path(project_root) / "server" / "tts" / VOICE_ID
    destination = Path(data_directory) / "voices" / VOICE_ID
    result: Dict[str, Any] = {"voice_id": VOICE_ID, "destination": str(destination), "files": []}
    for relative, minimum in (
        ("prompt.wav", VOICE_PROMPT_MIN_BYTES),
        ("prompt.lab", VOICE_LAB_MIN_BYTES),
    ):
        src = source / relative
        dst = destination / relative
        if not src.is_file():
            raise BootstrapError(
                "voice_source_missing",
                "安装包缺少内置音色文件 server/tts/{0}/{1}。".format(VOICE_ID, relative),
            )
        if not dst.is_file() or dst.stat().st_size != src.stat().st_size:
            destination.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            if tracker is not None:
                tracker.step_progress(step_id, 0.95, "已复制默认音色 {0}".format(relative))
        size = dst.stat().st_size
        if size < minimum:
            raise BootstrapError(
                "voice_prompt_too_small",
                "默认音色 {0} 仅 {1} 字节（至少 {2}）。".format(relative, size, minimum),
            )
        digest, _ = sha256_file(dst)
        result["files"].append(
            {"path": relative, "size": size, "sha256": digest, "purpose": "audio_prompt"}
        )
    manifest = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "revision": "local-{0}".format(
            hashlib.sha256(
                json.dumps(result["files"], sort_keys=True).encode("utf-8")
            ).hexdigest()[:16]
        ),
        "revision_source": "local",
        "platform": sys.platform,
        "generated_at": _now_iso(),
        "source": {"endpoint": "bundled", "repo_id": "server/tts/{0}".format(VOICE_ID)},
        "verification": "sha256 由本机对落盘字节实算",
        "file_count": len(result["files"]),
        "total_bytes": sum(item["size"] for item in result["files"]),
        "files": result["files"],
    }
    (destination / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    result["manifest"] = str(destination / "manifest.json")
    return result


# --------------------------------------------------------------------------
# plan / consent / run
# --------------------------------------------------------------------------

STEP_TITLES = {
    "runtime_server": "服务端运行时与服务端依赖",
    "runtime_asr": "ASR 运行时环境",
    "runtime_tts": "TTS 运行时环境",
    "model_asr": "ASR 与强制对齐模型",
    "model_tts": "TTS 模型与默认音色",
}
ALL_STEPS: Tuple[str, ...] = RUNTIME_STEPS + MODEL_STEPS


def _step_target(
    step_id: str,
    runtime_root: Path,
    data_directory: Path,
    models_root: Optional[Path] = None,
) -> Path:
    if step_id in RUNTIME_STEPS:
        return runtime_root / VENV_SPECS[step_id]["dirname"]
    # T-039: model steps write under the model root (``models_root / <repo>``);
    # the default voice is NOT moved here, it stays ``data_directory/voices``.
    root = Path(models_root) if models_root is not None else model_root(data_directory)
    return root / MODEL_DIR_NAMES[workflow_repos(step_id)[0]]


def _step_commands(step_id: str) -> List[str]:
    if step_id in RUNTIME_STEPS:
        spec = VENV_SPECS[step_id]
        commands = ["<python> -m venv {0}".format(spec["dirname"])]
        if spec["torch"]:
            # torch/cu124 goes first: the package pass must not resolve torch.
            commands.append(
                "<venv-python> -m pip install --index-url <probed-torch-index> --extra-index-url {0} --constraint <server>/constraints-torch.txt {1}".format(
                    PYPI_INDEX_URL, " ".join(spec["torch"])
                )
            )
        if spec["packages"]:
            commands.append(
                "<venv-python> -m pip install --index-url {0} {1}".format(
                    PYPI_INDEX_URL, " ".join(spec["packages"][:3]) + " …"
                )
            )
        return commands
    endpoint = HF_ENDPOINT_DEFAULT
    return [
        "HF_ENDPOINT={0} snapshot_download(<repo>)".format(endpoint)
        for _ in workflow_repos(step_id)
    ]


def _runtime_step_ready(step_id: str, runtime_root: Path) -> bool:
    """Plan-only readiness hint for the wizard's environment self-check (②).

    ``ready`` answers "the venv looks installed": the venv python exists and the
    marker fingerprint still matches the current ``VENV_SPECS`` entry.

    It is a **hint only** and is *not* the full availability reported by
    :meth:`RuntimeBootstrap.venv_installed`, which additionally spawns the venv
    python for the torch-build check and an imports probe (1-3 s per step, heavy
    imports).  Those probes stay in the step-3 install flow so that generating
    the plan never spawns three interpreters; a false ``ready=False`` only makes
    the wizard say "运行时环境未安装，将在第 3 步创建", and the installer still
    decides per step through ``venv_installed``.

    Any marker that cannot be read/parsed, or any spec that cannot be hashed,
    means ``ready=False`` (fail closed, never raise).
    """
    spec = VENV_SPECS[step_id]
    venv_dir = runtime_root / spec["dirname"]
    if os.name == "nt":
        python = venv_dir / "Scripts" / "python.exe"
    else:
        python = venv_dir / "bin" / "python"
    if not python.is_file():
        return False
    try:
        recorded = json.loads((venv_dir / MARKER_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(recorded, dict):
        return False
    try:
        return recorded.get("fingerprint") == requirements_fingerprint(spec)
    except (KeyError, TypeError, ValueError):
        return False


def build_plan(
    project_root: Optional[Path] = None,
    data_directory: Optional[Path] = None,
    runtime_root: Optional[Path] = None,
    python_exe: Optional[Path] = None,
    steps: Optional[Sequence[str]] = None,
    models_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Read-only, network-free plan.  Safe to call before consent."""
    root = Path(project_root) if project_root else DEFAULT_PROJECT_ROOT
    data = Path(data_directory) if data_directory else Path.home() / "studyHack"
    runtime = Path(runtime_root) if runtime_root else default_runtime_root()
    models = model_root(data, models_dir)
    models_source = "cli" if models_dir is not None else "data_dir"
    pip_cache = pip_cache_root(runtime)
    python = Path(python_exe) if python_exe else resolve_bootstrap_python(root)
    python = python.expanduser().resolve()
    selected = tuple(steps) if steps else ALL_STEPS
    entries = []
    for step_id in selected:
        spec = VENV_SPECS.get(step_id, {})
        entry = {
            "step_id": step_id,
            "title": STEP_TITLES[step_id],
            "target": str(_step_target(step_id, runtime, data, models)),
            "writes": "runtime_root" if step_id in RUNTIME_STEPS else "models_root",
            "estimated_bytes": STAGE_BYTES.get(step_id),
            "workflow": "asr" if step_id == "model_asr" else (
                "tts" if step_id == "model_tts" else "runtime"
            ),
            "source": {
                "status": "configured",
                "index_url": PYPI_INDEX_URL if step_id in RUNTIME_STEPS else None,
                "torch_index": {
                    "primary": list(TORCH_INDEX_CANDIDATES),
                    "fallback": DEFAULT_PYPI_INDEX,
                    "extra_index_url": PYPI_INDEX_URL,
                }
                if spec.get("torch")
                else None,
                "hf_endpoint": HF_ENDPOINT_DEFAULT if step_id in MODEL_STEPS else None,
                "sha256": "download-then-compute (本地实算)",
            },
            "commands": _step_commands(step_id),
        }
        if step_id in RUNTIME_STEPS:
            # Additive field for the ② environment self-check: "is this venv
            # already installed?"  Lightweight hint (venv python + marker
            # fingerprint), NOT the full `venv_installed` verdict — torch build
            # and import probes belong to the step-3 install flow, so the plan
            # stays a fast, network-free read.  Model steps get no such field.
            entry["ready"] = _runtime_step_ready(step_id, runtime)
        entries.append(entry)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "steps": [entry["step_id"] for entry in entries],
        "index_url": PYPI_INDEX_URL,
        "hf_endpoint": HF_ENDPOINT_DEFAULT,
        "torch_candidates": list(TORCH_INDEX_CANDIDATES),
        "torch_fallback": DEFAULT_PYPI_INDEX,
        "runtime_root": str(runtime),
        "data_directory": str(data),
        "models_root": str(models),
        "models_root_source": models_source,
        # T-042: the scoped pip cache actually passed to ``_pip`` (same value).
        "pip_cache": str(pip_cache),
        "python": str(python),
    }
    digest = hashlib.sha256(
        json.dumps(payload, ensure_ascii=True, sort_keys=True).encode("utf-8")
    ).hexdigest()
    return {
        "schema_version": SCHEMA_VERSION,
        "plan_id": "plan-" + digest[:16],
        "generated_at": _now_iso(),
        "project_root": str(root),
        "data_directory": str(data),
        # T-039: two independent roots for the installer's per-volume preflight
        # (runtime/runtime_root is unchanged; models is new).
        "models_root": str(models),
        "models_root_source": models_source,
        "runtime_root": str(runtime),
        # T-042: pip cache path, so the wizard can show the real write location.
        "pip_cache": str(pip_cache),
        "python": str(python),
        "read_only": True,
        "requires_consent": True,
        "executable": True,
        "index_url": PYPI_INDEX_URL,
        "hf_endpoint": HF_ENDPOINT_DEFAULT,
        "steps": entries,
        "steps_total": len(entries),
    }


def resolve_bootstrap_python(project_root: Path) -> Path:
    configured = (os.environ.get("STUDYHACK_BOOTSTRAP_PYTHON") or "").strip()
    if configured:
        return Path(configured).expanduser()
    bundled = Path(project_root) / "python" / "python.exe"
    if bundled.is_file():
        return bundled
    return Path(sys.executable)


def check_consent(plan_id: str, accepted: bool, expected_plan_id: str) -> None:
    if accepted is not True:
        raise ConsentError(
            "consent_not_accepted",
            "安装/下载需要用户显式同意（accepted=true）；本次未执行任何写操作。",
        )
    supplied = str(plan_id or "").strip()
    if not supplied:
        raise ConsentError("plan_id_missing", "缺少 plan_id；本次未执行任何写操作。")
    if supplied != expected_plan_id:
        raise ConsentError(
            "plan_id_mismatch",
            "plan_id 与当前计划不一致；请重新读取计划后再次同意。",
        )


class InstallRun:
    """One consented run: disk pre-flight, venvs, models, voice."""

    def __init__(self, bootstrap: RuntimeBootstrap, plan: Dict[str, Any]):
        self.bootstrap = bootstrap
        self.plan = plan
        self.cancelled = False

    def execute(
        self,
        steps: Sequence[str],
        allow_patterns: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        bootstrap = self.bootstrap
        tracker = ProgressTracker(bootstrap.run_id, steps, bootstrap._emit)
        tracker.log_path = bootstrap.log_path
        bootstrap.tracker = tracker

        def fail(
            step_id: str,
            failure: BootstrapError,
            *,
            executed: bool,
            results: Optional[Sequence[Dict[str, Any]]] = None,
        ) -> Dict[str, Any]:
            """Report a failure without letting a read-only log sink mask it."""
            try:
                tracker.step_error(step_id, "{0}（{1}）".format(failure.message, failure.code))
                bootstrap.log(step_id, "step_error", **failure.as_dict())
            except BootstrapError as log_exc:
                # The sink itself is read-only; that IS the install-dir failure.
                failure = log_exc
            return {
                "run_id": bootstrap.run_id,
                "status": "failed",
                "code": failure.code,
                "message": failure.message,
                "log_path": str(failure.log_path or bootstrap.log_path),
                "retryable": True,
                "results": list(results or []),
                "executed": executed,
            }

        # T-042: create --- and thereby prove writable --- the log sink once,
        # before any step, and log the real write paths.  A read-only install dir
        # fails here as ``install_dir_readonly`` naming the absolute path.
        try:
            bootstrap.ensure_runtime_layout()
        except BootstrapError as exc:
            tracker.write_error = exc  # never raise a second time while reporting
            tracker.step_start(steps[0], "检查安装目录写入权限")
            return fail(steps[0], exc, executed=False)

        paths = {
            step_id: _step_target(
                step_id,
                bootstrap.runtime_root,
                bootstrap.data_directory,
                bootstrap.models_root,
            )
            for step_id in steps
        }
        # T-039: state the model root once per run (plan carries the same
        # pair); the source is never rewritten silently.
        try:
            bootstrap.log(
                "bootstrap",
                "models_root",
                root=str(bootstrap.models_root),
                source=bootstrap.models_root_source,
            )
        except BootstrapError as exc:
            return fail(steps[0], exc, executed=False)
        disk = check_disk_for(paths, steps, bootstrap._free)
        try:
            bootstrap.log("disk", "disk_precheck", ok=disk["ok"], volumes=disk["volumes"])
        except BootstrapError as exc:
            return fail(steps[0], exc, executed=False)
        if not disk["ok"]:
            message = "磁盘空间不足：" + describe_disk_failure(disk)
            tracker.step_start(steps[0], "磁盘空间预检")
            tracker.step_error(steps[0], message)
            return {
                "run_id": bootstrap.run_id,
                "status": "failed",
                "code": "disk_insufficient",
                "message": message,
                "detail": disk,
                "retryable": True,
                "log_path": str(bootstrap.log_path),
                "executed": False,
            }

        results: List[Dict[str, Any]] = []
        if any(step in RUNTIME_STEPS for step in steps) and not bootstrap.python_exe.is_file():
            message = "未找到内置 Python：{0}".format(bootstrap.python_exe)
            tracker.step_start(steps[0], "检查内置 Python")
            tracker.step_error(steps[0], message)
            return {
                "run_id": bootstrap.run_id,
                "status": "failed",
                "code": "python_missing",
                "message": message,
                "retryable": False,
                "log_path": str(bootstrap.log_path),
                "executed": False,
            }
        for step_id in steps:
            if self.cancelled:
                tracker.step_error(step_id, "安装已取消")
                return {
                    "run_id": bootstrap.run_id,
                    "status": "cancelled",
                    "results": results,
                    "log_path": str(bootstrap.log_path),
                    "executed": True,
                }
            try:
                if step_id in RUNTIME_STEPS:
                    results.append(bootstrap.install_venv(step_id, tracker))
                else:
                    downloader = ModelDownloader(bootstrap)
                    results.append(downloader.download(step_id, tracker, allow_patterns))
                    if step_id == "model_tts":
                        voice = ensure_voice_prompt(
                            bootstrap.project_root, bootstrap.data_directory, tracker, step_id
                        )
                        results.append({"step_id": "model_tts:voice", **voice})
            except BootstrapError as exc:
                return fail(step_id, exc, executed=True, results=results)
            except Exception as exc:  # noqa: BLE001 - must stay machine-readable
                failure = BootstrapError(
                    "unexpected_error",
                    "安装步骤意外失败（{0}）；详见日志。".format(type(exc).__name__),
                    bootstrap.log_path,
                )
                try:
                    tracker.step_error(step_id, "未预期错误（{0}）".format(type(exc).__name__))
                    bootstrap.log(step_id, "step_crash", error=type(exc).__name__)
                except BootstrapError as log_exc:
                    failure = log_exc
                return {
                    "run_id": bootstrap.run_id,
                    "status": "failed",
                    "code": failure.code,
                    "message": failure.message,
                    "log_path": str(failure.log_path or bootstrap.log_path),
                    "retryable": True,
                    "results": results,
                    "executed": True,
                }
        return {
            "run_id": bootstrap.run_id,
            "status": "succeeded",
            "results": results,
            "log_path": str(bootstrap.log_path),
            "torch_index": (bootstrap._torch_index or {}).get("index_url"),
            "executed": True,
        }


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass


def _emit_json(payload: Any) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False))
    sys.stdout.write("\n")
    sys.stdout.flush()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="runtime_bootstrap",
        description="DubStudio T-035 consented runtime install and model download executor",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--plan-json", action="store_true", help="print the read-only plan")
    mode.add_argument("--install", action="store_true", help="execute after explicit consent")
    parser.add_argument("--plan-id", default="", help="plan id echoed from --plan-json")
    parser.add_argument("--accepted", action="store_true", help="explicit consent")
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="voices/jobs data root; models default to <data-dir>/models",
    )
    parser.add_argument(
        "--models-dir",
        type=Path,
        default=None,
        help=(
            "explicit model root (install layout: <install>\\models); when given "
            "it is the ONLY model root -- voices/jobs stay under --data-dir"
        ),
    )
    parser.add_argument("--runtime-root", type=Path, default=None, help="runtime venv root")
    parser.add_argument("--project-root", type=Path, default=None, help="bundled source root")
    parser.add_argument("--python", type=Path, default=None, help="bundled python executable")
    parser.add_argument(
        "--steps",
        default="",
        help="comma separated subset of: " + ",".join(ALL_STEPS),
    )
    parser.add_argument(
        "--allow-patterns",
        default="",
        help=(
            "diagnostic/verification only: restrict the snapshot to these glob "
            "patterns (comma separated); consent gate unchanged"
        ),
    )
    return parser


def _parse_steps(raw: str) -> Tuple[str, ...]:
    if not (raw or "").strip():
        return ALL_STEPS
    selected = tuple(part.strip() for part in raw.split(",") if part.strip())
    unknown = [step for step in selected if step not in ALL_STEPS]
    if unknown:
        raise ValueError("unknown steps: " + ",".join(unknown))
    return selected


def _parse_patterns(raw: str) -> Tuple[str, ...]:
    return tuple(part.strip() for part in (raw or "").split(",") if part.strip())


def main(argv: Optional[Sequence[str]] = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] == HF_CHILD_FLAG:
        # Internal child mode: the venv python downloads, this process never does.
        return hf_child_main(raw[1:])
    args = build_parser().parse_args(raw)
    _configure_stdio()
    try:
        steps = _parse_steps(args.steps)
    except ValueError as exc:
        _emit_json({"status": "error", "code": "invalid_steps", "message": str(exc)})
        return 2
    project_root = args.project_root or DEFAULT_PROJECT_ROOT
    plan = build_plan(
        project_root,
        args.data_dir,
        args.runtime_root,
        args.python,
        steps,
        args.models_dir,
    )
    if args.plan_json or not args.install:
        _emit_json(plan)
        return 0

    emit = _emit_json
    bootstrap = RuntimeBootstrap(
        Path(plan["python"]),
        Path(plan["data_directory"]),
        Path(plan["runtime_root"]),
        # Same source as the plan: an explicit --models-dir is NOT re-derived
        # from plan["models_root"], so "cli" vs "data_dir" stays truthful.
        models_dir=args.models_dir,
        project_root=Path(plan["project_root"]),
        emit=emit,
    )
    try:
        check_consent(args.plan_id, args.accepted, plan["plan_id"])
    except ConsentError as exc:
        _emit_json({"event": "error", "payload": exc.as_dict()})
        return 2
    run = InstallRun(bootstrap, plan)
    result = run.execute(steps, _parse_patterns(args.allow_patterns) or None)
    _emit_json(result_event(result))
    if result["status"] == "succeeded":
        return 0
    return 3 if result.get("code") == "disk_insufficient" else 1


if __name__ == "__main__":
    sys.exit(main())


