"""T-006 一键安装与启动编排器（只写 server/，经子进程调 uv/npm/uvicorn）。

入口: server\\setup_and_start.bat
  默认   检查双 venv / 模型 / Ollama / FFmpeg，缺失环境自动重建，然后启动前后端。
  --check-only  只做检查，不启动任何服务。
  --no-browser  服务就绪后不自动打开浏览器。
  --rebuild     强制删除并重建 ASR/TTS 的 .venv（只删 .venv，绝不触碰模型、
                CosyVoice 源码、音色资产与 resource/jobs 产物）。

契约要点（docs/SPEC.md §7, docs/DESIGN.md §1/§2/§4）:
  * ASR/TTS 双 venv 隔离，Python 3.12；API 进程不加载模型。
  * FFmpeg/FFprobe 只做存在性检查，绝不安装。
  * 模型主路径是用户先重建环境；本脚本只检查并提示，不做模型自动下载。
  * 后端 FastAPI/Uvicorn 单 worker，仅监听 127.0.0.1。
  * 前端 web/ 尚未建（T-005）：预留 npm 安装与启动步骤，缺失时提示而不失败。
  * 重复执行不破坏现有环境：已存在且校验通过的 venv 不会被 exact-sync 覆盖
    （现有 ASR venv 使用本地 cu124 wheel，而冻结 uv.lock 指向 PyPI 源，
    强制 sync 会替换 GPU torch —— 因此默认只校验，重建须显式 --rebuild）。
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parent
ROOT = SERVER_DIR.parent
ASR_DIR = SERVER_DIR / "asr"
TTS_DIR = SERVER_DIR / "tts"
WEB_DIR = ROOT / "web"
MODELS_DIR = ROOT / "models"
LOG_DIR = SERVER_DIR / "logs"

BACKEND_HOST = "127.0.0.1"
BACKEND_PORT = 8000
FRONTEND_URL = "http://127.0.0.1:5173/"

# 模型目录与 pipeline 入口保持一致（pipeline/asr/inference.py:21-22,
# pipeline/subtitle_to_audio.py:165）。只检查存在性，不下载。
REQUIRED_MODEL_DIRS = (
    "Qwen3-ASR-1.7B-hf",
    "Qwen3-ForcedAligner-0.6B-hf",
    "Fun-CosyVoice3-0.5B-2512",
)
VOICE_ASSETS = (
    TTS_DIR / "voice_odette" / "prompt.wav",
    TTS_DIR / "voice_odette" / "prompt.lab",
)
COSYVOICE_SRC = TTS_DIR / "CosyVoice" / "cosyvoice"

# 关键依赖版本（忽略 +cu124 等 local label）。ASR 对照冻结 uv.lock；
# TTS 对照 server/tts/uv.lock 快照。
EXPECTED_PACKAGES = {
    "asr": {"torch": "2.6.0", "transformers": "5.22.2"},
    "tts": {"torch": "2.6.0", "transformers": "4.51.3"},
}

IS_WINDOWS = os.name == "nt"


def venv_python(env_dir: Path) -> Path:
    if IS_WINDOWS:
        return env_dir / ".venv" / "Scripts" / "python.exe"
    return env_dir / ".venv" / "bin" / "python"


def _env() -> dict:
    """uv/npm 缓存统一落 server/ 内，避免污染仓库其他路径。"""
    env = os.environ.copy()
    env.setdefault("UV_CACHE_DIR", str(SERVER_DIR / ".uv-cache"))
    env.setdefault("npm_config_cache", str(SERVER_DIR / ".npm-cache"))
    return env


def run_cmd(args: list[str], cwd: Path | None = None, timeout: int = 120):
    return subprocess.run(
        args, cwd=str(cwd) if cwd else None, env=_env(),
        capture_output=True, text=True, timeout=timeout,
    )


# ---------------------------------------------------------------- 存在性检查

def check_uv() -> tuple[bool, str]:
    if shutil.which("uv"):
        return True, "uv 已安装"
    return False, "未找到 uv。请先安装: winget install astral-sh.uv（或 https://docs.astral.sh/uv/）"


def check_ffmpeg() -> tuple[bool, str]:
    """仅存在性检查；按 SPEC §7 绝不尝试安装 FFmpeg/FFprobe。"""
    missing = [tool for tool in ("ffmpeg", "ffprobe") if not shutil.which(tool)]
    if missing:
        return False, (
            f"PATH 中缺少 {', '.join(missing)}。请自行安装 FFmpeg 并加入 PATH"
            "（本脚本按契约只做存在性检查，不负责安装）。"
        )
    return True, "ffmpeg / ffprobe 均存在于 PATH"


def read_ollama_model_tag() -> str | None:
    """Ollama tag 唯一来源是 pipeline/config.yaml（禁止硬编码模型名）。"""
    import yaml

    cfg = ROOT / "pipeline" / "config.yaml"
    if not cfg.is_file():
        return None
    data = yaml.safe_load(cfg.read_text(encoding="utf-8")) or {}
    try:
        return str(data["stage1_segment"]["llm"]["model"])
    except (KeyError, TypeError):
        return None


def check_ollama(model_tag: str | None = None) -> tuple[bool, str]:
    if not shutil.which("ollama"):
        return False, "未找到 ollama。请安装 Ollama 并启动服务（本机 Qwen3-4B 仲裁/翻译依赖）。"
    tag = model_tag or read_ollama_model_tag()
    if not tag:
        return False, "无法从 pipeline/config.yaml 读取 stage1_segment.llm.model（Ollama 模型 tag）。"
    try:
        proc = run_cmd(["ollama", "list"], timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"ollama list 执行失败（服务未启动？）: {exc}"
    if proc.returncode != 0:
        return False, f"ollama list 失败（服务未启动？）: {proc.stderr.strip()}"
    if tag not in proc.stdout:
        return False, (
            f"Ollama 缺少模型 {tag}。请先执行: ollama pull {tag}"
            "（本脚本只检查并提示，不自动下载）。"
        )
    return True, f"Ollama 就绪，模型 {tag} 已存在"


def check_models() -> tuple[bool, str]:
    """模型主路径为用户先重建环境；缺失时明确失败，不做自动下载。"""
    problems = []
    for name in REQUIRED_MODEL_DIRS:
        d = MODELS_DIR / name
        if not d.is_dir() or not any(d.iterdir()):
            problems.append(f"模型目录缺失或为空: {d}")
    for asset in VOICE_ASSETS:
        if not asset.is_file():
            problems.append(f"音色资产缺失: {asset}")
    if not COSYVOICE_SRC.is_dir():
        problems.append(
            f"CosyVoice 源码缺失: {COSYVOICE_SRC}（该目录不入库，"
            "请按 server/tts/CosyVoice 原有来源恢复，TTS 经 sys.path 引用）。"
        )
    if problems:
        return False, (
            "模型/资产检查失败（主路径是用户先重建环境，脚本不自动下载模型）:\n  - "
            + "\n  - ".join(problems)
        )
    return True, "ASR/Aligner/TTS 模型目录、Odette 音色资产与 CosyVoice 源码均在位"


# ---------------------------------------------------------------- 双 venv

_PROBE_SNIPPET = (
    "import importlib.metadata as m, json, sys\n"
    "pkgs = {}\n"
    "for name in sys.argv[1:]:\n"
    "    try:\n"
    "        pkgs[name] = m.version(name)\n"
    "    except m.PackageNotFoundError:\n"
    "        pkgs[name] = None\n"
    "print(json.dumps({'major': sys.version_info[0], 'minor': sys.version_info[1],\n"
    " 'prefix': sys.prefix, 'base_prefix': sys.base_prefix, 'packages': pkgs}))\n"
)


def probe_venv(env_dir: Path, expected: dict[str, str]) -> tuple[bool, str]:
    """校验解释器路径/版本、venv 隔离与关键依赖版本。"""
    py = venv_python(env_dir)
    if not py.is_file():
        return False, f"venv 解释器不存在: {py}"
    try:
        proc = run_cmd([str(py), "-c", _PROBE_SNIPPET, *expected], timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"venv 探测失败 {py}: {exc}"
    if proc.returncode != 0:
        return False, f"venv 探测失败 {py}: {proc.stderr.strip()}"
    info = json.loads(proc.stdout.strip().splitlines()[-1])
    problems = []
    if (info["major"], info["minor"]) != (3, 12):
        problems.append(f"Python 应为 3.12，实际 {info['major']}.{info['minor']}")
    if Path(info["prefix"]).resolve() != (env_dir / ".venv").resolve():
        problems.append(f"解释器 prefix 不在本 venv 内: {info['prefix']}")
    if info["prefix"] == info["base_prefix"]:
        problems.append("解释器未处于虚拟环境（双 venv 隔离被破坏）")
    for name, want in expected.items():
        got = info["packages"].get(name)
        if got is None:
            problems.append(f"依赖缺失: {name}")
        elif got.split("+")[0] != want:
            problems.append(f"{name} 版本应为 {want}，实际 {got}")
    if problems:
        return False, "; ".join(problems)
    return True, f"{env_dir.name} venv 隔离正常，Python 3.12，关键依赖版本匹配"


def ensure_model_env(name: str, rebuild: bool = False) -> tuple[bool, str]:
    """缺失则用 uv 重建；已存在则只校验，绝不覆盖可用环境。

    重建只删除 .venv 本身；模型、CosyVoice、音色与 resource/jobs 不受影响。
    """
    env_dir = ASR_DIR if name == "asr" else TTS_DIR
    lock = env_dir / "uv.lock"
    if not lock.is_file():
        return False, f"{name} 锁文件缺失: {lock}（可复现环境要求锁文件入库）"
    py = venv_python(env_dir)
    if rebuild and (env_dir / ".venv").exists():
        shutil.rmtree(env_dir / ".venv")
    if not py.is_file():
        proc = run_cmd(["uv", "venv", "--python", "3.12", str(env_dir / ".venv")], timeout=600)
        if proc.returncode != 0:
            return False, f"uv venv 创建失败 ({name}): {proc.stderr.strip()}"
        proc = run_cmd(["uv", "sync", "--frozen"], cwd=env_dir, timeout=3600)
        if proc.returncode != 0:
            return False, f"uv sync --frozen 失败 ({name}): {proc.stderr.strip()}"
        return probe_venv(env_dir, EXPECTED_PACKAGES[name])
    ok, msg = probe_venv(env_dir, EXPECTED_PACKAGES[name])
    if not ok:
        return False, (
            f"{name} 环境校验失败: {msg}\n"
            f"  修复: server\\setup_and_start.bat --rebuild（仅重建 {name}/.venv，"
            "不触碰模型与产物）。为避免破坏现有 GPU 环境，默认不自动覆盖。"
        )
    return True, msg


# ---------------------------------------------------------------- 前端（预留）

def setup_frontend() -> tuple[str, str]:
    """返回 (state, msg)。state: ready / reserved / error。

    web/ 由 T-005 建设；本脚本只引用其 npm 命令，不创建 web/ 内容。
    """
    if not (WEB_DIR / "package.json").is_file():
        return "reserved", (
            "前端尚未建（web/package.json 不存在，T-005 待建）。已预留步骤: "
            "在 web/ 执行 npm install（有 package-lock.json 时 npm ci）并 npm run dev。"
        )
    npm = shutil.which("npm")
    if not npm:
        return "error", "未找到 npm。请安装 Node.js（含 npm）后重试。"
    args = [npm, "ci"] if (WEB_DIR / "package-lock.json").is_file() else [npm, "install"]
    proc = run_cmd(args, cwd=WEB_DIR, timeout=1800)
    if proc.returncode != 0:
        return "error", f"前端依赖安装失败 ({' '.join(args)}): {proc.stderr.strip()[-2000:]}"
    return "ready", "前端依赖安装完成"


# ---------------------------------------------------------------- 启动

def _popen(args: list[str], cwd: Path, log_name: str) -> subprocess.Popen:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log = open(LOG_DIR / log_name, "a", encoding="utf-8")
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if IS_WINDOWS else 0
    return subprocess.Popen(
        args, cwd=str(cwd), env=_env(), stdout=log, stderr=subprocess.STDOUT,
        creationflags=flags,
    )


def start_backend(port: int = BACKEND_PORT) -> subprocess.Popen:
    """FastAPI/Uvicorn 单 worker，仅 127.0.0.1（DESIGN §1，禁止多 worker/公网）。"""
    return _popen(
        [str(venv_python(SERVER_DIR)), "-m", "uvicorn", "app:app",
         "--host", BACKEND_HOST, "--port", str(port), "--workers", "1"],
        SERVER_DIR, "backend.log",
    )


def start_frontend() -> subprocess.Popen | None:
    npm = shutil.which("npm")
    if not npm or not (WEB_DIR / "package.json").is_file():
        return None
    if IS_WINDOWS:
        args = [os.environ.get("COMSPEC", "cmd.exe"), "/c", npm, "run", "dev"]
    else:
        args = [npm, "run", "dev"]
    return _popen(args, WEB_DIR, "frontend.log")


def wait_http_ready(
    procs: list[subprocess.Popen],
    urls: list[str],
    timeout: float = 30.0,
) -> tuple[bool, subprocess.Popen | None]:
    """轮询 HTTP 200，并在等待期间检查前后端子进程是否仍存活。"""
    deadline = time.monotonic() + timeout
    pending = list(urls)
    while time.monotonic() < deadline:
        for proc in procs:
            if proc.poll() is not None:
                return False, proc
        for url in pending[:]:
            try:
                with urllib.request.urlopen(url, timeout=1) as response:
                    if response.status == 200:
                        pending.remove(url)
            except (OSError, urllib.error.URLError, http.client.HTTPException):
                pass
        for proc in procs:
            if proc.poll() is not None:
                return False, proc
        if not pending:
            return True, None
        time.sleep(0.5)
    return False, None


def should_open_browser(no_browser: bool) -> bool:
    return not (
        no_browser
        or "CI" in os.environ
        or "PYTEST_CURRENT_TEST" in os.environ
    )


def kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if IS_WINDOWS:
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                       capture_output=True)
    else:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


# ---------------------------------------------------------------- main

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="一键安装与启动（T-006）")
    parser.add_argument("--check-only", action="store_true", help="只检查，不启动服务")
    parser.add_argument("--no-browser", action="store_true", help="服务就绪后不自动打开浏览器")
    parser.add_argument("--rebuild", action="store_true",
                        help="强制重建 ASR/TTS 的 .venv（不触碰模型与产物）")
    parser.add_argument("--port", type=int, default=BACKEND_PORT, help="后端端口（默认 8000）")
    args = parser.parse_args(argv)

    failures: list[str] = []

    def report(ok: bool, msg: str) -> None:
        print(("[OK] " if ok else "[ERROR] ") + msg, flush=True)
        if not ok:
            failures.append(msg)

    print("== 1/4 存在性检查（FFmpeg 只检查不安装；模型不自动下载） ==", flush=True)
    report(*check_uv())
    report(*check_ffmpeg())
    report(*check_models())
    report(*check_ollama())

    print("== 2/4 双 venv 重建/校验（uv，Python 3.12，锁文件冻结） ==", flush=True)
    for name in ("asr", "tts"):
        report(*ensure_model_env(name, rebuild=args.rebuild))

    print("== 3/4 前端依赖（web/，T-005 未建时预留） ==", flush=True)
    state, msg = setup_frontend()
    if state == "error":
        report(False, msg)
    else:
        print(("[OK] " if state == "ready" else "[RESERVED] ") + msg, flush=True)

    if failures:
        print(f"\n检查失败 {len(failures)} 项，已中止。请按上方提示修复后重试。", flush=True)
        return 1
    if args.check_only:
        print("\n全部检查通过（--check-only，未启动服务）。", flush=True)
        return 0

    print("== 4/4 启动前后端（单 worker，仅 IPv4 回环地址） ==", flush=True)
    backend = start_backend(args.port)
    frontend = start_frontend()
    procs = [p for p in (backend, frontend) if p is not None]
    readiness_urls = [f"http://{BACKEND_HOST}:{args.port}/api/voices"]
    if frontend is not None:
        readiness_urls.append(FRONTEND_URL)
    try:
        ready, failed_proc = wait_http_ready(procs, readiness_urls)
        if not ready:
            if failed_proc is not None:
                print(f"[ERROR] 子进程 pid={failed_proc.pid} 意外退出，停止其余服务。",
                      flush=True)
            else:
                log_names = ["backend.log"]
                if frontend is not None:
                    log_names.append("frontend.log")
                log_hint = "、".join(str(LOG_DIR / name) for name in log_names)
                print(f"[ERROR] 服务未在 30 秒内就绪（需 HTTP 200: "
                      f"{', '.join(readiness_urls)}），详见 {log_hint}", flush=True)
            return 1
        print(f"[OK] 后端: http://{BACKEND_HOST}:{args.port}（日志 server/logs/backend.log）",
              flush=True)
        if frontend is not None:
            print(f"[OK] 前端 dev server 启动中（访问 {FRONTEND_URL}，"
                  f"日志 server/logs/frontend.log）", flush=True)
        else:
            print("[RESERVED] 前端未启动（web/ 待 T-005 建设）。", flush=True)
        if frontend is not None and should_open_browser(args.no_browser):
            try:
                opened = webbrowser.open_new_tab(FRONTEND_URL)
            except Exception:
                opened = False
            if not opened:
                print(f"自动打开浏览器失败，请手动访问: {FRONTEND_URL}", flush=True)
        print("按 Ctrl+C 停止全部服务。", flush=True)
        while True:
            time.sleep(1)
            for p in procs:
                if p.poll() is not None:
                    print(f"[ERROR] 子进程 pid={p.pid} 意外退出，停止其余服务。", flush=True)
                    return 1
    except KeyboardInterrupt:
        print("\n正在停止服务…", flush=True)
        return 0
    finally:
        for p in procs:
            kill_tree(p)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())