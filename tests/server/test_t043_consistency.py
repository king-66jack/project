"""T-043 end-to-end acceptance -- static consistency across T-038..T-042 surfaces.

Card: ``docs/tasks/T-043-install-e2e-verify.md`` ("涉及文件" 2, "验收 2").
This file is deliberately *only* a drift gate: each card already has its own
single-point acceptance (the five ``tests/web/verify_t03x_*.ps1`` scripts plus
the per-card pytest modules).  What was missing is one place that fails when
one card's edit silently invalidates another card's frozen surface:

* ``web/desktop/electron-builder.yml`` -- appId ``com.dubstudio.desktop``,
  productName ``DubStudio``, ``nsis.include`` wired, and no ``models`` /
  ``runtime`` payload source (T-039/T-041);
* ``installer.nsh`` -- ``customInstall`` / ``customUnInstall`` /
  ``customRemoveFiles`` exist and ``customInstall`` keeps the
  CreateDirectory -> ACL -> Abort order (T-038/T-039/T-042);
* ``runtime_bootstrap`` / ``desktop`` / ``desktop_check`` -- all three CLIs
  accept ``--runtime-root`` / ``--models-dir`` and their read-only plans agree
  on ``runtime_root`` / ``models_root`` (T-039/T-040);
* plan ``writes`` values stay inside the shell's frozen enum
  ``runtime_root | models_root | data_directory`` (T-040).  Today the backend
  only emits the first two; ``data_directory`` exists as the shell's
  ``models_root ?? data_directory`` fallback, so both facts are asserted
  instead of inventing a third value;
* ``desktop_check`` -- the 9 check ids / 4 statuses / required and installable
  classification are byte-equal to the T-034/T-037 baseline;
* web sources -- IPC channel list, ``studyHackDesktop`` bridge and
  ``STUDYHACK_*`` env names keep the T-041 counts (scope: ``web/`` minus
  ``node_modules`` / ``dist`` / ``release`` / generated ``build``).

Nothing here installs, downloads, builds, starts Electron or writes product
files.  The real 26G install / 30s smoke / coexistence runs stay MANUAL in
``tests/web/verify_t043_end_to_end.ps1`` and are never counted as PASS.
"""

from __future__ import annotations

import json
import re
import sys
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVER_DIR = REPO_ROOT / "server"
WEB_DIR = REPO_ROOT / "web"
DESKTOP_DIR = WEB_DIR / "desktop"

import desktop as desktop_cli  # noqa: E402  (server/desktop.py via conftest sys.path)
import desktop_check as dc  # noqa: E402
import runtime_bootstrap as rb  # noqa: E402

BUILDER_YML = DESKTOP_DIR / "electron-builder.yml"
INSTALLER_NSH = DESKTOP_DIR / "installer.nsh"
PROTOCOL_TS = DESKTOP_DIR / "src" / "protocol.ts"
PRELOAD_TS = DESKTOP_DIR / "src" / "preload.ts"
MAIN_TS = DESKTOP_DIR / "src" / "main.ts"
RUNTIME_TS = DESKTOP_DIR / "src" / "runtime.ts"

# ---------------------------------------------------------------- baselines --
EXPECTED_APP_ID = "com.dubstudio.desktop"
EXPECTED_PRODUCT_NAME = "DubStudio"
LEGACY_APP_ID = "com.studyhack.desktop"

EXPECTED_CHECK_IDS = (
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
EXPECTED_STATUSES = ("PASS", "WARN", "FAIL", "UNKNOWN")
EXPECTED_INSTALLABLE = ("python_runtime", "model_asr", "model_tts")

# T-041 baseline (2026-12-03 re-baseline, identical scope/values as
# tests/web/test_t041_identifiers.py: web/ minus node_modules/dist/release --
# and minus the generated web/desktop/build tree that the 12-01 numbers counted).
IDENTIFIER_BASELINE = {
    "studyhack:": 39,
    "studyHackDesktop": 23,
    "STUDYHACK_": 37,
    "studyhack.last_job_id": 4,
}
CARD_EXCLUDED_DIRS = {"node_modules", "dist", "release", "build"}
# Packaging outputs are build artifacts, not sources: electron-builder also
# emits dated trees (``web/desktop/release012`` .. ``release014``) that carry a
# full copy of ``server/``/``pipeline/``.  They are excluded by exact shape --
# ``release`` + exactly three digits -- so a *source* directory whose name
# merely starts with "release" is measured again.
CARD_EXCLUDED_RELEASE_RE = re.compile(r"^release\d{3}$")
# Nine names live in shipped sources.  ``STUDYHACK_ORIGIN`` was only ever read by
# ``web/screenshots/t020-capture.mjs`` (pruned 12-01), so it is not a product env.
EXPECTED_ENV_NAMES = frozenset(
    {
        "STUDYHACK_DESKTOP_TOKEN",
        "STUDYHACK_FFMPEG_DIR",
        "STUDYHACK_JOBS_ROOT",
        "STUDYHACK_MODELS_DIR",
        "STUDYHACK_PROJECT_ROOT",
        "STUDYHACK_PYTHON",
        "STUDYHACK_PYTHON_ARCHIVE",
        "STUDYHACK_RUNTIME_ROOT",
        "STUDYHACK_VOICES_ROOT",
    }
)
EXPECTED_CHANNELS = {
    "getState": "studyhack:setup:get-state",
    "chooseDirectory": "studyhack:setup:choose-directory",
    "useDirectory": "studyhack:setup:use-directory",
    "reopenSetup": "studyhack:setup:reopen",
    "retry": "studyhack:setup:retry",
    "openData": "studyhack:setup:open-data",
    "quit": "studyhack:setup:quit",
    "stateChanged": "studyhack:setup:state-changed",
    "check": "studyhack:setup:check",
    "plan": "studyhack:setup:plan",
    "consent": "studyhack:setup:consent",
    "installStart": "studyhack:setup:install-start",
    "installCancel": "studyhack:setup:install-cancel",
    "progress": "studyhack:setup:progress",
    "runtimeDirectory": "studyhack:setup:runtime-directory",
}

# Shell-side frozen enum: the two values the backend emits today plus the
# data-directory fallback the renderer uses for ``models_root ?? data_directory``.
ALLOWED_WRITES = frozenset({"runtime_root", "models_root", "data_directory"})
EMITTED_WRITES = frozenset({"runtime_root", "models_root"})

PAYLOAD_SOURCES = (
    "../server",
    "../pipeline",
    "dist",
    "desktop/build/python",
    "desktop/build/ffmpeg",
    # T-058: optional glossary payload, carried as resources\glossary.
    "../glossary",
)


# ------------------------------------------------------------------ helpers --
def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _yaml_block(text: str, key: str) -> str:
    """Body of a top-level YAML key (up to the next column-0 line)."""
    match = re.search(r"(?m)^{0}:[ \t]*\n".format(re.escape(key)), text)
    assert match, "top-level key not found: {0}".format(key)
    start = match.end()
    following = re.search(r"(?ms)^[^\s#]", text[start:])
    end = start + (following.start() if following else len(text) - start)
    return text[start:end]


def _yaml_scalar(text: str, key: str) -> str | None:
    match = re.search(r"(?m)^{0}:[ \t]*(.+?)[ \t]*$".format(re.escape(key)), text)
    if not match:
        return None
    return match.group(1).strip().strip("\"'")


def _normalized_layout(value: str) -> str:
    return value.replace("\\", "/").strip().strip("\"'").rstrip("/").lower()


def _is_layout_root(value: str) -> bool:
    normalized = _normalized_layout(value)
    for root in ("../models", "../runtime", "models", "runtime"):
        if normalized == root or normalized.startswith(root + "/"):
            return True
    return False


def _macro_spans(text: str) -> dict[str, tuple[int, int]]:
    """name -> (start, end) line indexes of ``!macro <name>`` blocks."""
    lines = text.splitlines()
    spans: dict[str, tuple[int, int]] = {}
    for start, line in enumerate(lines):
        match = re.match(r"^\s*!macro\s+(\w+)\s*$", line)
        if not match:
            continue
        for end in range(start + 1, len(lines)):
            if lines[end].strip() == "!macroend":
                spans[match.group(1)] = (start, end)
                break
    return spans


def _channel_map(path: Path, marker: str) -> dict[str, str]:
    text = _read(path)
    start = text.index(marker)
    end = text.index("} as const;", start)
    pairs = re.findall(
        r"(?m)^\s*(\w+):\s*'(studyhack:setup:[a-z0-9-]+)',?\s*$", text[start:end]
    )
    assert len(pairs) == len(dict(pairs)), "{0}: duplicate channel keys".format(path.name)
    return dict(pairs)


def _text_files(base: Path):
    """Same enumeration as ``grep -rIo`` over text files in the card scope."""
    for path in base.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(base)
        if rel.parts[0] in CARD_EXCLUDED_DIRS:
            continue
        if any(part in CARD_EXCLUDED_DIRS for part in rel.parts[:-1]):
            continue
        if any(CARD_EXCLUDED_RELEASE_RE.match(part) for part in rel.parts[:-1]):
            continue
        data = path.read_bytes()
        if b"\x00" in data:  # binary file -- treat as unreadable text
            continue
        yield path, data.decode("utf-8", errors="ignore")


def _count_identifiers(base: Path) -> dict[str, int]:
    counts = {pattern: 0 for pattern in IDENTIFIER_BASELINE}
    for _path, text in _text_files(base):
        for pattern in counts:
            counts[pattern] += text.count(pattern)
    return counts


def _env_names(base: Path) -> set[str]:
    names: set[str] = set()
    for _path, text in _text_files(base):
        names.update(re.findall(r"STUDYHACK_[A-Z0-9_]+", text))
    return names


def _cli_plan(module, argv: list[str]) -> dict:
    buffer = StringIO()
    with redirect_stdout(buffer):
        code = module.main(list(argv))
    output = buffer.getvalue()
    assert code == 0, "{0} exited {1}: {2}".format(module.__name__, code, output[:800])
    try:
        return json.loads(output)
    except json.JSONDecodeError as exc:  # pragma: no cover - defensive
        pytest.fail("{0} did not print JSON: {1}".format(module.__name__, exc))


# ---------------------------------------- 1. electron-builder.yml (T-039/041) --
def test_t041_builder_app_id_product_and_nsis_include():
    text = _read(BUILDER_YML)

    assert _yaml_scalar(text, "appId") == EXPECTED_APP_ID
    assert _yaml_scalar(text, "productName") == EXPECTED_PRODUCT_NAME
    assert _yaml_scalar(text, "appId") != LEGACY_APP_ID

    nsis = _yaml_block(text, "nsis")
    assert re.search(r"(?m)^\s+include:\s*desktop/installer\.nsh\s*$", nsis), nsis
    assert re.search(r"(?m)^\s+shortcutName:\s*DubStudio\s*$", nsis)
    assert re.search(r"(?m)^\s+uninstallDisplayName:\s*DubStudio\s*$", nsis)
    assert re.search(r"(?m)^\s+artifactName:\s*DubStudio-", text)
    # T-038/T-041: no elevation, no per-machine install.
    assert re.search(r"(?m)^\s+perMachine:\s*false\s*$", nsis)
    assert re.search(r"(?m)^\s+allowElevation:\s*false\s*$", nsis)


def test_t039_extra_resources_ship_no_models_or_runtime_payload():
    text = _read(BUILDER_YML)
    block = _yaml_block(text, "extraResources")

    sources = re.findall(r"(?m)^\s*-\s+from:\s*(\S+)\s*$", block)
    targets = re.findall(r"(?m)^\s*to:\s*(\S+)\s*$", block)

    assert tuple(sources) == PAYLOAD_SOURCES, sources
    assert tuple(targets) == ("server", "pipeline", "web/dist", "python", "ffmpeg", "glossary")

    for value in sources + targets:
        assert not _is_layout_root(value), "models/runtime must not be a payload path: {0}".format(value)
    # The payload never gains the install-layout roots even as a target.
    assert "models" not in {_normalized_layout(target) for target in targets}
    assert "runtime" not in {_normalized_layout(target) for target in targets}
    # models/ and runtime/ are created by installer.nsh, not copied by the builder.
    assert "from: ../models" not in text and "from: ../runtime" not in text


# ------------------------------- 2. installer.nsh macros + order (T-038/39/42) --
def test_t038_t039_t042_installer_macros_exist_and_abort_order():
    text = _read(INSTALLER_NSH)
    lines = text.splitlines()
    spans = _macro_spans(text)

    for name in ("customInstall", "customUnInstall", "customRemoveFiles"):
        assert name in spans, "!macro {0} missing or unterminated".format(name)

    start, end = spans["customInstall"]
    body = lines[start : end + 1]
    body_text = "\n".join(body)

    runtime_dir = next(
        index for index, line in enumerate(body)
        if line.strip() == 'CreateDirectory "$INSTDIR\\runtime"'
    )
    models_dir = next(
        index for index, line in enumerate(body)
        if line.strip() == 'CreateDirectory "$INSTDIR\\models"'
    )
    acl_indexes = [index for index, line in enumerate(body) if "icacls.exe" in line]
    abort_indexes = [index for index, line in enumerate(body) if "Abort \"" in line]

    # T-058 adds one CreateDirectory (resources\glossary) + two ACL guards
    # (resources\glossary, resources\pipeline\asr\courses.yaml).
    assert len(acl_indexes) == 5, acl_indexes
    assert len(abort_indexes) == 8, abort_indexes  # 3 CreateDirectory + 5 ACL guards
    # CreateDirectory -> ACL -> Abort: the directories exist before icacls runs,
    # and every icacls failure is followed by an Abort (not silently ignored).
    assert max(runtime_dir, models_dir) < min(acl_indexes)
    # Nothing that grants write access may run before the glossary directory exists.
    glossary_dir = next(
        index for index, line in enumerate(body)
        if line.strip() == 'CreateDirectory "$INSTDIR\\resources\\glossary"'
    )
    assert glossary_dir < min(acl_indexes)

    for line_no in (runtime_dir, models_dir):
        window = "\n".join(body[line_no : line_no + 6])
        assert "${If} ${Errors}" in window, window
        assert "Abort \"Could not create the DubStudio" in window, window

    for acl_line in acl_indexes:
        window = "\n".join(body[acl_line : acl_line + 8])
        assert re.search(r"(?m)^\s*Pop \$0\s*$", window), window
        assert re.search(r"\$0\s*!=\s*0", window), window
        assert 'Abort "Could not secure the DubStudio installation directory."' in window, window

    # T-058 ACL: glossary subtree + courses.yaml get Users write like runtime/models,
    # appended with /grant (keep the inherited RX) and never with /inheritance:r.
    body_text = "\n".join(body)
    glossary_acl = next(
        line for line in body if '"$INSTDIR\\resources\\glossary" /grant "' in line
    )
    assert '*S-1-5-32-545:(OI)(CI)(M)' in glossary_acl, glossary_acl
    assert "/grant:r" not in glossary_acl, glossary_acl
    courses_acl = next(
        line for line in body if '"$INSTDIR\\resources\\pipeline\\asr\\courses.yaml" /grant "' in line
    )
    assert '*S-1-5-32-545:(M)' in courses_acl, courses_acl
    assert "/grant:r" not in courses_acl, courses_acl
    # Only those two resources\ objects are opened up; no blanket resources\ grant.
    resources_grants = [
        line for line in body
        if "icacls.exe" in line and '"$INSTDIR\\resources"' in line
    ]
    assert not resources_grants, resources_grants
    assert "/inheritance:r" not in glossary_acl, glossary_acl
    assert "/inheritance:r" not in courses_acl, courses_acl

    # T-042: removal is an explicit code-only whitelist; the environment roots
    # are never deleted, and no default whole-tree RMDir survives.
    remove_start, remove_end = spans["customRemoveFiles"]
    remove_lines = [line for line in lines[remove_start : remove_end + 1] if not line.strip().startswith(";")]
    remove_text = "\n".join(remove_lines)
    assert not re.search(r'\$INSTDIR\\(runtime|models)\b', remove_text), remove_text
    assert not re.search(r'(?im)^\s*RMDir\s+/r\s+"\$INSTDIR"\s*$', remove_text)
    assert 'SetOutPath $TEMP' in remove_text

    # T-058: resources\ is no longer removed as a whole; it is deleted child by
    # child while resources\glossary\** and resources\pipeline\asr\courses.yaml
    # stay.  Break any of the three skip branches and this fails.
    assert not re.search(r'(?im)^\s*RMDir\s+/r\s+"\$INSTDIR\\resources"\s*$', remove_text), remove_text
    assert re.search(r'StrCmp \$R1 "glossary" \w+', remove_text), remove_text
    assert re.search(r'StrCmp \$R1 "pipeline" \w+', remove_text), remove_text
    assert re.search(r'StrCmp \$R3 "asr" \w+', remove_text), remove_text
    assert re.search(r'StrCmp \$R5 "courses\.yaml" \w+', remove_text), remove_text
    assert 'FindFirst $R0 $R1 "$INSTDIR\\resources\\*.*"' in remove_text, remove_text

    uninstall_start, uninstall_end = spans["customUnInstall"]
    uninstall_lines = [line for line in lines[uninstall_start : uninstall_end + 1] if not line.strip().startswith(";")]
    uninstall_text = "\n".join(uninstall_lines)
    assert not re.search(r'\$INSTDIR\\(runtime|models)\b', uninstall_text)
    assert "26 GB" in uninstall_text
    # Silence-safe notice: every MessageBox is gated by IfSilent.
    assert "IfSilent" in uninstall_text
    # T-058: the kept objects get a write grant before the delete pass (same shape
    # as the resources/locales code-payload grants: failure is only logged), and
    # the notice says glossary + the course mapping stay.
    assert '"$INSTDIR\\resources\\glossary" /grant "' in uninstall_text, uninstall_text
    assert '"$INSTDIR\\resources\\pipeline\\asr\\courses.yaml" /grant "' in uninstall_text
    assert "术语表（glossary）与课程映射文件会保留" in uninstall_text


# ------------------- 3. three CLI surfaces agree on the two install roots (T-040) --
@pytest.mark.parametrize("module", [rb, dc, desktop_cli], ids=["runtime_bootstrap", "desktop_check", "desktop"])
def test_t040_cli_exposes_runtime_root_and_models_dir(module):
    parser = module.build_parser()
    options = {option for action in parser._actions for option in action.option_strings}
    assert "--runtime-root" in options, module.__name__
    assert "--models-dir" in options, module.__name__

    namespace = parser.parse_args(
        ["--runtime-root", r"C:\install\runtime", "--models-dir", r"C:\install\models"]
    )
    assert namespace.runtime_root == Path(r"C:\install\runtime")
    assert namespace.models_dir == Path(r"C:\install\models")


def test_t040_desktop_cli_forwards_both_roots_to_desktop_check():
    source = _read(SERVER_DIR / "desktop.py")
    assert re.search(r'"--runtime-root",\s*str\(args\.runtime_root\)', source), source
    assert re.search(r'"--models-dir",\s*str\(args\.models_dir\)', source), source
    # The forwarding lives in the setup bridge, before the sidecar contract.
    bridge_start = source.index("def _setup_mode_exit_code")
    bridge_end = source.index("async def _serve")
    bridge = source[bridge_start:bridge_end]
    assert '"--runtime-root"' in bridge and '"--models-dir"' in bridge


def test_t039_t040_three_plans_report_identical_roots(tmp_path):
    runtime = tmp_path / "install" / "runtime"
    models = tmp_path / "install" / "models"
    data = tmp_path / "data"
    project = tmp_path / "install" / "resources"

    common = [
        "--runtime-root", str(runtime),
        "--models-dir", str(models),
        "--data-dir", str(data),
        "--python", sys.executable,
    ]
    # runtime_bootstrap / desktop_check accept --project-root; desktop's setup
    # bridge does not (it always resolves the bundled root), so it is omitted.
    bootstrap_plan = _cli_plan(rb, ["--plan-json", "--project-root", str(project)] + common)
    check_plan = _cli_plan(dc, ["--plan", "--project-root", str(project)] + common)
    desktop_plan = _cli_plan(desktop_cli, ["--plan-json"] + common)

    for plan in (bootstrap_plan, check_plan, desktop_plan):
        assert plan["runtime_root"] == str(runtime), plan["runtime_root"]
        assert plan["models_root"] == str(models), plan["models_root"]
        assert plan["models_root_source"] == "cli", plan["models_root_source"]

    # One plan id / one step list: the wizard and the executor cannot disagree.
    assert check_plan["plan_id"] == bootstrap_plan["plan_id"]
    assert desktop_plan["plan_id"] == bootstrap_plan["plan_id"]
    assert check_plan["steps"] == bootstrap_plan["steps"]
    assert desktop_plan["steps"] == bootstrap_plan["steps"]
    assert [entry["step_id"] for entry in bootstrap_plan["steps"]] == list(rb.ALL_STEPS)


# ------------------------------------- 4. plan writes enum (T-039/T-040) ------
def test_plan_writes_enum_stays_inside_the_shell_contract(tmp_path):
    runtime = tmp_path / "X"
    models = tmp_path / "Y"
    data = tmp_path / "Z"
    plan = rb.build_plan(
        project_root=tmp_path / "project",
        data_directory=data,
        runtime_root=runtime,
        python_exe=Path(sys.executable),
        steps=rb.ALL_STEPS,
        models_dir=models,
    )
    by_id = {entry["step_id"]: entry for entry in plan["steps"]}

    observed = {entry["writes"] for entry in plan["steps"]}
    assert observed == EMITTED_WRITES, observed
    assert observed <= ALLOWED_WRITES, observed
    # "data_directory" is a shell fallback field, not a value the backend emits.
    assert "data_directory" not in observed
    assert plan["data_directory"] == str(data)

    for step_id in rb.RUNTIME_STEPS:
        assert by_id[step_id]["writes"] == "runtime_root", step_id
        assert Path(by_id[step_id]["target"]).is_relative_to(runtime), step_id
    for step_id in rb.MODEL_STEPS:
        assert by_id[step_id]["writes"] == "models_root", step_id
        assert Path(by_id[step_id]["target"]).is_relative_to(models), step_id

    # The shell's volume grouping consumes exactly these tokens; anything new
    # in the backend would silently fall into the "else" branch there.
    main_source = _read(MAIN_TS)
    tokens = set(re.findall(r"writes\s*===\s*'([a-z_]+)'", main_source))
    assert tokens == set(EMITTED_WRITES), tokens
    assert "plan.data_directory" in main_source


# --------------------------- 5. desktop_check 9 items / statuses (T-034/037) --
def _pass_probe(check_id: str):
    def probe(*_args, **_kwargs):
        return dc._item(check_id, "PASS", "t043 synthetic detail")

    return probe


def test_t034_t037_desktop_check_item_contract(monkeypatch, tmp_path):
    assert dc.CHECK_IDS == EXPECTED_CHECK_IDS
    assert len(dc.CHECK_IDS) == 9
    assert dc.STATUSES == EXPECTED_STATUSES
    assert set(dc.LABELS) == set(EXPECTED_CHECK_IDS)
    assert dc.REQUIRED == {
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
    assert dc.INSTALLABLE_CHECK_IDS == EXPECTED_INSTALLABLE

    probes = {
        "python_runtime": "check_python_runtime",
        "ffmpeg": "check_ffmpeg",
        "ffprobe": "check_ffprobe",
        "gpu": "check_gpu",
        "vram": "check_vram",
        "model_asr": "check_model_asr",
        "model_tts": "check_model_tts",
        "ollama": "check_ollama",
        "disk": "check_disk",
    }
    for check_id, name in probes.items():
        monkeypatch.setattr(dc, name, _pass_probe(check_id))

    report = dc.run_checks(tmp_path, tmp_path)
    assert report["schema_version"] == dc.SCHEMA_VERSION
    assert report["ok"] is True
    assert [item["id"] for item in report["items"]] == list(EXPECTED_CHECK_IDS)
    assert len(report["items"]) == 9
    assert {item["status"] for item in report["items"]} <= set(EXPECTED_STATUSES)
    expected_keys = {"id", "label", "status", "required", "installable", "detail", "recovery"}
    for item in report["items"]:
        assert set(item) == expected_keys, item
        assert item["required"] == dc.REQUIRED[item["id"]], item
        assert item["installable"] is (item["id"] in EXPECTED_INSTALLABLE), item
    # ② gating unchanged: only the three installable ids can be fixed by ③.
    assert {item["id"] for item in report["items"] if item["installable"]} == set(EXPECTED_INSTALLABLE)


# --------------------- 6. channels / bridge / STUDYHACK_* names (T-041) ------
def test_t041_channel_list_matches_protocol_preload_and_main():
    protocol = _channel_map(PROTOCOL_TS, "export const DESKTOP_CHANNELS = {")
    preload = _channel_map(PRELOAD_TS, "const DESKTOP_CHANNELS = {")

    assert protocol == EXPECTED_CHANNELS, protocol
    assert preload == EXPECTED_CHANNELS, preload
    assert len(protocol) == 15
    assert all(value.startswith("studyhack:setup:") for value in protocol.values())

    main_source = _read(MAIN_TS)
    preload_source = _read(PRELOAD_TS)
    for key in EXPECTED_CHANNELS:
        assert "DESKTOP_CHANNELS.{0}".format(key) in main_source, key
        assert "DESKTOP_CHANNELS.{0}".format(key) in preload_source, key

    assert "contextBridge.exposeInMainWorld('studyHackDesktop', bridge)" in preload_source
    assert "export interface StudyHackDesktopBridge" in _read(PROTOCOL_TS)


def test_t041_identifier_and_env_baseline_unchanged():
    counts = _count_identifiers(WEB_DIR)
    assert counts == IDENTIFIER_BASELINE, (
        "内部标识漂移（scope: web/ 排除 node_modules/dist/release*/build）：{0} != {1}".format(
            counts, IDENTIFIER_BASELINE
        )
    )

    env_names = _env_names(WEB_DIR)
    assert env_names == set(EXPECTED_ENV_NAMES), (
        "STUDYHACK_* env 名单漂移：多出 {0}，缺少 {1}".format(
            sorted(env_names - set(EXPECTED_ENV_NAMES)),
            sorted(set(EXPECTED_ENV_NAMES) - env_names),
        )
    )

    # The shell resolves the same two names the Python CLIs accept.
    runtime_source = _read(RUNTIME_TS)
    assert "export const RUNTIME_ROOT_ENV = 'STUDYHACK_RUNTIME_ROOT';" in runtime_source
    assert "export const MODELS_DIR_ENV = 'STUDYHACK_MODELS_DIR';" in runtime_source
    assert "'--runtime-root'" in _read(MAIN_TS)
    assert "'--models-dir'" in _read(MAIN_TS)
