"""T-037 formal acceptance: runtime-directory resolution, settings schema,
self-check ``installable`` classification, disk pre-flight and CLI forwarding.

Runs headlessly on ``server/asr/.venv/Scripts/python.exe -m pytest``.  The
Electron source is compiled with tsc into tests/.tmp/t037/js (never into
web/desktop/build) and the real compiled functions are executed through
tests/web/t037_js_probe.cjs -- no Electron process and no GUI window.

T-040 取代说明（docs/tasks/T-040-runtime-resolution-wizard-step1.md 契约 1/3）：
运行时/模型根的解析语义已由 T-037 的 “env → settings → legacy 三档” 改为
“安装态固定 ``<安装目录>\\runtime`` / ``<安装目录>\\models``（忽略 env）、开发态
env → 缺省 ``%APPDATA%\\studyHack\\runtime``”，``settings.runtime_directory`` 与
``resolveRuntimeRoot``/``requireRuntimeRoot``/``defaultRuntimeRootForDataDirectory``
均已删除。下面这些用例按 T-040 语义对 ``resolvePaths``/``defaultPaths``/
``pathArguments`` 做真实断言，而不是删掉；settings 读写容错、``validateRuntimeDirectory``
错误码、``installable`` 分类、磁盘预检、CLI 转发这些 T-037 仍然有效的部分原样保留。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = TESTS_DIR.parent
SERVER_DIR = REPO_ROOT / "server"
WEB_DIR = REPO_ROOT / "web"
DESKTOP_SRC = WEB_DIR / "desktop" / "src"
TMP_DIR = TESTS_DIR / ".tmp" / "t037"
BUILD_DIR = TMP_DIR / "js"
PROBE_SCRIPT = TESTS_DIR / "web" / "t037_js_probe.cjs"
NODE = shutil.which("node")
TSC = WEB_DIR / "node_modules" / "typescript" / "lib" / "tsc.js"

sys.path.insert(0, str(SERVER_DIR))
import desktop as desktop_cli  # noqa: E402
import desktop_check as dc  # noqa: E402
import runtime_bootstrap as rb  # noqa: E402


@pytest.fixture(scope="session")
def compiled_js():
    """Compile current desktop TS into tests/ only; stale build/ is never used."""
    if not NODE or not TSC.is_file():
        pytest.skip("node or web/node_modules tsc unavailable")
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    cmd = [
        NODE, str(TSC), "-p", str(WEB_DIR / "desktop" / "tsconfig.json"),
        "--outDir", str(BUILD_DIR), "--sourceMap", "false",
    ]
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    result = subprocess.run(cmd, cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, "tsc failed: " + result.stdout + result.stderr
    for name in ("settings.js", "runtime.js", "main.js"):
        assert (BUILD_DIR / name).is_file(), name
    return BUILD_DIR


def probe(compiled_js, action, **payload):
    request = {"action": action, "buildDir": str(compiled_js)}
    request.update(payload)
    result = subprocess.run(
        [NODE, str(PROBE_SCRIPT)], input=json.dumps(request),
        cwd=str(REPO_ROOT), capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=30,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert result.returncode == 0, result.stderr or result.stdout
    return json.loads(result.stdout)


# --------------------------------------------------------------- settings ---

def test_legacy_settings_read_has_no_runtime_directory(compiled_js, tmp_path):
    """契约 3/验收 3: 老机器 settings 只含 data_directory，读取不报错。"""
    file = tmp_path / "settings.json"
    file.write_text(json.dumps({"schema_version": 1, "data_directory": str(tmp_path / "data")}), encoding="utf-8")
    result = probe(compiled_js, "settings_read", file=str(file))
    assert result["ok"] is True, result
    value = result["value"]
    assert value["schema_version"] == 1
    assert "runtime_directory" not in value
    assert value["data_directory"].lower() == str(tmp_path / "data").lower()


def test_settings_write_keeps_both_fields_and_leaves_no_tmp(compiled_js, tmp_path):
    """契约 3: 原子写同时保留 data_directory 与 runtime_directory，无 .tmp 残留。"""
    file = tmp_path / "settings.json"
    values = {"dataDirectory": str(tmp_path / "data"), "runtimeDirectory": str(tmp_path / "runtime")}
    assert probe(compiled_js, "settings_write", file=str(file), values=values)["ok"] is True
    written = json.loads(file.read_text(encoding="utf-8"))
    assert written["schema_version"] == 1
    assert written["data_directory"].lower() == values["dataDirectory"].lower()
    assert written["runtime_directory"].lower() == values["runtimeDirectory"].lower()
    assert not list(tmp_path.glob("*.tmp"))
    # 再次只写数据目录时不得把运行时字段吞掉（调用方显式传入两字段）。
    values2 = {"dataDirectory": str(tmp_path / "data2"), "runtimeDirectory": written["runtime_directory"]}
    assert probe(compiled_js, "settings_write", file=str(file), values=values2)["ok"] is True
    written2 = json.loads(file.read_text(encoding="utf-8"))
    assert written2["runtime_directory"] == written["runtime_directory"]
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("bad", [123, "", "relative/runtime", None])
def test_settings_invalid_runtime_field_raises_settings_invalid(compiled_js, tmp_path, bad):
    """契约 3: 字段存在但非绝对路径/类型错 -> settings_invalid，不静默重置。"""
    file = tmp_path / "settings.json"
    payload = {"schema_version": 1, "data_directory": str(tmp_path / "data"), "runtime_directory": bad}
    file.write_text(json.dumps(payload), encoding="utf-8")
    result = probe(compiled_js, "settings_read", file=str(file))
    assert result["ok"] is False
    assert result["error"]["code"] == "settings_invalid", result
    assert json.loads(file.read_text(encoding="utf-8")) == payload  # file untouched


@pytest.mark.parametrize(
    ("candidate", "install", "code"),
    [
        ("  ", "D:/app", "runtime_directory_empty"),
        ("relative/runtime", "D:/app", "runtime_directory_invalid"),
        ("D:/app/runtime", "D:/app", "runtime_directory_in_install"),
    ],
)
def test_validate_runtime_directory_error_codes(compiled_js, tmp_path, candidate, install, code):
    """契约 6: 固定错误码，允许在数据目录内但禁止在安装目录内。"""
    result = probe(compiled_js, "validate_runtime", candidate=candidate, installRoot=str(tmp_path / install))
    assert result["ok"] is False
    assert result["error"]["code"] == code, result


def test_validate_runtime_directory_accepts_inside_data_directory(compiled_js, tmp_path):
    data = tmp_path / "data"
    result = probe(compiled_js, "validate_runtime", candidate=str(data / "runtime"), installRoot=str(tmp_path / "install"))
    assert result["ok"] is True, result
    assert (data / "runtime").is_dir()
    assert not list((data / "runtime").glob("*.tmp"))


# ------------------------------------------- runtime root resolution (T-040) ---
# 旧 `resolveRuntimeRoot`（env → settings → legacy）已删；下面全部改为对
# `runtime.resolvePaths` / `defaultPaths` 的真实调用。

RUNTIME_ENV = "STUDYHACK_RUNTIME_ROOT"
MODELS_ENV = "STUDYHACK_MODELS_DIR"


def path_options(tmp_path, *, is_packaged, env, settings=None):
    """`resolvePaths`/`defaultPaths` 的入参；settings 只用于证明它不被消费。"""
    options = {
        "isPackaged": is_packaged,
        "exeDir": str(tmp_path / "DubStudio"),
        "env": env,
        "appDataDir": str(tmp_path / "appdata"),
        "repoRoot": str(tmp_path / "repo"),
    }
    if settings is not None:
        options["settings"] = settings
    return options


def test_dev_env_wins_and_relative_env_fails(compiled_js, tmp_path):
    """T-040 契约 1（开发态）: 绝对 env 生效且 source=env；相对 env 明确失败。"""
    env_runtime = str(tmp_path / "env-root")
    env_models = str(tmp_path / "env-models")
    result = probe(
        compiled_js, "paths", fn="resolvePaths",
        options=path_options(tmp_path, is_packaged=False, env={RUNTIME_ENV: env_runtime, MODELS_ENV: env_models}),
    )
    assert result["envNames"] == {"runtime": RUNTIME_ENV, "models": MODELS_ENV}, result
    resolution = result["value"]
    assert resolution["ok"] is True, resolution
    resolved = resolution["value"]
    assert resolved["runtimeSource"] == "env"
    assert resolved["modelsSource"] == "env"
    assert Path(resolved["runtimeRoot"]) == tmp_path / "env-root"
    assert Path(resolved["modelsRoot"]) == tmp_path / "env-models"
    assert resolved["ignoredEnv"] == []  # 开发态没有“被忽略”的 env

    bad = probe(
        compiled_js, "paths", fn="resolvePaths",
        options=path_options(tmp_path, is_packaged=False, env={RUNTIME_ENV: "relative/root"}),
    )
    bad_resolution = bad["value"]
    assert bad_resolution["ok"] is False, bad
    assert bad_resolution["issue"]["code"] == "runtime_root_invalid", bad
    assert "绝对路径" in bad_resolution["issue"]["message"]
    assert "安装" in bad_resolution["issue"]["recovery"]  # 引导安装态固定根，不静默回退


def test_packaged_root_is_fixed_and_ignores_env_and_settings(compiled_js, tmp_path):
    """T-040 契约 1: 安装态固定 `<exeDir>\\{runtime,models}`，env 与 settings 都不采用。"""
    result = probe(
        compiled_js, "paths", fn="resolvePaths",
        options=path_options(
            tmp_path, is_packaged=True,
            env={RUNTIME_ENV: str(tmp_path / "env-root"), MODELS_ENV: str(tmp_path / "env-models")},
            settings={"runtime_directory": str(tmp_path / "settings-root")},
        ),
    )
    resolution = result["value"]
    assert resolution["ok"] is True, resolution
    resolved = resolution["value"]
    assert Path(resolved["runtimeRoot"]) == tmp_path / "DubStudio" / "runtime"
    assert Path(resolved["modelsRoot"]) == tmp_path / "DubStudio" / "models"
    assert resolved["runtimeSource"] == "packaged"
    assert resolved["modelsSource"] == "packaged"
    assert set(resolved["ignoredEnv"]) == {RUNTIME_ENV, MODELS_ENV}  # 忽略必须可见
    assert Path(resolved["runtimeRoot"]) != tmp_path / "settings-root"
    assert Path(resolved["runtimeRoot"]) != tmp_path / "env-root"

    # 开发态缺省档：`%APPDATA%\studyHack\runtime` + `<repoRoot>\models`；
    # 非法 settings.runtime_directory 既不抛错也不被采用。
    legacy = probe(
        compiled_js, "paths", fn="resolvePaths",
        options=path_options(
            tmp_path, is_packaged=False, env={},
            settings={"runtime_directory": "not/absolute"},
        ),
    )
    legacy_resolution = legacy["value"]
    assert legacy_resolution["ok"] is True, legacy
    legacy_value = legacy_resolution["value"]
    assert legacy_value["runtimeSource"] == "legacy_default"
    assert legacy_value["modelsSource"] == "legacy_default"
    assert Path(legacy_value["runtimeRoot"]) == tmp_path / "appdata" / "studyHack" / "runtime"
    assert Path(legacy_value["modelsRoot"]) == tmp_path / "repo" / "models"
    assert legacy_value["ignoredEnv"] == []

    runtime_source = (DESKTOP_SRC / "runtime.ts").read_text(encoding="utf-8")
    assert "readSettings" not in runtime_source  # 解析侧不读 settings，零消费


def test_new_install_prefill_is_packaged_runtime_root(compiled_js, tmp_path):
    """T-040 契约 3: ① 预填 `<安装目录>\\runtime`，不再按数据目录拼 runtime。"""
    result = probe(
        compiled_js, "paths", fn="defaultPaths",
        options=path_options(tmp_path, is_packaged=True, env={}),
    )
    resolved = result["value"]
    assert Path(resolved["runtimeRoot"]) == tmp_path / "DubStudio" / "runtime"
    assert Path(resolved["modelsRoot"]) == tmp_path / "DubStudio" / "models"
    assert resolved["runtimeSource"] == "packaged"
    assert resolved["ignoredEnv"] == []  # defaultPaths 不看 env，也就不需要上报

    main_source = (DESKTOP_SRC / "main.ts").read_text(encoding="utf-8")
    assert "defaultRuntimeRootForDataDirectory" not in main_source  # 旧预填入口已删
    assert "return defaultPaths(pathOptions());" in main_source  # 快照回退走缺省根
    assert "runtimeDirectoryReadOnly: true" in main_source  # ① 只读
    assert "runtimeDirectory: paths.runtimeRoot" in main_source
    assert "modelsDirectory: paths.modelsRoot" in main_source
    # `defaultRuntimeRoot` 只剩“旧数据只读提示”一个用途，不参与解析。
    assert "defaultRuntimeRoot(appDataDirectory)" in main_source


def test_runtime_root_has_single_source_in_consumers():
    """T-040 契约 1/2: 唯一真源是 runtime.ts 的 resolvePaths；消费方只取结果。"""
    runtime_source = (DESKTOP_SRC / "runtime.ts").read_text(encoding="utf-8")
    main_source = (DESKTOP_SRC / "main.ts").read_text(encoding="utf-8")
    sidecar_source = (DESKTOP_SRC / "sidecar.ts").read_text(encoding="utf-8")
    setup_source = (WEB_DIR / "desktop" / "setup" / "setup.js").read_text(encoding="utf-8")

    assert runtime_source.count("export function resolvePaths(") == 1
    assert runtime_source.count("export function defaultPaths(") == 1
    assert runtime_source.count("const APP_DIRECTORY_NAME = ") == 1
    for name, text in (("main.ts", main_source), ("sidecar.ts", sidecar_source), ("setup.js", setup_source)):
        assert "APP_DIRECTORY_NAME" not in text, name
        assert "export function resolvePaths" not in text, name

    # 旧入口（T-037 的 runtimeRootResolution/requireRuntimeRoot）必须彻底消失，不允许留第二真源。
    for stale in ("runtimeRootResolution(", "function requireRuntimeRoot(", "resolveRuntimeRoot(", "defaultRuntimeRootForDataDirectory"):
        assert stale not in main_source, stale
        assert stale not in sidecar_source, stale
        assert stale not in setup_source, stale
    assert "'--runtime-root', requireRuntimeRoot()" not in main_source
    assert "STUDYHACK_RUNTIME_ROOT: runtimeRoot.value" not in main_source  # 旧硬编码注入已删

    # main：快照/自检/计划/安装/解释器都从 `requirePaths()` 取同一次解析。
    assert "return resolvePaths({ ...pathOptions(), env: process.env });" in main_source
    assert "isPackaged: app.isPackaged" in main_source
    assert main_source.count("requirePaths()") >= 5
    assert main_source.count("...pathArguments(") >= 3

    # sidecar：两键始终注入，且值只来自同一个 ResolvedPaths（不自己再解析）。
    assert "[RUNTIME_ROOT_ENV]: options.paths.runtimeRoot" in sidecar_source
    assert "[MODELS_DIR_ENV]: options.paths.modelsRoot" in sidecar_source
    assert "paths: ResolvedPaths" in sidecar_source
    assert not re.search(r"import\s*\{[^}]*\bresolvePaths\b", sidecar_source)

    # 渲染层（setup.js）不解析、不读 settings 旧字段。
    assert "resolvePaths" not in setup_source
    assert "runtime_directory" not in setup_source


# ------------------------------------------------------ installable/schema ---

def _fake_item(check_id, status, recovery="按提示处理后重新检测。"):
    return dc._item(check_id, status, "synthetic detail", recovery)


def test_check_report_installable_flags_and_ok_unchanged(monkeypatch, tmp_path):
    """验收 4: 9 id / 4 status 不变；三项 installable=true，ok 语义不变。"""
    statuses = {check_id: "PASS" for check_id in dc.CHECK_IDS}
    statuses.update({"python_runtime": "FAIL", "ffmpeg": "FAIL", "model_asr": "UNKNOWN", "vram": "WARN"})
    patches = {
        "check_python_runtime": lambda runtime=None: _fake_item("python_runtime", statuses["python_runtime"]),
        "check_ffmpeg": lambda project_root=None: _fake_item("ffmpeg", statuses["ffmpeg"]),
        "check_ffprobe": lambda project_root=None: _fake_item("ffprobe", statuses["ffprobe"]),
        "check_gpu": lambda: _fake_item("gpu", statuses["gpu"]),
        "check_vram": lambda: _fake_item("vram", statuses["vram"]),
        "check_model_asr": lambda project_root, data_directory: _fake_item("model_asr", statuses["model_asr"]),
        "check_model_tts": lambda project_root, data_directory: _fake_item("model_tts", statuses["model_tts"]),
        "check_ollama": lambda: _fake_item("ollama", statuses["ollama"]),
        "check_disk": lambda data_directory: _fake_item("disk", statuses["disk"]),
    }
    for name, fn in patches.items():
        monkeypatch.setattr(dc, name, fn)
    report = dc.run_checks(tmp_path, tmp_path, tmp_path / "runtime-root")
    assert set(dc.CHECK_IDS) == {
        "python_runtime", "ffmpeg", "ffprobe", "gpu", "vram", "model_asr", "model_tts", "ollama", "disk",
    }
    assert [item["id"] for item in report["items"]] == list(dc.CHECK_IDS)
    assert {item["status"] for item in report["items"]} <= set(dc.STATUSES)
    by_id = {item["id"]: item for item in report["items"]}
    assert {key for key, value in by_id.items() if value["installable"] is True} == set(dc.INSTALLABLE_CHECK_IDS)
    assert "第③步" in by_id["python_runtime"]["recovery"]  # 可安装 FAIL 文案同源
    assert "第③步" not in by_id["ffmpeg"]["recovery"]  # 非安装类仍是手工修复
    assert "第③步" in by_id["model_asr"]["recovery"]  # 可安装 UNKNOWN 同样提示
    assert report["ok"] is False  # FAIL/UNKNOWN 不因可安装而变 PASS
    statuses.update({"python_runtime": "PASS", "ffmpeg": "PASS", "model_asr": "PASS"})
    assert dc.run_checks(tmp_path, tmp_path, tmp_path / "runtime-root")["ok"] is True  # WARN 不阻断


def test_installable_classification_is_backend_truth():
    assert dc.INSTALLABLE_CHECK_IDS == ("python_runtime", "model_asr", "model_tts")
    assert all(dc._item(cid, "FAIL", "x")["installable"] for cid in dc.INSTALLABLE_CHECK_IDS)
    assert not any(
        dc._item(cid, "FAIL", "x")["installable"]
        for cid in dc.CHECK_IDS if cid not in dc.INSTALLABLE_CHECK_IDS
    )


# ------------------------------------------------------------ disk preflight ---

def test_disk_preflight_shortfall_reports_required_space(monkeypatch, tmp_path):
    """验收 8: 分卷预检低于阈值 FAIL，文案含所需空间；不改 ok。"""
    data = tmp_path / "data"
    runtime = tmp_path / "runtime-root"
    monkeypatch.setattr(dc, "_free_bytes", lambda path: 1)
    plan = dc.build_install_plan(tmp_path, data, runtime)
    plan_preflight = plan["disk_preflight"]
    assert plan_preflight["ok"] is False
    assert plan_preflight["failures"]
    text = rb.describe_disk_failure(plan_preflight)
    assert "需要" in text and "GiB" in text, text
    report_preflight = dc._install_disk_preflight(tmp_path, data, runtime)
    assert report_preflight["runtime_root"] == str(runtime)
    assert report_preflight["data_directory"] == str(data)
    assert report_preflight["failures"]


def test_plan_runtime_root_matches_settings_and_steps(monkeypatch, tmp_path):
    """验收 2/8: plan.runtime_root 与设置解析结果一致；runtime 步骤写 runtime_root。"""
    runtime = tmp_path / "chosen-runtime"
    data = tmp_path / "data"
    plan = dc.build_install_plan(tmp_path, data, runtime)
    assert plan["runtime_root"] == str(runtime)
    runtime_steps = [s for s in plan["steps"] if s.get("writes") == "runtime_root"]
    assert runtime_steps
    assert all(str(Path(s["target"])).lower().startswith(str(runtime).lower()) for s in runtime_steps)


# ---------------------------------------------------------- CLI forwarding ---

def test_check_json_forwards_runtime_root(monkeypatch, tmp_path):
    """--check-json 经 desktop.py 转发到 desktop_check：T-040 起两个根都显式转发。"""
    root = tmp_path / "runtime-root"
    models = tmp_path / "install" / "models"
    captured = {}

    def fake_run_checks(project_root=None, data_directory=None, runtime_root=None, models_dir=None):
        captured.update(
            project_root=project_root, data_directory=data_directory,
            runtime_root=runtime_root, models_dir=models_dir,
        )
        return {"schema_version": 1, "ok": True, "items": []}

    monkeypatch.setattr(dc, "run_checks", fake_run_checks)
    args = desktop_cli.build_parser().parse_args(
        ["--check-json", "--data-dir", str(tmp_path / "data"), "--runtime-root", str(root),
         "--models-dir", str(models)]
    )
    assert desktop_cli._setup_mode_exit_code(args) == 0
    assert captured["runtime_root"] == root, captured
    assert captured["models_dir"] == models, captured  # T-040 冻结契约 2：模型根同样显式传
    assert captured["data_directory"] == tmp_path / "data"

    # 不传 --models-dir 时保持 None（python 侧用自身缺省，不猜安装目录）。
    bare = desktop_cli.build_parser().parse_args(
        ["--check-json", "--data-dir", str(tmp_path / "data"), "--runtime-root", str(root)]
    )
    assert desktop_cli._setup_mode_exit_code(bare) == 0
    assert captured["models_dir"] is None, captured


def test_plan_json_cli_prints_runtime_root(monkeypatch, tmp_path):
    """真实 CLI（无模型/无网络）读回 JSON，确认 --runtime-root 生效。"""
    root = tmp_path / "runtime-root"
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [sys.executable, "-m", "desktop", "--plan-json", "--data-dir", str(tmp_path / "data"),
         "--runtime-root", str(root)],
        cwd=str(SERVER_DIR), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=60,
    )
    assert result.returncode == 0, result.stderr
    plan = json.loads(result.stdout)
    assert plan["runtime_root"] == str(root)


def test_install_argv_uses_same_runtime_root(compiled_js):
    """T-040 契约 2: install argv 的两个根与自检/计划同源，只经 `pathArguments` 产出。"""
    source = (DESKTOP_SRC / "main.ts").read_text(encoding="utf-8")
    start = source.index("async function startInstall(")
    end = source.index("\nasync function ", start + 10)
    body = source[start:end]
    assert "'--install', '--plan-id', planId, '--accepted'" in body
    assert "const paths = requirePaths();" in body
    assert "...pathArguments(paths)" in body
    assert "'--data-dir', dataDirectory" in body
    # 根参数只有 `pathArguments` 一个出口：install 体内不得再手写字面量。
    assert "'--runtime-root'" not in body
    assert "'--models-dir'" not in body
    assert "'--runtime-root', requireRuntimeRoot()" not in source

    # 真跑编译后的 pathArguments：两个 flag 都在，值就是传进去的同一次解析结果。
    produced = probe(
        compiled_js, "path_arguments",
        paths={"runtimeRoot": str(Path("D:/installed/runtime")), "modelsRoot": str(Path("D:/installed/models"))},
    )
    assert produced["argv"] == [
        "--runtime-root", str(Path("D:/installed/runtime")),
        "--models-dir", str(Path("D:/installed/models")),
    ], produced

    # 自检/计划/安装三条 spawn 都带 `pathArguments`，没有第二条拼根路径的路。
    for flag in ("'--check-json'", "'--plan-json'", "'--install'"):
        index = source.index("'-m', 'desktop', " + flag)
        assert "pathArguments(" in source[index:index + 500], flag
