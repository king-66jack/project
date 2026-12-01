"""T-037 headless wizard-gating acceptance (no Electron process, no CDP window).

The real compiled ``checksGate`` / ``safePath`` functions are executed through
tests/web/t037_js_probe.cjs against freshly compiled JS.  Steps that truly need
a GUI (ffmpeg rename, real dialog, CDP interaction, ③→④ with real install) are
left to tests/web/verify_t037_wizard_gating.ps1 manual checklist and are NOT
claimed as automated PASS here.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = TESTS_DIR.parent
WEB_DIR = REPO_ROOT / "web"
DESKTOP = WEB_DIR / "desktop"
TMP_DIR = TESTS_DIR / ".tmp" / "t037"
BUILD_DIR = TMP_DIR / "js"
PROBE_SCRIPT = TESTS_DIR / "web" / "t037_js_probe.cjs"
NODE = shutil.which("node")
TSC = WEB_DIR / "node_modules" / "typescript" / "lib" / "tsc.js"


@pytest.fixture(scope="session")
def compiled_js():
    if not NODE or not TSC.is_file():
        pytest.skip("node or web/node_modules tsc unavailable")
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    cmd = [NODE, str(TSC), "-p", str(DESKTOP / "tsconfig.json"), "--outDir", str(BUILD_DIR), "--sourceMap", "false"]
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    result = subprocess.run(cmd, cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (BUILD_DIR / "main.js").is_file()
    return BUILD_DIR


def probe(compiled_js, action, **payload):
    request = {"action": action, "buildDir": str(compiled_js)}
    request.update(payload)
    result = subprocess.run(
        [NODE, str(PROBE_SCRIPT)], input=json.dumps(request),
        cwd=str(REPO_ROOT), capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=30,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    return json.loads(result.stdout)


def check_item(check_id, status, *, required=True, installable=None):
    item = {"id": check_id, "label": check_id, "status": status, "required": required}
    if installable is not None:
        item["installable"] = installable
    return item


def report(items, ok=False):
    return {"schema_version": 1, "ok": ok, "items": items}


CASES = [
    ("installable_fail_advances", report([
        check_item("python_runtime", "FAIL", installable=True),
        check_item("model_asr", "FAIL", installable=True),
    ]), "done"),
    ("non_installable_fail_blocks", report([
        check_item("ffmpeg", "FAIL", installable=False),
        check_item("python_runtime", "FAIL", installable=True),
    ]), "done"),
    ("installable_unknown_blocks", report([
        check_item("python_runtime", "UNKNOWN", installable=True),
    ]), "done"),
    ("non_installable_unknown_blocks", report([
        check_item("disk", "UNKNOWN", installable=False),
    ]), "done"),
    ("vram_warn_never_blocks", report([check_item("vram", "WARN", installable=False)]), "done"),
    ("all_pass", report([check_item("python_runtime", "PASS", installable=True)]), "done"),
    ("running_blocks", report([check_item("python_runtime", "FAIL", installable=True)]), "running"),
    ("missing_installable_falls_back", report([check_item("model_tts", "FAIL")]), "done"),
    ("optional_ollama_ignored", report([check_item("ollama", "FAIL", required=False, installable=False)]), "done"),
    ("no_report_blocks", None, "done"),
]


def _run_cases(compiled_js):
    return probe(compiled_js, "gate", cases=[
        {"name": name, "report": value, "state": state} for name, value, state in CASES
    ])


def test_gate_installable_fail_advances_to_install(compiled_js):
    """验收 1a: 三项可安装 FAIL 可进③，文案为“安装所需组件”，ok 不变。"""
    result = _run_cases(compiled_js)
    assert result["ids"] == ["python_runtime", "model_asr", "model_tts"]
    case = next(c for c in result["cases"] if c["name"] == "installable_fail_advances")
    gate = case["gate"]
    assert gate["canAdvanceToInstall"] is True, gate
    assert gate["installableFail"] == ["python_runtime", "model_asr"]
    assert gate["nonInstallableFail"] == [] and gate["unknown"] == []
    assert gate["nextLabel"] == result["labels"]["install"] == "下一步 · 安装所需组件"
    assert case["ok"] is False  # 放行③绝不等于把 FAIL 变 PASS


def test_gate_non_installable_fail_and_unknown_block(compiled_js):
    """验收 1b/1c: 非安装类 FAIL 与任何 UNKNOWN 均禁用下一步。"""
    result = _run_cases(compiled_js)
    by_name = {c["name"]: c for c in result["cases"]}
    for name in ("non_installable_fail_blocks", "installable_unknown_blocks",
                 "non_installable_unknown_blocks", "running_blocks", "no_report_blocks"):
        gate = by_name[name]["gate"]
        assert gate["canAdvanceToInstall"] is False, (name, gate)
        assert gate["nextLabel"] == result["labels"]["blocked"], name
    ffmpeg_gate = by_name["non_installable_fail_blocks"]["gate"]
    assert ffmpeg_gate["nonInstallableFail"] == ["ffmpeg"]
    assert ffmpeg_gate["installableFail"] == ["python_runtime"]  # 可安装项仍被分类，不是被吞掉
    assert by_name["installable_unknown_blocks"]["gate"]["unknown"] == ["python_runtime"]


def test_gate_warn_and_optional_do_not_block(compiled_js):
    """验收 1d: WARN 永不阻断；ollama required=false 不阻断。"""
    result = _run_cases(compiled_js)
    by_name = {c["name"]: c for c in result["cases"]}
    for name in ("vram_warn_never_blocks", "all_pass", "optional_ollama_ignored"):
        gate = by_name[name]["gate"]
        assert gate["canAdvanceToInstall"] is True, (name, gate)
        assert gate["nextLabel"] == result["labels"]["plan"] == "下一步 · 安装计划"
    fallback_gate = by_name["missing_installable_falls_back"]["gate"]
    assert fallback_gate["installableFail"] == ["model_tts"]
    assert fallback_gate["nextLabel"] == result["labels"]["install"]


def test_appdata_fallback_to_home_dubstudio(compiled_js):
    """app.getPath('appData') 抛错回退 <home>\\.dubstudio，并记录延迟提示原因。"""
    result = probe(
        compiled_js, "appdata", throwNames=["appData"],
        paths={"home": "C:/Users/tester", "appData": "C:/broken"},
        env={"USERPROFILE": "C:/Users/tester"},
    )
    assert result["ok"] is True, result
    value = result["value"]
    assert value["appData"].lower() == str(Path("C:/Users/tester") / ".dubstudio").lower(), value
    assert "appData" in value["startupPathIssue"]


def test_appdata_fallback_uses_userprofile_when_home_also_throws(compiled_js):
    result = probe(
        compiled_js, "appdata", throwNames=["appData", "home"], paths={},
        env={"USERPROFILE": "D:/fallback-user"},
    )
    assert result["ok"] is True
    assert result["value"]["appData"].lower() == str(Path("D:/fallback-user") / ".dubstudio").lower()


# ------------------------------------------------------ static contracts ---

def test_setup_js_only_renders_gate():
    source = (DESKTOP / "setup" / "setup.js").read_text(encoding="utf-8")
    assert "wizard.checksGate" in source
    assert "gate.canAdvanceToInstall" in source
    assert "gate.nextLabel" in source
    assert "gate.nonInstallableFail.concat(gate.unknown)" in source
    assert "INSTALLABLE_CHECK_IDS" not in source  # 禁止渲染层二次分类
    assert "resolveRuntimeRoot" not in source


def test_install_recheck_stays_on_step_three():
    source = (DESKTOP / "src" / "main.ts").read_text(encoding="utf-8")
    assert "const report = await collectChecks();" in source
    ok_branch = source[source.index("if (report && report.ok)"):]
    ok_branch = ok_branch[:ok_branch.index("} else {")]
    assert "writeOnboarding()" in ok_branch
    assert "wizardStep = 'complete'" in ok_branch
    else_branch = source[source.index("} else {", source.index("if (report && report.ok)")):]
    else_branch = else_branch[:else_branch.index("void refreshRuntimeDiskInfo()")]
    assert "wizardStep = 'install'" in else_branch
    assert "writeOnboarding" not in else_branch
    assert "state: 'succeeded'" in else_branch
    assert "仍有未通过项" in else_branch
    assert "checksGate(report, 'done')" in else_branch
    setup = (DESKTOP / "setup" / "setup.js").read_text(encoding="utf-8")
    assert "const mustFixFirst = gate.nonInstallableFail.length > 0 || gate.unknown.length > 0" in setup
    assert "const succeededWithRemaining = install.state === 'succeeded' && remaining > 0" in setup
    assert "succeededWithRemaining && mustFixFirst" in setup


def test_setup_labels_and_frozen_channels():
    setup = (DESKTOP / "setup" / "setup.js").read_text(encoding="utf-8")
    assert "'重试安装'" in setup and "'返回第②步按提示修复'" in setup
    protocol = (DESKTOP / "src" / "protocol.ts").read_text(encoding="utf-8")
    preload = (DESKTOP / "src" / "preload.ts").read_text(encoding="utf-8")
    for channel in (
        "studyhack:setup:get-state", "studyhack:setup:choose-directory", "studyhack:setup:use-directory",
        "studyhack:setup:reopen", "studyhack:setup:retry", "studyhack:setup:open-data",
        "studyhack:setup:quit", "studyhack:setup:state-changed", "studyhack:setup:check",
        "studyhack:setup:plan", "studyhack:setup:consent", "studyhack:setup:install-start",
        "studyhack:setup:install-cancel", "studyhack:setup:progress",
    ):
        assert channel in protocol
    assert protocol.count("studyhack:setup:runtime-directory") == 1
    assert "chooseRuntimeDirectory(): Promise<string | null>" in protocol
    assert "useRuntimeDirectory(directory: string, accepted: boolean): Promise<SetupSnapshot>" in protocol
    assert "useRuntimeDirectory:" in preload
    channel_values = [line for line in protocol.splitlines() if "studyhack:setup:" in line]
    assert not [line for line in channel_values if "skip" in line.lower()]  # 无跳过通道
    main = (DESKTOP / "src" / "main.ts").read_text(encoding="utf-8")
    assert "await reportStartupPathIssue();" in main  # dialog 延迟到 ready 之后
    # T-040 取代 T-037 的硬编码注入：两个根由 sidecar 从唯一解析结果注入，main 不再自己拼值。
    sidecar = (DESKTOP / "src" / "sidecar.ts").read_text(encoding="utf-8")
    assert "[RUNTIME_ROOT_ENV]: options.paths.runtimeRoot" in sidecar
    assert "[MODELS_DIR_ENV]: options.paths.modelsRoot" in sidecar
    assert "STUDYHACK_RUNTIME_ROOT: runtimeRoot.value" not in main
