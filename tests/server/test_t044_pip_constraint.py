"""T-044 pip build determinism verification -- fake executor, no network/venv.

The card freezes six contracts (docs/tasks/T-044-pip-build-determinism.md):

1. every pip pass runs as
   ``python -m pip install --disable-pip-version-check --constraint
   <server>/runtime_constraints.txt <args>`` with ``--constraint`` *before* the
   package names, and the fallback mirrors stay in place;
2. ``server/runtime_constraints.txt`` is exactly ``setuptools<81\\n`` (14 bytes);
3. a missing constraint file aborts with ``runtime_constraint_missing`` and the
   absolute path -- never an unconstrained fallback install;
4. ``_tail`` keeps head *and* tail, so pip's package name (top of the log) and
   the error type (bottom) both survive, within a 4000-char budget -- including
   the final ``BootstrapError.message`` after the retries are exhausted;
5. mirror URL, retry count (3 attempts), timeout (7200 s) and ``--prefer-binary``
   are byte-identical to the pre-T-044 baseline;
6. the setup wizard says "该步骤需要修复安装环境/安装包后才能继续" and no longer
   promises an unconditional "中途失败可重试".

Nothing here installs anything: ``rb._run`` (the single subprocess primitive) is
replaced with a recorder, so the real argv/env/timeout are asserted without
starting pip, a venv or a download.
"""

from __future__ import annotations

import inspect
import json
import subprocess
import sys
from pathlib import Path

import pytest

import runtime_bootstrap as rb

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVER_DIR = REPO_ROOT / "server"
CONSTRAINT_PATH = SERVER_DIR / "runtime_constraints.txt"
SETUP_HTML = REPO_ROOT / "web" / "desktop" / "setup" / "index.html"

PACKAGE = "openai-whisper==20231117"


class _Recorder:
    """Stand-in for ``rb._run``: records argv/env/timeout, starts no process."""

    def __init__(self, returncodes=(), stderr=""):
        self.calls = []
        self._returncodes = list(returncodes)
        self._stderr = stderr

    def __call__(self, args, *, timeout=None, env=None, cwd=None):
        argv = [str(part) for part in args]
        self.calls.append(
            {"args": argv, "timeout": timeout, "env": dict(env or {}), "cwd": cwd}
        )
        returncode = self._returncodes.pop(0) if self._returncodes else 0
        return subprocess.CompletedProcess(
            args=argv, returncode=returncode, stdout="", stderr=self._stderr
        )


def _bootstrap(tmp_path, retries=2):
    return rb.RuntimeBootstrap(
        Path(sys.executable),
        tmp_path / "data",
        runtime_root=tmp_path / "runtime",
        project_root=tmp_path / "project",
        emit=lambda event: None,
        run_id="t044-run",
        log_path=tmp_path / "trace.jsonl",
        pip_retries=retries,
        free_bytes_getter=lambda path: 100 * rb.GIB,
    )


def _log_records(tmp_path):
    log = tmp_path / "trace.jsonl"
    if not log.is_file():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


def _long_pip_stderr():
    """>10k pip log with the failing package/error buried around char ~5000.

    pip names the requirement near the top ("Collecting ...") and the failure
    at the bottom, so a long resolution log pushes both out of a 400-char tail.
    The filler has no whitespace runs, so whitespace collapsing cannot shrink
    the text below the budget.
    """
    core = (
        "Collecting {pkg} | Preparing metadata (setup.py) | "
        "ModuleNotFoundError: No module named 'pkg_resources'"
    ).format(pkg=PACKAGE)
    text = ("x" * 5100) + " " + core + " " + ("z" * 5100)
    assert len(text) > 10000, "fixture must be larger than the 4000-char budget"
    assert text.index("Collecting ") > 4000  # outside head and (old) tail
    return text


# -- 1. argv: --constraint before the packages, version check disabled -------
def test_pip_command_injects_constraint_before_packages(tmp_path, monkeypatch):
    bootstrap = _bootstrap(tmp_path)
    recorder = _Recorder()
    monkeypatch.setattr(rb, "_run", recorder)
    python = tmp_path / "runtime" / "tts" / "Scripts" / "python.exe"

    completed = bootstrap._pip(python, [PACKAGE], "runtime_tts")

    assert completed.returncode == 0
    assert len(recorder.calls) == 1
    argv = recorder.calls[0]["args"]

    assert argv[:4] == [str(python), "-m", "pip", "install"]
    assert "--disable-pip-version-check" in argv
    assert argv.count("--constraint") == 1

    constraint_at = argv.index("--constraint")
    constraint_value = Path(argv[constraint_at + 1])
    assert constraint_value.is_absolute()
    assert constraint_value.resolve() == CONSTRAINT_PATH.resolve()
    assert constraint_value.name == "runtime_constraints.txt"

    # frozen order: --constraint is an option *before* the requirement list
    assert constraint_at < argv.index(PACKAGE)
    assert argv[-1] == PACKAGE

    # the PEP 517 build subprocess inherits the very same file
    assert recorder.calls[0]["env"]["PIP_CONSTRAINT"] == str(CONSTRAINT_PATH)

    # mirror fallbacks must still be appended by _pip (baseline unchanged)
    assert "--extra-index-url" in argv
    for mirror in rb.PYPI_FALLBACK_INDEXES:
        assert mirror in argv


def test_pip_command_is_the_only_pip_entry_point():
    source = (SERVER_DIR / "runtime_bootstrap.py").read_text(encoding="utf-8")
    # one argv literal, so no second call site can install without the constraint
    assert source.count('"pip"') == 1


def test_pip_command_logs_the_constraint(tmp_path, monkeypatch):
    bootstrap = _bootstrap(tmp_path)
    monkeypatch.setattr(rb, "_run", _Recorder())
    bootstrap._pip(tmp_path / "python.exe", [PACKAGE], "runtime_tts")

    entries = [
        record["payload"]
        for record in _log_records(tmp_path)
        if record.get("event") == "log" and record["payload"].get("kind") == "pip_command"
    ]
    assert len(entries) == 1
    assert "--constraint" in entries[0]["command"]
    assert entries[0]["pip_constraint"] == str(CONSTRAINT_PATH)


# -- 2. the constraint file itself ------------------------------------------
def test_constraint_file_is_exactly_setuptools_below_81():
    data = CONSTRAINT_PATH.read_bytes()
    assert data == b"setuptools<81\n"
    assert len(data) == 14
    assert not data.startswith(b"\xef\xbb\xbf"), "must be BOM-free UTF-8"
    assert b"\r" not in data, "must use LF, not CRLF"
    assert data.decode("utf-8").splitlines() == ["setuptools<81"], "one line, no comments"
    # single source of truth resolved from __file__, not from cwd
    assert rb.RUNTIME_CONSTRAINTS_PATH == CONSTRAINT_PATH
    assert rb.runtime_constraint_args() == ["--constraint", str(CONSTRAINT_PATH)]


# -- 3. missing constraint is a hard error, never an unconstrained install ---
def test_missing_constraint_aborts_without_fallback(tmp_path, monkeypatch):
    missing = tmp_path / "trimmed" / "runtime_constraints.txt"
    monkeypatch.setattr(rb, "RUNTIME_CONSTRAINTS_PATH", missing)
    bootstrap = _bootstrap(tmp_path)

    def forbidden(*args, **kwargs):
        raise AssertionError("pip must not run when the constraint file is missing")

    monkeypatch.setattr(rb, "_run", forbidden)

    with pytest.raises(rb.BootstrapError) as excinfo:
        bootstrap._pip(missing.parent / "python.exe", [PACKAGE], "runtime_tts")

    error = excinfo.value
    assert error.code == "runtime_constraint_missing"
    assert missing.is_absolute()
    assert str(missing) in error.message
    assert error.message.strip()
    assert error.log_path is None

    # the resolver itself refuses, so no caller can silently skip the pin
    with pytest.raises(rb.BootstrapError) as resolver:
        rb.runtime_constraints_file()
    assert resolver.value.code == "runtime_constraint_missing"
    assert str(missing) in resolver.value.message


# -- 4. _tail keeps package name + error type -------------------------------
def test_tail_keeps_package_and_error_type_within_budget():
    stderr = _long_pip_stderr()

    excerpt = rb._tail(stderr)

    assert len(excerpt) <= rb.TAIL_MAX_CHARS == 4000
    assert PACKAGE in excerpt
    assert "Preparing metadata" in excerpt
    assert "No module named" in excerpt
    # both ends survive: the old 400-char tail kept neither
    assert excerpt.startswith("x")
    assert excerpt.endswith("z")
    assert len(excerpt) < len(stderr)


def test_failed_retries_tail_and_error_message_keep_the_diagnostics(tmp_path, monkeypatch):
    bootstrap = _bootstrap(tmp_path, retries=2)
    stderr = _long_pip_stderr()
    recorder = _Recorder(returncodes=(1, 1, 1), stderr=stderr)
    monkeypatch.setattr(rb, "_run", recorder)

    python = tmp_path / "runtime" / "tts" / "Scripts" / "python.exe"
    with pytest.raises(rb.BootstrapError) as excinfo:
        bootstrap._install_packages(
            "runtime_tts", python, [PACKAGE], bootstrap.tracker, 0.0, 1.0
        )

    error = excinfo.value
    assert error.code == "pip_install_failed"
    assert PACKAGE in error.message
    assert "Preparing metadata" in error.message
    assert "No module named" in error.message
    assert len(error.message) <= rb.TAIL_MAX_CHARS + 200  # prefix + excerpt only

    # baseline retries: pip_retries=2 -> 3 attempts, every pass constrained
    assert len(recorder.calls) == 3
    for call in recorder.calls:
        argv = call["args"]
        assert call["timeout"] == 7200
        assert "--disable-pip-version-check" in argv
        assert argv.index("--constraint") < argv.index(PACKAGE)

    failed = [
        record["payload"]
        for record in _log_records(tmp_path)
        if record.get("event") == "log" and record["payload"].get("kind") == "pip_failed"
    ]
    assert len(failed) == 3
    for entry in failed:
        assert PACKAGE in entry["tail"]
        assert "Preparing metadata" in entry["tail"]
        assert len(entry["tail"]) <= rb.TAIL_MAX_CHARS
        assert entry["returncode"] == 1


# -- 5. mirrors / retries / timeout / --prefer-binary untouched -------------
def test_pip_baseline_mirrors_retries_timeout_and_prefer_binary(tmp_path, monkeypatch):
    # mirrors (also inputs of requirements_fingerprint -- must not drift)
    assert rb.PYPI_INDEX_URL == "https://pypi.tuna.tsinghua.edu.cn/simple"
    assert rb.PYPI_FALLBACK_INDEXES == (
        "https://mirrors.aliyun.com/pypi/simple/",
        "https://pypi.org/simple/",
    )

    # retries: default pip_retries=2 -> 3 attempts
    signature = inspect.signature(rb.RuntimeBootstrap.__init__)
    assert signature.parameters["pip_retries"].default == 2
    assert signature.parameters["pip_retries"].default + 1 == 3

    bootstrap = _bootstrap(tmp_path)
    recorder = _Recorder()
    monkeypatch.setattr(rb, "_run", recorder)
    python = tmp_path / "runtime" / "server" / "Scripts" / "python.exe"

    # timeout lives on the single pip execution in _pip
    bootstrap._pip(python, [PACKAGE], "runtime_server")
    assert recorder.calls[0]["timeout"] == 7200

    # every package pass still asks for wheels first and keeps the mirror
    bootstrap._install_packages(
        "runtime_server", python, [PACKAGE], bootstrap.tracker, 0.0, 1.0
    )
    argv = recorder.calls[-1]["args"]
    assert "--prefer-binary" in argv
    assert argv[argv.index("--index-url") + 1] == rb.PYPI_INDEX_URL
    assert argv.index("--constraint") < argv.index(PACKAGE)
    # no escape hatch that would defeat the isolated-build fix
    assert "--no-build-isolation" not in argv


# -- 6. setup wizard copy --------------------------------------------------
def test_setup_copy_requires_fixing_environment_or_package():
    html = SETUP_HTML.read_text(encoding="utf-8")

    assert "该步骤需要修复安装环境/安装包后才能继续" in html
    # the retry area (③) says so as well, not just the lede
    assert html.count("需要修复安装环境") >= 2
    # the unconditional "just retry" promise is gone
    assert "中途失败" not in html
    assert "中途失败可重试" not in html
    assert "可重试" not in html
    # the manual retry button stays (usable *after* a fix)
    assert "重试安装" in html
    assert "install-error-recovery" in html
