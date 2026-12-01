"""T-040 formal acceptance -- packaged runtime/models roots + wizard step 1 read-only.

Card: docs/tasks/T-040-runtime-resolution-wizard-step1.md ("验收 2").
The Python side never re-implements the resolution: `npm --prefix web run
desktop:compile` emits the real compiled `runtime.js`, and a tiny node probe
loads it and calls the exported `resolvePaths` / `defaultPaths` / exports.

Covered (behaviour, node):
  * isPackaged=True + env set -> `<exeDir>\\runtime` / `<exeDir>\\models`,
    source `packaged`, ignoredEnv lists both root env names;
  * isPackaged=False + absolute env -> source `env`, resolved values;
  * dev without env -> `%APPDATA%\\studyHack\\runtime` (legacy_default) and
    `<repoRoot>\\models`;
  * dev relative env -> explicit `runtime_root_invalid` / `models_dir_invalid`
    issues (no throw, no silent fallback);
  * invalid `settings.runtime_directory` -> neither thrown nor adopted.

Covered (static source contracts):
  * runtime.ts is the single place that joins the two roots; no second join in
    main/sidecar/settings/preload/setup;
  * `settings.runtime_directory` has zero consumers on the resolution path;
  * check / plan / install argv all carry `--runtime-root` and `--models-dir`
    from `resolvePaths`, and the sidecar env carries both names;
  * setup step 1 renders runtime/models as read-only text (no input, no
    choose/use runtime buttons) and the legacy-data notice offers no delete or
    migration control;
  * ③ volume grouping maps `runtime_root`/`models_root` to the install volume
    and keeps `data_directory` on its own volume.

The Electron/CDP packaged run is NOT executed here; it belongs to
tests/web/verify_t040_wizard_step1.ps1 (marked MANUAL there, never PASS).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = TESTS_DIR.parent
WEB_DIR = REPO_ROOT / "web"
DESKTOP_SRC = WEB_DIR / "desktop" / "src"
DESKTOP_SETUP = WEB_DIR / "desktop" / "setup"
DESKTOP_BUILD = WEB_DIR / "desktop" / "build"
TMP_DIR = TESTS_DIR / ".tmp" / "t040"

NODE = shutil.which("node")
NPM = shutil.which("npm")

# `desktop:compile` writes `web/desktop/build` (desktop/tsconfig.json outDir);
# the card text says `web/build/runtime.js`, so both are probed in that order.
RUNTIME_JS_CANDIDATES = (WEB_DIR / "build" / "runtime.js", DESKTOP_BUILD / "runtime.js")

EXE_DIR = r"D:\Program Files\DubStudio"
EXE_RUNTIME = os.path.join(EXE_DIR, "runtime")
EXE_MODELS = os.path.join(EXE_DIR, "models")
APPDATA_DIR = r"C:\Users\tester\AppData\Roaming"
LEGACY_RUNTIME = os.path.join(APPDATA_DIR, "studyHack", "runtime")
REPO_DIR = r"D:\you-can-do-it"
REPO_MODELS = os.path.join(REPO_DIR, "models")
ENV_RUNTIME = r"E:\elsewhere\runtime"
ENV_MODELS = r"E:\elsewhere\models"

RUNTIME_ENV_NAME = "STUDYHACK_RUNTIME_ROOT"
MODELS_ENV_NAME = "STUDYHACK_MODELS_DIR"


# --------------------------------------------------------------------- utils --

def _same(left: str, right: str) -> bool:
    return os.path.normcase(os.path.normpath(left)) == os.path.normcase(os.path.normpath(right))


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _code_lines(path: Path) -> list[tuple[int, str]]:
    """Source lines with block comments and full-line // comments removed."""
    text = re.sub(r"/\*.*?\*/", "", _read(path), flags=re.DOTALL)
    lines = []
    for index, line in enumerate(text.splitlines(), start=1):
        if line.lstrip().startswith("//"):
            continue
        lines.append((index, line))
    return lines


def _only(path: Path, needle: str) -> list[tuple[int, str]]:
    return [(number, line) for number, line in _code_lines(path) if needle in line]


def _data_panel() -> str:
    html = _read(DESKTOP_SETUP / "index.html")
    start = html.index('data-panel="data"')
    end = html.index('data-panel="checks"')
    return html[start:end]


# ------------------------------------------------------------------ fixtures --

PROBE_SOURCE = r"""
'use strict';
const fs = require('node:fs');
const request = JSON.parse(fs.readFileSync(0, 'utf8'));
const runtime = require(request.runtimeJs);
const cases = [];
for (const item of request.cases) {
  const fn = runtime[item.fn];
  const record = { name: item.name, fn: item.fn };
  try {
    if (typeof fn !== 'function') throw new Error('missing export: ' + item.fn);
    record.status = 'ok';
    record.value = fn(item.options);
  } catch (error) {
    record.status = 'throw';
    record.message = String((error && error.message) || error);
  }
  cases.push(record);
}
process.stdout.write(JSON.stringify({
  runtimeJs: request.runtimeJs,
  envNames: { runtime: runtime.RUNTIME_ROOT_ENV, models: runtime.MODELS_DIR_ENV },
  cases,
}));
"""


@pytest.fixture(scope="session")
def compiled_runtime() -> Path:
    """Run the real desktop compile, then hand back the compiled runtime.js."""
    if not NODE or not NPM:
        pytest.skip("node/npm unavailable")
    result = subprocess.run(
        [NPM, "--prefix", str(WEB_DIR), "run", "desktop:compile"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=1500,
    )
    assert result.returncode == 0, (
        "desktop:compile failed\n"
        + (result.stdout or "")[-4000:]
        + "\n"
        + (result.stderr or "")[-4000:]
    )
    for candidate in RUNTIME_JS_CANDIDATES:
        if candidate.is_file():
            return candidate
    pytest.fail("runtime.js not found after desktop:compile: " + ", ".join(str(p) for p in RUNTIME_JS_CANDIDATES))


@pytest.fixture(scope="session")
def probe(compiled_runtime: Path):
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    script = TMP_DIR / "probe_runtime.cjs"
    script.write_text(PROBE_SOURCE, encoding="utf-8")

    def run(cases):
        request = {"runtimeJs": str(compiled_runtime), "cases": cases}
        result = subprocess.run(
            [NODE, str(script)],
            input=json.dumps(request),
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        assert result.returncode == 0, result.stderr or result.stdout
        output = json.loads(result.stdout)
        by_name = {entry["name"]: entry for entry in output["cases"]}
        for name, entry in by_name.items():
            assert entry["status"] == "ok", f"{name} failed: {entry.get('message')}"
        return output, by_name

    return run


def _value(by_name, name):
    entry = by_name[name]
    assert entry["status"] == "ok", entry.get("message")
    return entry["value"]


# -------------------------------------------------------- behaviour (node) ---

def test_exported_env_names_are_frozen(probe):
    """`STUDYHACK_*` names are frozen contract 6 (no rename)."""
    output, _ = probe([])
    assert output["envNames"]["runtime"] == RUNTIME_ENV_NAME
    assert output["envNames"]["models"] == MODELS_ENV_NAME


def test_packaged_fixed_roots_and_ignored_env(probe):
    """验收 2: isPackaged=true + env -> <exeDir>\\{runtime,models}, source=packaged."""
    _, by_name = probe(
        [
            {
                "name": "packaged_env",
                "fn": "resolvePaths",
                "options": {
                    "isPackaged": True,
                    "exeDir": EXE_DIR,
                    "env": {RUNTIME_ENV_NAME: ENV_RUNTIME, MODELS_ENV_NAME: ENV_MODELS},
                    "appDataDir": APPDATA_DIR,
                    "repoRoot": REPO_DIR,
                },
            }
        ]
    )
    value = _value(by_name, "packaged_env")
    assert value["ok"] is True
    resolved = value["value"]
    assert _same(resolved["runtimeRoot"], EXE_RUNTIME)
    assert _same(resolved["modelsRoot"], EXE_MODELS)
    assert resolved["runtimeSource"] == "packaged"
    assert resolved["modelsSource"] == "packaged"
    assert set(resolved["ignoredEnv"]) == {RUNTIME_ENV_NAME, MODELS_ENV_NAME}


def test_packaged_without_env_ignores_nothing(probe):
    _, by_name = probe(
        [
            {
                "name": "packaged_clean",
                "fn": "resolvePaths",
                "options": {
                    "isPackaged": True,
                    "exeDir": EXE_DIR,
                    "env": {},
                    "appDataDir": APPDATA_DIR,
                    "repoRoot": REPO_DIR,
                },
            }
        ]
    )
    resolved = _value(by_name, "packaged_clean")["value"]
    assert _same(resolved["runtimeRoot"], EXE_RUNTIME)
    assert _same(resolved["modelsRoot"], EXE_MODELS)
    assert resolved["ignoredEnv"] == []


def test_packaged_default_paths_do_not_join_twice(probe):
    """`defaultPaths` (snapshot fallback) hands back the same packaged roots."""
    _, by_name = probe(
        [
            {
                "name": "packaged_default",
                "fn": "defaultPaths",
                "options": {"isPackaged": True, "exeDir": EXE_DIR, "appDataDir": APPDATA_DIR, "repoRoot": REPO_DIR},
            }
        ]
    )
    resolved = _value(by_name, "packaged_default")
    assert _same(resolved["runtimeRoot"], EXE_RUNTIME)
    assert _same(resolved["modelsRoot"], EXE_MODELS)
    assert resolved["runtimeSource"] == "packaged"
    assert resolved["ignoredEnv"] == []


def test_dev_env_wins_source_env(probe):
    """验收 2: isPackaged=false + env -> source=env."""
    _, by_name = probe(
        [
            {
                "name": "dev_env",
                "fn": "resolvePaths",
                "options": {
                    "isPackaged": False,
                    "exeDir": EXE_DIR,
                    "env": {RUNTIME_ENV_NAME: ENV_RUNTIME, MODELS_ENV_NAME: ENV_MODELS},
                    "appDataDir": APPDATA_DIR,
                    "repoRoot": REPO_DIR,
                },
            }
        ]
    )
    resolved = _value(by_name, "dev_env")["value"]
    assert resolved["runtimeSource"] == "env"
    assert resolved["modelsSource"] == "env"
    assert _same(resolved["runtimeRoot"], ENV_RUNTIME)
    assert _same(resolved["modelsRoot"], ENV_MODELS)
    assert resolved["ignoredEnv"] == []


def test_dev_without_env_is_legacy_default(probe):
    """验收 2: dev no env -> %APPDATA%\\studyHack\\runtime, legacy_default."""
    _, by_name = probe(
        [
            {
                "name": "dev_default",
                "fn": "resolvePaths",
                "options": {
                    "isPackaged": False,
                    "exeDir": EXE_DIR,
                    "env": {},
                    "appDataDir": APPDATA_DIR,
                    "repoRoot": REPO_DIR,
                },
            }
        ]
    )
    resolved = _value(by_name, "dev_default")["value"]
    assert resolved["runtimeSource"] == "legacy_default"
    assert resolved["modelsSource"] == "legacy_default"
    assert _same(resolved["runtimeRoot"], LEGACY_RUNTIME)
    assert _same(resolved["modelsRoot"], REPO_MODELS)


def test_dev_blank_env_falls_back_to_default(probe):
    _, by_name = probe(
        [
            {
                "name": "dev_blank",
                "fn": "resolvePaths",
                "options": {
                    "isPackaged": False,
                    "exeDir": EXE_DIR,
                    "env": {RUNTIME_ENV_NAME: "   ", MODELS_ENV_NAME: ""},
                    "appDataDir": APPDATA_DIR,
                    "repoRoot": REPO_DIR,
                },
            }
        ]
    )
    resolved = _value(by_name, "dev_blank")["value"]
    assert resolved["runtimeSource"] == "legacy_default"
    assert _same(resolved["runtimeRoot"], LEGACY_RUNTIME)


def test_dev_relative_runtime_env_is_explicit_error(probe):
    """验收 2: relative env -> runtime_root_invalid (no throw, ok=false)."""
    _, by_name = probe(
        [
            {
                "name": "dev_relative_runtime",
                "fn": "resolvePaths",
                "options": {
                    "isPackaged": False,
                    "exeDir": EXE_DIR,
                    "env": {RUNTIME_ENV_NAME: r"relative\runtime"},
                    "appDataDir": APPDATA_DIR,
                    "repoRoot": REPO_DIR,
                },
            }
        ]
    )
    resolution = _value(by_name, "dev_relative_runtime")
    assert resolution["ok"] is False
    assert resolution["issue"]["code"] == "runtime_root_invalid"
    assert "runtime" in resolution["issue"]["message"].lower()


def test_dev_relative_models_env_is_explicit_error(probe):
    _, by_name = probe(
        [
            {
                "name": "dev_relative_models",
                "fn": "resolvePaths",
                "options": {
                    "isPackaged": False,
                    "exeDir": EXE_DIR,
                    "env": {MODELS_ENV_NAME: "models"},
                    "appDataDir": APPDATA_DIR,
                    "repoRoot": REPO_DIR,
                },
            }
        ]
    )
    resolution = _value(by_name, "dev_relative_models")
    assert resolution["ok"] is False
    assert resolution["issue"]["code"] == "models_dir_invalid"


def test_invalid_settings_runtime_directory_is_not_adopted(probe):
    """验收 2: invalid settings.runtime_directory -> no throw, no adoption.

    `settings` is not an input of the resolution at all; the legacy field is
    passed alongside to prove it is ignored in both modes.
    """
    _, by_name = probe(
        [
            {
                "name": "dev_bad_settings",
                "fn": "resolvePaths",
                "options": {
                    "isPackaged": False,
                    "exeDir": EXE_DIR,
                    "env": {},
                    "appDataDir": APPDATA_DIR,
                    "repoRoot": REPO_DIR,
                    "settings": {"runtime_directory": r"relative\settings-runtime"},
                },
            },
            {
                "name": "packaged_bad_settings",
                "fn": "resolvePaths",
                "options": {
                    "isPackaged": True,
                    "exeDir": EXE_DIR,
                    "env": {},
                    "appDataDir": APPDATA_DIR,
                    "repoRoot": REPO_DIR,
                    "settings": {"runtime_directory": r"F:\legacy\runtime"},
                },
            },
        ]
    )
    dev = _value(by_name, "dev_bad_settings")
    assert dev["ok"] is True
    assert dev["value"]["runtimeSource"] == "legacy_default"
    assert _same(dev["value"]["runtimeRoot"], LEGACY_RUNTIME)

    packaged = _value(by_name, "packaged_bad_settings")
    assert packaged["ok"] is True
    assert _same(packaged["value"]["runtimeRoot"], EXE_RUNTIME)
    assert packaged["value"]["runtimeSource"] == "packaged"


# -------------------------------------------------- static: single source -----

def test_runtime_ts_is_the_only_place_joining_the_two_roots():
    """冻结契约 1: `runtime.ts` 之外不得再拼 runtime/models 根。"""
    join_with_root = re.compile(r"path\.(?:join|resolve)\([^;\n]*['\"](?:runtime|models)['\"]")
    separated_literal = re.compile(r"['\"][^'\"]*[\\/](?:runtime|models)(?:[\\/][^'\"]*)?['\"]")
    files = [p for p in DESKTOP_SRC.glob("*.ts") if p.name != "runtime.ts"]
    files += sorted(DESKTOP_SETUP.glob("*.js"))
    offenders = []
    for path in files:
        for number, line in _code_lines(path):
            stripped = line.strip()
            if stripped.startswith("import ") or " from '" in stripped or ' from "' in stripped:
                continue  # module specifiers (`./runtime`) are not filesystem roots
            if join_with_root.search(line) or separated_literal.search(line):
                offenders.append(f"{path.name}:{number}: {stripped}")
    assert offenders == [], "second place joins a runtime/models root:\n" + "\n".join(offenders)

    # The four consumers all take the value from the single resolver.
    main = _read(DESKTOP_SRC / "main.ts")
    assert re.search(r"import\s*\{[^}]*\bresolvePaths\b", main, flags=re.DOTALL)
    assert "return resolvePaths({ ...pathOptions(), env: process.env });" in main
    assert "return defaultPaths(pathOptions());" in main
    # app.isPackaged is read in the main process and handed to the pure function.
    assert "isPackaged: app.isPackaged" in main


def test_settings_runtime_directory_has_zero_consumers():
    """冻结契约 1: `settings.runtime_directory` 任何模式都不再消费。"""
    forbidden = ("resolvePaths", "defaultPaths", "pathOptions", "requirePaths", "displayPaths")
    offenders = []
    for number, line in _code_lines(DESKTOP_SRC / "main.ts"):
        if "runtime_directory" in line and any(token in line for token in forbidden):
            offenders.append(f"main.ts:{number}: {line.strip()}")
        if "runtime_directory" in line and ("runtimeRoot" in line or "modelsRoot" in line):
            offenders.append(f"main.ts:{number}: {line.strip()}")
    assert offenders == [], "runtime_directory feeds the resolution path:\n" + "\n".join(offenders)

    runtime_code = "\n".join(line for _, line in _code_lines(DESKTOP_SRC / "runtime.ts"))
    assert "runtime_directory" not in runtime_code
    assert "readSettings" not in runtime_code

    setup_js = _read(DESKTOP_SETUP / "setup.js")
    assert "runtime_directory" not in setup_js

    # The tolerant reader keeps the legacy value only to write it back verbatim.
    main = _read(DESKTOP_SRC / "main.ts")
    assert "readSettingsTolerant" in main
    assert "preservedRuntimeDirectory" in main
    assert "runtime_directory 已不再消费" in main
    # main must not import the T-037 runtime-directory validator anymore.
    assert "validateRuntimeDirectory" not in main


def test_check_plan_install_argv_always_carry_both_roots():
    """冻结契约 2: 自检/计划/install argv 显式传两个根，值唯一来自 resolvePaths。"""
    main = _read(DESKTOP_SRC / "main.ts")
    assert "['--runtime-root', paths.runtimeRoot, '--models-dir', paths.modelsRoot]" in main
    assert main.count("...pathArguments(") == 3

    runtime_flag_lines = _only(DESKTOP_SRC / "main.ts", "'--runtime-root'")
    assert len(runtime_flag_lines) == 2, runtime_flag_lines
    for number, line in runtime_flag_lines:
        assert "paths.runtimeRoot" in line, f"main.ts:{number}: {line.strip()}"

    models_flag_lines = _only(DESKTOP_SRC / "main.ts", "'--models-dir'")
    assert len(models_flag_lines) == 3, models_flag_lines
    producing = [line for _, line in models_flag_lines if "paths.modelsRoot" in line]
    assert len(producing) == 1
    assert "paths.runtimeRoot" in producing[0]

    # The same single resolution feeds check / plan / install (plus the two
    # interpreter probes and the sidecar launch): definition + 6 call sites.
    assert len(_only(DESKTOP_SRC / "main.ts", "requirePaths()")) == 7
    assert main.count("'-m', 'desktop', '--check-json'") == 1
    assert main.count("'-m', 'desktop', '--plan-json'") == 1
    assert main.count("'-m', 'desktop', '--install'") == 1
    # Both compat call sites and the install spawn route through pathArguments.
    check_index = main.index("'-m', 'desktop', '--check-json'")
    plan_index = main.index("'-m', 'desktop', '--plan-json'")
    install_index = main.index("'-m', 'desktop', '--install'")
    for index in (check_index, plan_index, install_index):
        window = main[index:index + 500]
        assert "pathArguments(" in window


def test_sidecar_injects_both_resolved_env_values():
    """冻结契约 2: sidecar 始终注入解析结果两键，值来自 options.paths。"""
    sidecar = _read(DESKTOP_SRC / "sidecar.ts")
    assert "[RUNTIME_ROOT_ENV]: options.paths.runtimeRoot" in sidecar
    assert "[MODELS_DIR_ENV]: options.paths.modelsRoot" in sidecar
    assert "paths: ResolvedPaths" in sidecar

    main = _read(DESKTOP_SRC / "main.ts")
    launch = main[main.index("async function launchSidecar"):]
    launch = launch[:launch.index("async function dialogStartPath")]
    assert "const paths = requirePaths();" in launch
    assert re.search(r"sidecar\.start\(\{[\s\S]*?\bpaths,", launch)


def test_plan_asserts_roots_equal_resolution():
    """实现要点 4: ③ plan 断言 `plan.runtime_root` / `models_root` 等于解析值。"""
    main = _read(DESKTOP_SRC / "main.ts")
    assert "samePath(payload.runtime_root, expectedPaths.runtimeRoot)" in main
    assert "plan_runtime_mismatch" in main
    assert "samePath(planModels, expectedPaths.modelsRoot)" in main
    assert "plan_models_mismatch" in main


# ------------------------------------------------- static: wizard step 1 ------

def test_legacy_notice_and_readonly_panel_in_html():
    """冻结契约 3: ① 运行时只读展示、旧数据只读提示，无删除/迁移控件。"""
    panel = _data_panel()
    assert re.search(r"<dd id=\"runtime-path\">", panel)
    assert re.search(r"<dd id=\"models-path\">", panel)
    assert "仅 runtime 与 models 可写" in panel
    assert 'id="legacy-data-note"' in panel
    assert "旧版本数据不会被迁移或沿用" in panel
    assert "手动删除" in panel

    # No runtime input / select / choose-restore button in the ① panel.
    assert not re.search(r"<input[^>]*id=\"[^\"]*runtime", panel)
    assert not re.search(r"<input[^>]*id=\"[^\"]*models", panel)
    assert "<select" not in panel
    assert not re.search(r"<button[^>]*id=\"[^\"]*(?:runtime|models)", panel)
    assert "选择运行时" not in panel

    legacy_block = panel[panel.index('id="legacy-data-note"'):]
    legacy_block = legacy_block[:legacy_block.index('id="switch-warning"')]
    assert "<button" not in legacy_block


def test_setup_js_is_readonly_and_does_not_recompute_gate():
    """① 只读渲染；② 只读 `checksGate`，不本地重算；无运行时目录通道调用。"""
    setup_js = _read(DESKTOP_SETUP / "setup.js")
    for forbidden in ("chooseRuntimeDirectory", "useRuntimeDirectory", "runtime-directory"):
        assert forbidden not in setup_js

    assert "wizard.runtimeDirectory" in setup_js
    assert "wizard.modelsDirectory" in setup_js
    assert "已忽略环境变量" in setup_js
    assert re.search(r"elements\.runtimeSourceNote\.hidden\s*=\s*ignored\.length === 0", setup_js)

    assert not re.search(r"checksGate\s*[:=]", setup_js)
    for number, line in _code_lines(DESKTOP_SETUP / "setup.js"):
        if "canAdvanceToInstall" in line:
            assert "gate.canAdvanceToInstall" in line or "wizard.checksGate.canAdvanceToInstall" in line, (
                f"setup.js:{number}: {line.strip()}"
            )

    # Legacy notice: textContent only, capped at 3, hidden when empty, no action UI.
    assert re.search(r"paths\.length === 0", setup_js)
    assert "slice(0, 3)" in setup_js
    assert "row.textContent = item" in setup_js
    render = setup_js[setup_js.index("function renderLegacyData"):]
    render = render[:render.index("function runtimeUsageText")]
    assert "createElement('button')" not in render
    assert "delete" not in render.lower()
    assert "migrat" not in render.lower()


def test_snapshot_exposes_readonly_runtime_contract():
    """实现要点 1/4: 快照只做 additive 字段，source 只取三档。"""
    protocol = _read(DESKTOP_SRC / "protocol.ts")
    assert "runtimeDirectorySource: 'packaged' | 'env' | 'legacy_default'" in protocol
    assert "runtimeDirectoryReadOnly: boolean" in protocol
    assert "legacyDataPaths: string[]" in protocol
    assert "ignoredRootEnv: string[]" in protocol

    main = _read(DESKTOP_SRC / "main.ts")
    assert "runtimeDirectoryReadOnly: true" in main
    assert "runtimeDirectory: paths.runtimeRoot" in main
    assert "modelsDirectory: paths.modelsRoot" in main
    assert "runtimeDirectorySource: paths.runtimeSource" in main
    assert "ignoredRootEnv: paths.ignoredEnv" in main
    assert "legacyDataPaths," in main
    # Snapshot never exposes an editable runtime directory default.
    assert "runtimeDirectoryDefault: paths.runtimeRoot" in main
    assert "isPackaged: app.isPackaged" in main


def test_volume_grouping_by_writes():
    """冻结契约 4: `runtime_root`/`models_root` 计入安装目录卷，`data_directory` 单独。"""
    main = _read(DESKTOP_SRC / "main.ts")
    summarize = main[main.index("async function summarizeDisk"):]
    summarize = summarize[:summarize.index("async function loadPlan")]
    assert "if (step.writes === 'runtime_root') add(plan.runtime_root" in summarize
    assert "else if (step.writes === 'models_root') add(plan.models_root ?? plan.data_directory" in summarize
    assert "else add(plan.data_directory, '数据目录', bytes);" in summarize

    compiled = DESKTOP_BUILD / "main.js"
    if compiled.is_file():
        bundle = _read(compiled)
        assert "step.writes === 'runtime_root'" in bundle
        assert "step.writes === 'models_root'" in bundle
        assert "plan.models_root" in bundle

    # Display follows the same split (③ 不再用数据目录代表模型卷).
    assert "模型写入 ${value.models_root || value.data_directory}" in _read(DESKTOP_SETUP / "setup.js")


# ------------------------------------------------------------ build parity ---

def test_compiled_artifact_matches_source_contracts(compiled_runtime):
    """The compiled JS actually carries the reviewed contract (no stale build)."""
    bundle = _read(DESKTOP_BUILD / "runtime.js")
    assert "packaged" in bundle
    assert "legacy_default" in bundle
    assert "runtime_root_invalid" in bundle
    assert "models_dir_invalid" in bundle
    assert compiled_runtime.is_file()
    # `desktop:compile` also re-emits main.js; check the argv path is compiled too.
    main_bundle = DESKTOP_BUILD / "main.js"
    if main_bundle.is_file():
        text = _read(main_bundle)
        assert "'--runtime-root'" in text
        assert "'--models-dir'" in text
