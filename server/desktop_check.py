"""T-034 first-run environment self-check and consented install executor.

The Electron shell (DubStudio) runs this module *before* starting the T-028
sidecar, so a failing environment never spawns a service and never creates a
job.  The module is strictly read-only: it imports nothing from the model
stacks, starts no server, downloads nothing, writes no file (data directory,
system directory, PATH, registry, pip) and performs no network request.

Report contract (frozen by ``docs/tasks/T-034-first-run-setup-wizard.md`` §5)::

    {
      "schema_version": 1,
      "generated_at": "2026-11-30T03:04:05Z",
      "ok": true,
      "items": [
        {"id": "python_runtime", "label": "...", "status": "PASS",
         "required": true, "installable": true, "detail": "...",
         "recovery": "..."},
        ...
      ]
    }

T-037 §1/§10 makes the classification machine-readable instead of leaving the
Electron shell to re-derive it: ``installable`` is true only for
``INSTALLABLE_CHECK_IDS`` (``python_runtime``/``model_asr``/``model_tts``), the
items the wizard's ③ can actually fix.  ``id`` set, ``status`` values, ``ok``
and the ``disk`` item semantics are unchanged, so ② can let an installable
``FAIL`` through to ③ while every non-installable ``FAIL``/``UNKNOWN`` keeps
blocking.  The ``installable``-class ``FAIL``/``UNKNOWN`` recovery text always
carries the 第③步 wording (T-037 §5).

``id`` is one of ``CHECK_IDS``; ``status`` is one of ``STATUSES``.  ``WARN`` is
additive and never blocks.  ``ok`` is true only when no *required* item is in
``FAIL`` or ``UNKNOWN`` (``WARN`` never participates).  Every check runs inside
its own try/except with a bounded subprocess timeout, so one broken probe can
never take the whole report down: it degrades to ``UNKNOWN`` with the exception
type only (never environment values or tracebacks).

Install contract (§6; executor implemented by T-035 in ``runtime_bootstrap``)::

    plan  = build_install_plan(project_root, data_directory)   # read-only
    check_consent(plan["plan_id"], accepted=True)              # raises otherwise
    result = InstallExecutor(project_root, data_directory).start(
        plan_id, accepted=True, emit=callback)                 # -> run result

``InstallExecutor.start(plan_id, accepted, emit=None)`` keeps the frozen
signature.  It now performs the real install: three runtime venvs under the
resolved runtime root (``--runtime-root`` > ``STUDYHACK_RUNTIME_ROOT`` >
``%APPDATA%\\studyHack\\runtime``; ``server``/``asr``/``tts``, never merged),
model snapshots from ``HF_ENDPOINT`` (default ``https://hf-mirror.com``) into
``<data>/models``, and the bundled ``voice_odette`` prompt.  A disk pre-flight
runs before any subprocess; failures return ``status="failed"`` with a stable
``code``, a Chinese ``message`` and the JSONL ``log_path``, and are retryable.

CLI (``server/`` on ``sys.path``; ``python server/desktop_check.py`` works too)::

    python -m desktop_check --json [--data-dir DIR] [--runtime-root DIR]
    python -m desktop_check --plan [--json] [--data-dir DIR] [--runtime-root DIR]
    python -m desktop_check --install --plan-id PLAN --accepted [--data-dir DIR] [--runtime-root DIR]

``--runtime-root`` is the T-037 §4 single-source runtime directory (the Electron
shell resolves it and always passes it explicitly): plan/install steps write
into it, and the read-only disk pre-flight measures its volume independently
from the data directory volume.  When absent it falls back to the historical
chain ``STUDYHACK_RUNTIME_ROOT`` > ``%APPDATA%\\studyHack\\runtime``; this
module never reads ``settings.json`` and never guesses a second location.

Exit codes::

    0  report has ok=true / plan printed / install finished
    1  report has ok=false (some required item FAIL or UNKNOWN) / install failed
    2  usage error, or missing/mismatched consent (nothing was executed)
    3  install refused by the disk pre-flight (nothing was installed)
    4  unexpected internal failure
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import runtime_bootstrap  # T-035 executor: stdlib only, no model imports

SCHEMA_VERSION = 1
STATUSES = ("PASS", "WARN", "FAIL", "UNKNOWN")
CHECK_IDS = (
    "python_runtime",
    "ffmpeg",
    "ffprobe",
    "gpu",
    "vram",
    "model_asr",
    "model_tts",
    "ollama",
    "disk",
)

SERVER_DIR = Path(__file__).resolve().parent
DEFAULT_PROJECT_ROOT = SERVER_DIR.parent

# Lead defaults (T-034 §5, "可改").  VRAM counts total, not per-workflow headroom.
# 阈值按厂商标称的十进制 GB（1 GB = 1e9 字节）而不是 GiB 二进制口径：标称 8GB
# 的显卡在 nvidia-smi 中只有约 8188 MiB（≈7.996 GiB），用 GiB 口径会被误判为不足 8。
VRAM_PASS_TOTAL_BYTES = 8_000_000_000
VRAM_PASS_FREE_BYTES = 6_000_000_000
# §5 also asks for a WARN band below the PASS floor and FAIL below that band.
# The lower bound is an explicit, documented implementation choice (可改) so the
# band is not empty.
VRAM_WARN_TOTAL_BYTES = 6_000_000_000
VRAM_WARN_FREE_BYTES = 4_000_000_000

# Mirrors server/api/storage.py DISK_RESERVE_BYTES (1 GiB), the only existing
# data-disk floor in the project.
DISK_MIN_FREE_BYTES = 1 << 30

COMMAND_TIMEOUT_SECONDS = 10
GIB = 1024.0 * 1024.0 * 1024.0

_DATA_DIR_ENV = "STUDYHACK_DATA_DIR"
_PROJECT_ROOT_ENV = "STUDYHACK_PROJECT_ROOT"
_JOBS_ROOT_ENV = "STUDYHACK_JOBS_ROOT"
_TTS_DIR_ENV = "STUDYHACK_TTS_DIR"
# T-037 §4: runtime directory fallback when the shell passes no --runtime-root
# (source-tree/legacy runs).  Same chain as server/runner/context.py.
_RUNTIME_ROOT_ENV = "STUDYHACK_RUNTIME_ROOT"
# T-035: ffmpeg/ffprobe ship inside the install directory (``<root>/ffmpeg/bin``,
# i.e. ``resources/ffmpeg/bin`` once packaged); the env var is the developer
# override and PATH stays the last resort for source trees.
_FFMPEG_DIR_ENV = "STUDYHACK_FFMPEG_DIR"

# Server-side dependency floor (SPEC §7 + server/pyproject.toml).  The ASR venv
# intentionally lacks FastAPI/uvicorn, so this is checked for the interpreter
# that actually runs the sidecar, not for the pipeline environments.
REQUIRED_SERVER_MODULES = ("fastapi", "uvicorn", "pydantic", "yaml", "multipart")

MODEL_MIN_BYTES: Dict[str, Tuple[Tuple[str, int], ...]] = {
    "Qwen3-ASR-1.7B-hf": (
        ("config.json", 100),
        ("model.safetensors", 3_600_000_000),
        ("tokenizer.json", 1_000_000),
        ("tokenizer_config.json", 100),
        ("processor_config.json", 100),
    ),
    "Qwen3-ForcedAligner-0.6B-hf": (
        ("config.json", 100),
        ("model.safetensors", 1_600_000_000),
        ("tokenizer.json", 1_000_000),
    ),
    # NOTE: spk2info.pt is deliberately NOT required.  The published
    # Fun-CosyVoice3-0.5B-2512 snapshot (HF FunAudioLLM + ModelScope) ships no
    # spk2info.pt, and CosyVoice treats it as optional: cli/frontend.py loads it
    # only ``if os.path.exists(spk2info)`` and otherwise starts with ``{}``.
    # Requiring it made model_tts fail on every clean download.
    "Fun-CosyVoice3-0.5B-2512": (
        ("llm.pt", 1_800_000_000),
        ("flow.pt", 1_200_000_000),
        ("hift.pt", 70_000_000),
        ("campplus.onnx", 20_000_000),
        ("cosyvoice3.yaml", 1_000),
        ("CosyVoice-BlankEN/model.safetensors", 900_000_000),
        ("CosyVoice-BlankEN/vocab.json", 1_000_000),
    ),
}
MODEL_NAMES = {
    "model_asr": ("Qwen3-ASR-1.7B-hf", "Qwen3-ForcedAligner-0.6B-hf"),
    "model_tts": ("Fun-CosyVoice3-0.5B-2512",),
}

LABELS = {
    "python_runtime": "Python 运行时与依赖",
    "ffmpeg": "FFmpeg 可执行文件",
    "ffprobe": "FFprobe 可执行文件",
    "gpu": "NVIDIA 显卡与驱动",
    "vram": "显存容量",
    "model_asr": "ASR 与强制对齐模型",
    "model_tts": "TTS 模型与默认音色",
    "ollama": "Ollama 外部服务",
    "disk": "数据目录磁盘空间",
}
REQUIRED = {
    "python_runtime": True,
    "ffmpeg": True,
    "ffprobe": True,
    "gpu": True,
    "vram": True,
    "model_asr": True,
    "model_tts": True,
    "ollama": False,
    "disk": True,
}

# T-037 §1: the only items wizard step ③ can fix (runtime venvs + model
# snapshots + the bundled default voice).  Everything else needs a manual,
# out-of-band repair, so the shell must keep blocking on those.  This tuple is
# the backend真源 of the classification; the shell falls back to it only when an
# older report carries no ``installable`` field.
INSTALLABLE_CHECK_IDS = ("python_runtime", "model_asr", "model_tts")

# T-037 §1/§5: one wording for every installable-class FAIL/UNKNOWN, so ② gating
# and ② recovery text stay同源.  The "第③步" keyword is asserted by the wizard
# verification; items that already spell it out are not duplicated.
_INSTALL_STEP_HINT = "到第③步勾选同意后可自动安装/下载，安装完成后自动重检。"

PLAN_SCHEMA_VERSION = 1
INSTALL_EXECUTOR_VERSION = 1
DOWNLOAD_SOURCE_STATUS = "unresolved"
INSTALL_BLOCKED_REASON = "download_source_unresolved"
INSTALL_BLOCKED_MESSAGE = (
    "模型与运行时的下载源、镜像与 SHA-256 尚未定案（T-034 开放问题 1）。"
    "本次只生成只读计划，未执行任何下载或安装。"
)


class CheckTimeout(RuntimeError):
    """A single probe exceeded ``COMMAND_TIMEOUT_SECONDS``."""


class CommandMissing(RuntimeError):
    """The executable is not on PATH / not resolvable."""


class InstallConsentError(RuntimeError):
    """The caller did not accept a matching, current plan."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _env_path(name: str) -> Optional[Path]:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return None
    return Path(raw).expanduser()


def resolve_project_root(explicit: Optional[Path] = None) -> Path:
    if explicit is not None:
        return Path(explicit).expanduser().resolve()
    configured = _env_path(_PROJECT_ROOT_ENV)
    if configured is not None:
        return configured.resolve()
    return DEFAULT_PROJECT_ROOT


def resolve_data_directory(project_root: Path, explicit: Optional[Path] = None) -> Path:
    """CLI flag, then ``STUDYHACK_DATA_DIR``, then the jobs root's parent.

    Matches the T-028 shell (``%APPDATA%\\studyHack`` or the user-chosen
    directory); no directory is ever created here.
    """
    if explicit is not None:
        return Path(explicit).expanduser().resolve()
    configured = _env_path(_DATA_DIR_ENV)
    if configured is not None:
        return configured.resolve()
    jobs_root = _env_path(_JOBS_ROOT_ENV)
    if jobs_root is not None:
        jobs = jobs_root.resolve()
        return jobs.parent if jobs.name.lower() == "jobs" else jobs
    home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    return Path(home) / "studyHack"


def resolve_runtime_root(explicit: Optional[Path] = None) -> Path:
    """``--runtime-root``, then ``STUDYHACK_RUNTIME_ROOT``, then the legacy root.

    T-037 §4 keeps the runtime directory a single source of truth in the
    Electron shell; this module only mirrors the frozen fallback chain for the
    read-only checks (wording + disk pre-flight).  The value is used verbatim
    (no ``resolve()``), so ``plan["runtime_root"]`` stays byte-equal to what the
    shell passed and ``plan_id`` never drifts.  Nothing is created here.
    """
    if explicit is not None:
        return Path(explicit).expanduser()
    configured = _env_path(_RUNTIME_ROOT_ENV)
    if configured is not None:
        return configured.expanduser()
    return runtime_bootstrap.default_runtime_root()


def _existing_ancestor(path: Path) -> Path:
    candidate = Path(path)
    while not candidate.exists() and candidate != candidate.parent:
        candidate = candidate.parent
    return candidate


def _run_command(args: Sequence[str]) -> subprocess.CompletedProcess:
    kwargs: Dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": COMMAND_TIMEOUT_SECONDS,
        "check": False,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        return subprocess.run([str(part) for part in args], **kwargs)
    except (FileNotFoundError, OSError) as exc:
        raise CommandMissing(str(args[0])) from exc
    except subprocess.TimeoutExpired as exc:
        raise CheckTimeout(str(args[0])) from exc


def _tail(text: str, limit: int = 160) -> str:
    compact = " ".join((text or "").split())
    return compact[-limit:]


def _item(check_id: str, status: str, detail: str, recovery: str = "") -> Dict[str, Any]:
    if status not in STATUSES:
        raise ValueError("invalid status: {0}".format(status))
    installable = check_id in INSTALLABLE_CHECK_IDS
    if installable and status in ("FAIL", "UNKNOWN") and "第③步" not in recovery:
        recovery = (recovery + _INSTALL_STEP_HINT) if recovery else _INSTALL_STEP_HINT
    return {
        "id": check_id,
        "label": LABELS[check_id],
        "status": status,
        "required": REQUIRED[check_id],
        "installable": installable,
        "detail": detail,
        "recovery": recovery,
    }


def _safe_item(check_id: str, probe: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
    """Run one probe; any escape hatch degrades that item only."""
    try:
        item = probe()
        if not isinstance(item, dict) or item.get("id") != check_id:
            return _item(
                check_id,
                "UNKNOWN",
                "自检项返回了非预期结果。",
                "重新检测；若持续失败请查看 server/logs。",
            )
        return item
    except CheckTimeout:
        return _item(
            check_id,
            "UNKNOWN",
            "检测超时（{0} 秒内无结果）。".format(COMMAND_TIMEOUT_SECONDS),
            "重新检测；若持续超时，请检查显卡驱动或安全软件是否拦截本地命令。",
        )
    except Exception as exc:  # noqa: BLE001 - containment is the point
        return _item(
            check_id,
            "UNKNOWN",
            "检测执行失败（{0}）。".format(type(exc).__name__),
            "重新检测；若持续失败请查看 server/logs。",
        )


# --------------------------------------------------------------------------
# individual probes
# --------------------------------------------------------------------------

def check_python_runtime(runtime_root: Optional[Path] = None) -> Dict[str, Any]:
    version = sys.version_info
    problems: List[str] = []
    status = "PASS"
    if version < (3, 12):
        status = "FAIL"
        problems.append("需要 Python 3.12，当前 {0}.{1}".format(version.major, version.minor))
    elif (version.major, version.minor) != (3, 12):
        status = "WARN"
        problems.append("规格为 Python 3.12，当前 {0}.{1}".format(version.major, version.minor))

    missing = [name for name in REQUIRED_SERVER_MODULES if importlib.util.find_spec(name) is None]
    if missing:
        status = "FAIL"
        problems.append("缺少服务端依赖：" + "、".join(missing))

    runtime = resolve_runtime_root(runtime_root)
    detail = "Python {0}.{1}.{2}（{3}）；运行时目录 {4}".format(
        version.major, version.minor, version.micro, sys.executable, runtime
    )
    if problems:
        detail += "；" + "；".join(problems)
    else:
        detail += "；fastapi/uvicorn/pydantic/yaml/multipart 可导入"
    recovery = ""
    if status != "PASS":
        recovery = (
            "安装向导第③步会在 {0} 下创建 server 环境并安装服务端依赖，"
            "安装完成后自动重检；源码树开发可运行 server/setup_and_start.bat。".format(
                runtime
            )
        )
    return _item("python_runtime", status, detail, recovery)


def _binary_name(executable: str) -> str:
    return executable + ".exe" if os.name == "nt" else executable


def _ffmpeg_dir_candidates(project_root: Optional[Path]) -> List[Tuple[str, Path]]:
    """Ordered ``(source, directory)`` pairs: env override, install, PATH later.

    The packaged layout puts the payload under the resolved project root
    (``resources/ffmpeg/bin``); the parent candidate is kept because the shell
    and the sidecar have disagreed about the exact level before.
    """
    candidates: List[Tuple[str, Path]] = []
    configured = _env_path(_FFMPEG_DIR_ENV)
    if configured is not None:
        candidates.append(("env", configured))
    if project_root is not None:
        root = Path(project_root)
        candidates.append(("install", root / "ffmpeg" / "bin"))
        candidates.append(("install", root / ".." / "ffmpeg" / "bin"))
    return candidates


def _locate_binary(
    executable: str, project_root: Optional[Path]
) -> Tuple[Optional[str], Optional[str]]:
    """Resolve ``executable`` to ``(path, source)``; source ∈ env/install/path."""
    name = _binary_name(executable)
    for source, directory in _ffmpeg_dir_candidates(project_root):
        candidate = Path(directory).expanduser() / name
        try:
            if candidate.is_file():
                return str(candidate), source
        except OSError:  # unreadable path -> keep looking
            continue
    found = shutil.which(executable)
    if found:
        return found, "path"
    return None, None


_SOURCE_LABELS = {
    "env": "STUDYHACK_FFMPEG_DIR",
    "install": "安装目录 ffmpeg\\bin",
    "path": "PATH",
}


def _probe_binary(
    check_id: str, executable: str, project_root: Optional[Path] = None
) -> Dict[str, Any]:
    found, source = _locate_binary(executable, project_root)
    if not found:
        detail = "未找到 {0}。".format(executable)
        searched = ["STUDYHACK_FFMPEG_DIR", "安装目录 ffmpeg\\bin", "PATH"]
        detail += "已查：" + "、".join(searched) + "。"
        return _item(
            check_id,
            "FAIL",
            detail,
            "由 DubStudio 安装包提供 {0}（安装目录 ffmpeg\\bin），或设置 "
            "STUDYHACK_FFMPEG_DIR 指向包含 {0} 的目录，或把它加入 PATH。".format(executable),
        )
    completed = _run_command([found, "-version"])
    if completed.returncode != 0:
        return _item(
            check_id,
            "FAIL",
            "{0} 无法执行（退出码 {1}）：{2}".format(
                executable, completed.returncode, _tail(completed.stderr)
            ),
            "重新安装 {0}；确认文件未被安全软件隔离。".format(executable),
        )
    output = (completed.stdout or "") + "\n" + (completed.stderr or "")
    match = re.search(r"version\s+(\S+)", output)
    version = match.group(1) if match else "未知版本"
    return _item(
        check_id,
        "PASS",
        "{0} {1}（{2}；来源：{3}）".format(
            executable, version, found, _SOURCE_LABELS.get(source, source)
        ),
    )


def check_ffmpeg(project_root: Optional[Path] = None) -> Dict[str, Any]:
    return _probe_binary("ffmpeg", "ffmpeg", project_root)


def check_ffprobe(project_root: Optional[Path] = None) -> Dict[str, Any]:
    return _probe_binary("ffprobe", "ffprobe", project_root)


def check_gpu() -> Dict[str, Any]:
    binary = shutil.which("nvidia-smi")
    if not binary:
        return _item(
            "gpu",
            "FAIL",
            "未找到 nvidia-smi，无法确认 NVIDIA 驱动与设备。",
            "安装/更新 NVIDIA 显卡驱动；DubStudio 首版只支持 NVIDIA 8GB/CUDA。",
        )
    completed = _run_command([binary, "--query-gpu=name,driver_version", "--format=csv,noheader"])
    if completed.returncode != 0:
        return _item(
            "gpu",
            "UNKNOWN",
            "nvidia-smi 查询失败（退出码 {0}）：{1}".format(
                completed.returncode, _tail(completed.stderr)
            ),
            "确认 NVIDIA 驱动正常后重新检测。",
        )
    lines = [line.strip() for line in (completed.stdout or "").splitlines() if line.strip()]
    if not lines:
        return _item(
            "gpu",
            "UNKNOWN",
            "nvidia-smi 未返回任何设备。",
            "确认显卡已启用且驱动正常后重新检测。",
        )
    devices = []
    for line in lines:
        parts = [part.strip() for part in line.split(",")]
        name = parts[0] if parts else "未知设备"
        driver = parts[1] if len(parts) > 1 else "未知驱动"
        devices.append("{0}（驱动 {1}）".format(name, driver))
    return _item("gpu", "PASS", "；".join(devices))


def _query_vram_mib() -> Tuple[Optional[float], Optional[float], str]:
    binary = shutil.which("nvidia-smi")
    if not binary:
        raise CommandMissing("nvidia-smi")
    completed = _run_command(
        [binary, "--query-gpu=memory.total,memory.free", "--format=csv,noheader,nounits"]
    )
    if completed.returncode != 0:
        return None, None, "nvidia-smi 退出码 {0}：{1}".format(
            completed.returncode, _tail(completed.stderr)
        )
    line = next((row.strip() for row in (completed.stdout or "").splitlines() if row.strip()), "")
    if not line:
        return None, None, "nvidia-smi 未返回显存数据"
    columns = [column.strip() for column in line.split(",")]
    if len(columns) < 2:
        return None, None, "无法解析显存输出：" + _tail(line)
    try:
        return float(columns[0]), float(columns[1]), ""
    except ValueError:
        return None, None, "显存输出不可判定：" + _tail(line)


def check_vram() -> Dict[str, Any]:
    try:
        total_mib, free_mib, error = _query_vram_mib()
    except CommandMissing:
        return _item(
            "vram",
            "UNKNOWN",
            "无法读取显存：未找到 nvidia-smi。",
            "确认 NVIDIA 驱动已安装后重新检测。",
        )
    if total_mib is None or free_mib is None:
        return _item(
            "vram",
            "UNKNOWN",
            "无法读取显存：" + error,
            "确认 NVIDIA 驱动与 nvidia-smi 可用后重新检测。",
        )
    total_bytes = total_mib * 1024 * 1024
    free_bytes = free_mib * 1024 * 1024
    total_gib = total_bytes / GIB
    free_gib = free_bytes / GIB
    detail = "总显存 {0:.3f} GiB（{1} MiB），空闲 {2:.3f} GiB（{3} MiB）；门槛 总≥{4:g} GiB 且 空闲≥{5:g} GiB".format(
        total_gib,
        int(total_mib),
        free_gib,
        int(free_mib),
        VRAM_PASS_TOTAL_BYTES / GIB,
        VRAM_PASS_FREE_BYTES / GIB,
    )
    if total_bytes >= VRAM_PASS_TOTAL_BYTES and free_bytes >= VRAM_PASS_FREE_BYTES:
        return _item("vram", "PASS", detail)
    if total_bytes >= VRAM_WARN_TOTAL_BYTES and free_bytes >= VRAM_WARN_FREE_BYTES:
        return _item(
            "vram",
            "WARN",
            detail + "；低于推荐值，不阻断进入，但长任务可能更慢或需要更多重试。",
            "关闭其他占用显存的程序（浏览器硬件加速、游戏、其他推理服务）后重新检测。",
        )
    return _item(
        "vram",
        "FAIL",
        detail + "；低于最低要求。",
        "DubStudio 首版要求 NVIDIA 8GB/CUDA；请更换显卡或关闭占用显存的程序后重新检测。",
    )


def _model_candidates(
    name: str, project_root: Path, data_directory: Path, models_dir: Optional[Path] = None
) -> List[Path]:
    """Model directories in probe order (T-040).

    An explicit ``--models-dir`` (the packaged ``<install>\\models`` root that
    ``runtime_bootstrap`` writes to) wins; the legacy ``<data>/models`` and
    ``<project>/models`` layouts stay as fallbacks so dev and pre-T-039
    installs keep working.  The explicit root is joined exactly once, the same
    ``root / <model name>`` the downloader uses.
    """
    candidates: List[Path] = []
    if models_dir is not None:
        candidates.append(Path(models_dir) / name)
    candidates.append(data_directory / "models" / name)
    candidates.append(project_root / "models" / name)
    return candidates


def _resolve_model_dir(
    name: str,
    project_root: Path,
    data_directory: Path,
    models_dir: Optional[Path] = None,
) -> Optional[Path]:
    for candidate in _model_candidates(name, project_root, data_directory, models_dir):
        if candidate.is_dir():
            return candidate
    return None


def _inspect_model(name: str, directory: Path) -> Tuple[List[str], int]:
    problems: List[str] = []
    checked_bytes = 0
    for relative, minimum in MODEL_MIN_BYTES[name]:
        target = directory / relative
        if not target.is_file():
            problems.append("缺少文件 {0}".format(relative))
            continue
        size = target.stat().st_size
        checked_bytes += size
        if size < minimum:
            problems.append("{0} 仅 {1} 字节（至少 {2}）".format(relative, size, minimum))
    return problems, checked_bytes


def _check_models(
    check_id: str,
    project_root: Path,
    data_directory: Path,
    models_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    problems: List[str] = []
    found: List[str] = []
    total_bytes = 0
    for name in MODEL_NAMES[check_id]:
        directory = _resolve_model_dir(name, project_root, data_directory, models_dir)
        if directory is None:
            problems.append(
                "未找到模型目录 {0}（已检查：{1}）".format(
                    name,
                    "；".join(
                        str(item.expanduser().absolute())
                        for item in _model_candidates(
                            name, project_root, data_directory, models_dir
                        )
                    ),
                )
            )
            continue
        model_problems, checked_bytes = _inspect_model(name, directory)
        if model_problems:
            problems.extend(
                "{0}: {1}".format(name, problem) for problem in model_problems[:4]
            )
            if len(model_problems) > 4:
                problems.append("{0}: 另有 {1} 项文件问题".format(name, len(model_problems) - 4))
        else:
            found.append(name)
        total_bytes += checked_bytes
    if problems:
        return _item(
            check_id,
            "FAIL",
            "；".join(problems[:6]),
            "安装向导第③步勾选同意后可自动安装/下载对应模型，安装完成后自动重检；"
            "不要手工改名或截断文件。",
        )
    detail = "已校验 {0}；关键文件合计 {1:.2f} GiB".format("、".join(found), total_bytes / GIB)
    return _item(check_id, "PASS", detail)


def check_model_asr(
    project_root: Path, data_directory: Path, models_dir: Optional[Path] = None
) -> Dict[str, Any]:
    return _check_models("model_asr", project_root, data_directory, models_dir)


def check_model_tts(
    project_root: Path, data_directory: Path, models_dir: Optional[Path] = None
) -> Dict[str, Any]:
    item = _check_models("model_tts", project_root, data_directory, models_dir)
    if item["status"] != "PASS":
        return item
    tts_dir = _env_path(_TTS_DIR_ENV) or (project_root / "server" / "tts")
    problems: List[str] = []
    for relative, minimum in (("prompt.wav", 10_000), ("prompt.lab", 10)):
        target = tts_dir / "voice_odette" / relative
        if not target.is_file():
            problems.append("缺少默认音色文件 voice_odette/{0}".format(relative))
        elif target.stat().st_size < minimum:
            problems.append("voice_odette/{0} 体积不足".format(relative))
    if problems:
        return _item(
            "model_tts",
            "FAIL",
            "；".join(problems),
            "内置默认音色随第③步安装一并恢复（server/tts/voice_odette，prompt.wav 与 prompt.lab），"
            "安装完成后自动重检。",
        )
    return _item("model_tts", "PASS", item["detail"] + "；默认音色 voice_odette 完整")


def check_ollama() -> Dict[str, Any]:
    """Optional external service: local executable/version only, no HTTP call."""
    found = shutil.which("ollama")
    if not found:
        return _item(
            "ollama",
            "WARN",
            "未在 PATH 找到 ollama；Ollama 为可选外部服务，不阻断进入。",
            "如需 Ollama 仲裁，请安装并启动 Ollama 后重新检测；不需要可忽略此项。",
        )
    completed = _run_command([found, "--version"])
    if completed.returncode != 0:
        return _item(
            "ollama",
            "WARN",
            "ollama 可执行但版本查询失败（退出码 {0}）；不阻断进入。".format(completed.returncode),
            "启动 Ollama 服务或重新安装；不需要可忽略此项。",
        )
    version = _tail((completed.stdout or "") + " " + (completed.stderr or ""), 60)
    return _item(
        "ollama",
        "PASS",
        "检测到 ollama（{0}）；Ollama 为可选外部服务。".format(version),
    )


def check_disk(data_directory: Path) -> Dict[str, Any]:
    target = _existing_ancestor(Path(data_directory))
    usage = shutil.disk_usage(str(target))
    free = int(usage.free)
    detail = "数据目录 {0}；剩余 {1:.2f} GiB（下限 {2:.2f} GiB）".format(
        data_directory, free / GIB, DISK_MIN_FREE_BYTES / GIB
    )
    if free < DISK_MIN_FREE_BYTES:
        return _item(
            "disk",
            "FAIL",
            detail,
            "清理磁盘或把数据目录切换到剩余空间更大的盘，然后重新检测。",
        )
    return _item("disk", "PASS", detail)


# --------------------------------------------------------------------------
# report
# --------------------------------------------------------------------------

def run_checks(
    project_root: Optional[Path] = None,
    data_directory: Optional[Path] = None,
    runtime_root: Optional[Path] = None,
    models_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Build the §5 report.  Read-only; never raises for a single probe.

    ``runtime_root`` (T-037) only feeds the wording and the additive
    ``disk_preflight`` block; the ``disk`` item keeps its data-directory-only
    semantics and ``ok`` is computed exactly as before.

    ``models_dir`` (T-040) is the packaged ``<install>\\models`` root and only
    changes *where* the model probes look; the two legacy candidate paths stay
    as fallbacks and the probe set/``ok`` rule are untouched.
    """
    root = resolve_project_root(project_root)
    data = resolve_data_directory(root, data_directory)
    runtime = resolve_runtime_root(runtime_root)
    if models_dir is None:
        # Historical 2-arg call shape: keeps the probes patchable by tests and
        # keeps `<data>/models` + `<project>/models` as the only candidates.
        asr_probe: Callable[[], Dict[str, Any]] = lambda: check_model_asr(root, data)
        tts_probe: Callable[[], Dict[str, Any]] = lambda: check_model_tts(root, data)
    else:
        asr_probe = lambda: check_model_asr(root, data, models_dir)
        tts_probe = lambda: check_model_tts(root, data, models_dir)
    probes: List[Tuple[str, Callable[[], Dict[str, Any]]]] = [
        ("python_runtime", lambda: check_python_runtime(runtime)),
        ("ffmpeg", lambda: check_ffmpeg(root)),
        ("ffprobe", lambda: check_ffprobe(root)),
        ("gpu", check_gpu),
        ("vram", check_vram),
        ("model_asr", asr_probe),
        ("model_tts", tts_probe),
        ("ollama", check_ollama),
        ("disk", lambda: check_disk(data)),
    ]
    items = [_safe_item(check_id, probe) for check_id, probe in probes]
    ok = not any(item["required"] and item["status"] in ("FAIL", "UNKNOWN") for item in items)
    report = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": _now_iso(),
        "ok": ok,
        "items": items,
    }
    if runtime_root is not None or models_dir is not None:
        # T-037 §8: only when the shell pinned a runtime directory do we also
        # measure its volume — runtime steps on the runtime volume, model steps
        # on the data volume, merged per volume by the T-035 rule.  Read-only
        # and additive: ``ok`` above is untouched.  T-040: an explicit
        # ``models_dir`` moves the model volume, so the block is needed then too.
        report["disk_preflight"] = _install_disk_preflight(root, data, runtime, models_dir)
    return report


def _free_bytes(path: Path) -> int:
    """Free bytes of the volume that will host ``path`` (no mkdir, no write)."""
    return int(shutil.disk_usage(str(_existing_ancestor(Path(path)))).free)


def _plan_disk_preflight(plan: Dict[str, Any]) -> Dict[str, Any]:
    """Per-volume install disk pre-flight for an already built plan.

    ``runtime_root`` steps are measured on the runtime volume and
    ``data_directory`` steps on the data volume; ``check_disk_for`` (T-035)
    merges steps sharing a volume, so splitting the two only ever *adds* an
    independent check.  Read-only: no directory is created, nothing written.
    """
    entries = [step for step in plan.get("steps", []) if step.get("step_id")]
    paths = {step["step_id"]: Path(step["target"]) for step in entries}
    steps = [step["step_id"] for step in entries]
    return runtime_bootstrap.check_disk_for(paths, steps, _free_bytes)


def _install_disk_preflight(
    project_root: Path,
    data_directory: Path,
    runtime_root: Path,
    models_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Additive report block; never raises and never touches ``ok``."""
    try:
        plan = build_install_plan(
            project_root, data_directory, runtime_root, models_dir=models_dir
        )
        preflight = dict(plan.get("disk_preflight") or {})
    except Exception as exc:  # noqa: BLE001 - the report must survive a probe failure
        preflight = {"ok": False, "volumes": [], "failures": [], "error": type(exc).__name__}
    preflight["runtime_root"] = str(runtime_root)
    preflight["data_directory"] = str(data_directory)
    if models_dir is not None:
        preflight["models_root"] = str(Path(models_dir).expanduser().absolute())
    return preflight


# --------------------------------------------------------------------------
# install plan, consent gate and executor skeleton (§6)
# --------------------------------------------------------------------------

def build_install_plan(
    project_root: Optional[Path] = None,
    data_directory: Optional[Path] = None,
    runtime_root: Optional[Path] = None,
    python_exe: Optional[Path] = None,
    steps: Optional[Sequence[str]] = None,
    models_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Read-only plan.  Safe to call without consent; executes nothing.

    The step list, the pip/HF sources and the plan id come from the T-035
    executor (``runtime_bootstrap``) so the wizard and the installer can never
    disagree about what will be downloaded.  Building the plan performs no
    network request and writes no file.

    ``models_dir`` (T-040) is forwarded verbatim to
    ``runtime_bootstrap.build_plan``: an explicit root wins and ``None`` keeps
    ``<data>/models``.  The sidecar never invents a default here.
    """
    root = resolve_project_root(project_root)
    data = resolve_data_directory(root, data_directory)
    plan = runtime_bootstrap.build_plan(
        root, data, runtime_root, python_exe, steps, models_dir
    )
    plan["read_only"] = True
    plan["requires_consent"] = True
    plan["executable"] = True
    plan["source_status"] = "configured"
    # Kept for payload compatibility with the T-034 skeleton; no longer blocked.
    plan["blocked_reason"] = None
    plan["blocked_message"] = ""
    # T-037 §8: additive, read-only per-volume headroom for ③ (runtime steps on
    # the runtime root volume, model steps on the data volume).  Computed after
    # ``runtime_bootstrap.build_plan`` so ``plan_id`` — and therefore consent —
    # never changes.  The executor repeats this check before writing anything.
    try:
        plan["disk_preflight"] = _plan_disk_preflight(plan)
    except Exception as exc:  # noqa: BLE001 - a probe failure must not break the plan
        plan["disk_preflight"] = {
            "ok": False,
            "volumes": [],
            "failures": [],
            "error": type(exc).__name__,
        }
    return plan


def check_consent(plan_id: str, accepted: bool, expected_plan_id: Optional[str] = None) -> None:
    """Explicit consent gate: only ``accepted is True`` plus the current plan id."""
    if accepted is not True:
        raise InstallConsentError(
            "consent_not_accepted",
            "安装/下载需要用户显式同意（accepted=true），当前只返回只读计划。",
        )
    supplied = str(plan_id or "").strip()
    if not supplied:
        raise InstallConsentError("plan_id_missing", "缺少 plan_id，无法确认同意的是当前计划。")
    if expected_plan_id is not None and supplied != expected_plan_id:
        raise InstallConsentError(
            "plan_id_mismatch",
            "plan_id 与当前安装计划不一致；请重新读取计划后再次同意。",
        )


def _progress_event(
    run_id: str,
    *,
    step_id: str,
    step_index: int,
    step_total: int,
    phase: str,
    percent: float,
    message: str,
) -> Dict[str, Any]:
    """Frozen §7 payload; extra keys live outside ``payload``."""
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


class InstallExecutor:
    """T-035 consented executor: runtime venvs, models and the default voice.

    The T-034 signature (``start(plan_id, accepted, emit=...)``) and the
    progress payload are unchanged; the body now delegates to
    ``runtime_bootstrap`` instead of returning ``blocked``.  Nothing is written
    and no subprocess is started before ``check_consent`` passes.
    """

    executor_version = INSTALL_EXECUTOR_VERSION

    def __init__(
        self,
        project_root: Optional[Path] = None,
        data_directory: Optional[Path] = None,
        runtime_root: Optional[Path] = None,
        python_exe: Optional[Path] = None,
        steps: Optional[Sequence[str]] = None,
        allow_patterns: Optional[Sequence[str]] = None,
        models_dir: Optional[Path] = None,
    ):
        self.project_root = resolve_project_root(project_root)
        self.data_directory = resolve_data_directory(self.project_root, data_directory)
        self.runtime_root = Path(runtime_root) if runtime_root else runtime_bootstrap.default_runtime_root()
        # T-040: keep the explicit root as given (None stays None so
        # ``runtime_bootstrap`` reports ``models_root_source == "data_dir"``).
        self.models_dir = Path(models_dir) if models_dir is not None else None
        self.python_exe = (
            Path(python_exe)
            if python_exe
            else runtime_bootstrap.resolve_bootstrap_python(self.project_root)
        )
        self.steps = tuple(steps) if steps else None
        self.allow_patterns = tuple(allow_patterns) if allow_patterns else None
        self._runs: Dict[str, Dict[str, Any]] = {}

    def plan(self) -> Dict[str, Any]:
        return build_install_plan(
            self.project_root,
            self.data_directory,
            self.runtime_root,
            self.python_exe,
            self.steps,
            self.models_dir,
        )

    def start(
        self,
        plan_id: str,
        accepted: bool,
        emit: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        plan = self.plan()
        check_consent(plan_id, accepted, plan["plan_id"])
        run_id = uuid.uuid4().hex
        bootstrap = runtime_bootstrap.RuntimeBootstrap(
            self.python_exe,
            self.data_directory,
            self.runtime_root,
            # Same source as the plan: an explicit --models-dir is never
            # re-derived from plan["models_root"], so "cli"/"data_dir" stays truthful.
            models_dir=self.models_dir,
            project_root=self.project_root,
            emit=emit,
            run_id=run_id,
        )
        selected = self.steps or tuple(step["step_id"] for step in plan["steps"])
        run = runtime_bootstrap.InstallRun(bootstrap, plan)
        self._runs[run_id] = {"cancelled": False, "status": "running"}
        result = run.execute(selected, self.allow_patterns)
        result["plan_id"] = plan["plan_id"]
        self._runs[run_id] = {
            "cancelled": run.cancelled,
            "status": result.get("status", "failed"),
        }
        return result

    def cancel(self, run_id: str) -> bool:
        run = self._runs.get(str(run_id or ""))
        if run is None:
            return False
        run["cancelled"] = True
        return True


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _configure_stdio() -> None:
    """Pipes from Electron are UTF-8; the Windows console default is not."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass


def _emit_json(payload: Any) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2))
    sys.stdout.write("\n")
    sys.stdout.flush()


def _emit_line(payload: Any) -> None:
    """One compact JSON object per line (the install stream is JSONL)."""
    sys.stdout.write(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
    )
    sys.stdout.write("\n")
    sys.stdout.flush()


def _report_exit_code(report: Dict[str, Any]) -> int:
    return 0 if report.get("ok") else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="desktop_check",
        description="DubStudio T-034 read-only environment self-check and consented install plan",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--json", action="store_true", help="print the self-check report as JSON")
    mode.add_argument("--plan", action="store_true", help="print the read-only install plan as JSON")
    mode.add_argument(
        "--install",
        action="store_true",
        help="run the install executor; requires --plan-id and --accepted",
    )
    parser.add_argument("--data-dir", type=Path, default=None, help="data directory to check")
    parser.add_argument("--project-root", type=Path, default=None, help="source project root")
    parser.add_argument("--plan-id", default="", help="plan id echoed from --plan")
    parser.add_argument(
        "--runtime-root",
        type=Path,
        default=None,
        help=(
            "runtime venv root (T-037: plan/install steps and the disk pre-flight; "
            "default STUDYHACK_RUNTIME_ROOT > %%APPDATA%%\\studyHack\\runtime)"
        ),
    )
    parser.add_argument(
        "--models-dir",
        type=Path,
        default=None,
        help=(
            "explicit model root (T-040 install layout: <install>\\models); "
            "checked first, then <data-dir>\\models and <project-root>\\models; "
            "default <data-dir>\\models"
        ),
    )
    parser.add_argument("--python", type=Path, default=None, help="bundled python executable")
    parser.add_argument(
        "--steps",
        default="",
        help="comma separated subset of the plan steps (per-workflow download)",
    )
    parser.add_argument(
        "--accepted",
        action="store_true",
        help="explicit consent for install/download (required by --install)",
    )
    parser.add_argument(
        "--allow-patterns",
        default="",
        help=(
            "diagnostic/verification only: restrict snapshot_download to these "
            "comma separated glob patterns; does not change the plan or consent"
        ),
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    _configure_stdio()
    try:
        if args.install:
            executor = InstallExecutor(
                args.project_root,
                args.data_dir,
                args.runtime_root,
                args.python,
                runtime_bootstrap._parse_steps(args.steps) if args.steps else None,
                runtime_bootstrap._parse_patterns(args.allow_patterns) or None,
                args.models_dir,
            )
            try:
                result = executor.start(
                    args.plan_id,
                    args.accepted,
                    emit=_emit_line,
                )
            except InstallConsentError as exc:
                sys.stderr.write(
                    json.dumps(
                        {"status": "error", "code": exc.code, "message": str(exc)},
                        ensure_ascii=False,
                    )
                    + "\n"
                )
                _emit_line(executor.plan())
                return 2
            _emit_line({"event": "result", "payload": result})
            if result.get("status") == "succeeded":
                return 0
            return 3 if result.get("code") == "disk_insufficient" else 1

        if args.plan:
            plan = build_install_plan(
                args.project_root,
                args.data_dir,
                args.runtime_root,
                args.python,
                runtime_bootstrap._parse_steps(args.steps) if args.steps else None,
                args.models_dir,
            )
            _emit_json(plan)
            return 0

        if args.json or not (args.plan or args.install):
            report = run_checks(
                args.project_root, args.data_dir, args.runtime_root, args.models_dir
            )
            _emit_json(report)
            return _report_exit_code(report)

        return 2
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - CLI must be machine-readable
        sys.stderr.write(
            json.dumps(
                {"status": "error", "code": "internal_error", "detail": type(exc).__name__},
                ensure_ascii=False,
            )
            + "\n"
        )
        return 4


if __name__ == "__main__":
    sys.exit(main())
