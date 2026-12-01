"""T-042 formal acceptance (part 2) -- install-time write paths, no real install.

Card: docs/tasks/T-042-upgrade-uninstall-retention.md, "验收 2" / frozen contracts
4 and 5 (the uninstall half lives in tests/web/verify_t042_uninstall_keep.ps1).

Frozen claims asserted here:

* ``_pip`` argv carries ``--constraint`` (T-044) *and*
  ``--cache-dir <runtime_root>/cache/pip`` (T-042), each exactly once, both
  before the requirement list; nothing is exported as a global ``PIP_CACHE_DIR``;
* venv creation, the JSONL log sink and the model staging paths all live under
  ``runtime_root`` / ``models_root`` -- never under ``resources``;
* a denied write at those three entry points becomes
  ``BootstrapError(code="install_dir_readonly")`` whose message names the
  absolute target and the frozen keyword 安装目录只读 -- for both a real
  ``PermissionError`` (WinError 5) and a pure-text child failure;
* regressions stay green: T-044 constraint, T-039 model root, mirrors / retries
  / timeout.

Nothing here starts pip, a venv, a download or an installer.
"""

from __future__ import annotations

import inspect
import json
import os
import pathlib
import subprocess
import sys
from pathlib import Path

import pytest

import runtime_bootstrap as rb

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVER_DIR = REPO_ROOT / "server"

PACKAGE = "openai-whisper==20231117"


# --------------------------------------------------------------- fixtures ---
class _Recorder:
    """Stand-in for ``rb._run``: records argv/env/timeout, starts no process."""

    def __init__(self, returncodes=(), stderr="", stdout=""):
        self.calls = []
        self._returncodes = list(returncodes)
        self._stderr = stderr
        self._stdout = stdout

    def __call__(self, args, *, timeout=None, env=None, cwd=None):
        argv = [str(part) for part in args]
        self.calls.append(
            {"args": argv, "timeout": timeout, "env": dict(env or {}), "cwd": cwd}
        )
        returncode = self._returncodes.pop(0) if self._returncodes else 0
        return subprocess.CompletedProcess(
            args=argv, returncode=returncode, stdout=self._stdout, stderr=self._stderr
        )


def _bootstrap(tmp_path, *, log_path=None, models_dir=None, retries=2):
    runtime = tmp_path / "install" / "runtime"
    return rb.RuntimeBootstrap(
        Path(sys.executable),
        tmp_path / "data",
        runtime_root=runtime,
        models_dir=models_dir if models_dir is not None else tmp_path / "install" / "models",
        project_root=tmp_path / "install" / "resources" / "app.asar.unpacked",
        emit=lambda event: None,
        run_id="t042-run",
        log_path=log_path or (runtime / "logs" / "bootstrap-t042.jsonl"),
        pip_retries=retries,
        free_bytes_getter=lambda path: 100 * rb.GIB,
    )


def _log_records(log_path: Path):
    if not Path(log_path).is_file():
        return []
    return [
        json.loads(line)
        for line in Path(log_path).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _denied(path, *, winerror=None, text="Access is denied"):
    """A Windows-style access denial, optionally carrying ``winerror == 5``."""
    exc = PermissionError(13, text, str(path))
    if winerror is not None:
        exc.winerror = winerror
    return exc


def _under(path, root) -> bool:
    target, base = Path(path), Path(root)
    return target == base or base in target.parents


# --------------------------------------------------- 1. pip argv + cache ----
def test_pip_argv_carries_constraint_and_scoped_cache_before_packages(tmp_path, monkeypatch):
    bootstrap = _bootstrap(tmp_path)
    recorder = _Recorder()
    monkeypatch.setattr(rb, "_run", recorder)
    python = bootstrap.server_python()

    completed = bootstrap._pip(python, [PACKAGE], "runtime_server")

    assert completed.returncode == 0
    assert len(recorder.calls) == 1
    argv = recorder.calls[0]["args"]

    # frozen shape: one pass, version check disabled, both options once each
    assert argv[:4] == [str(python), "-m", "pip", "install"]
    assert "--disable-pip-version-check" in argv
    assert argv.count("--constraint") == 1
    assert argv.count("--cache-dir") == 1

    constraint_at = argv.index("--constraint")
    cache_at = argv.index("--cache-dir")
    assert argv[constraint_at + 1] == str(rb.runtime_constraints_file())
    assert Path(argv[constraint_at + 1]).name == "runtime_constraints.txt"

    # the cache is the runtime-root scoped directory, absolute, under cache/pip
    cache_value = Path(argv[cache_at + 1])
    assert cache_value.is_absolute()
    expected = (bootstrap.runtime_root / "cache" / "pip").expanduser().absolute()
    assert cache_value == expected
    assert _under(cache_value, bootstrap.runtime_root)
    assert cache_value.parent.name == "cache" and cache_value.name == "pip"
    assert rb.PIP_CACHE_SUBDIR == "cache/pip"
    assert rb.pip_cache_root(bootstrap.runtime_root) == expected

    # both options precede the requirement list (pip parses them as options)
    assert constraint_at < argv.index(PACKAGE)
    assert cache_at < argv.index(PACKAGE)
    # no path outside the install dir is used for pip's own scratch space
    assert "resources" not in str(cache_value).lower()

    # the cache dir really exists afterwards (created before pip starts)
    assert cache_value.is_dir()


def test_no_global_pip_cache_dir_is_exported(tmp_path, monkeypatch):
    monkeypatch.delenv("PIP_CACHE_DIR", raising=False)
    bootstrap = _bootstrap(tmp_path)
    recorder = _Recorder()
    monkeypatch.setattr(rb, "_run", recorder)

    bootstrap._pip(bootstrap.server_python(), [PACKAGE], "runtime_server")

    child_env = recorder.calls[0]["env"]
    assert "PIP_CACHE_DIR" not in child_env, "must stay argv-scoped, never global"
    assert "PIP_CACHE_DIR" not in os.environ
    # the scoped cache is stated once in the audit log, same value as argv
    entries = [
        record["payload"]
        for record in _log_records(bootstrap.log_path)
        if record.get("payload", {}).get("kind") == "pip_command"
    ]
    assert len(entries) == 1
    assert entries[0]["pip_cache"] == str(bootstrap.pip_cache_dir())
    assert entries[0]["command"][entries[0]["command"].index("--cache-dir") + 1] == str(
        bootstrap.pip_cache_dir()
    )
    # source contract: exactly one argv literal and no global export anywhere
    source = (SERVER_DIR / "runtime_bootstrap.py").read_text(encoding="utf-8")
    assert source.count('"pip"') == 1
    assert 'os.environ["PIP_CACHE_DIR"]' not in source
    assert "environ['PIP_CACHE_DIR']" not in source


# ------------------------------------ 2. denied writes -> install_dir_readonly ---
def test_venv_create_denied_permission_error_maps_readonly(tmp_path, monkeypatch):
    """``_run`` raising PermissionError(WinError 5) -> install_dir_readonly."""
    bootstrap = _bootstrap(tmp_path)
    venv_dir = bootstrap._venv_dir("runtime_server")

    def denied_run(args, *, timeout=None, env=None, cwd=None):
        raise _denied(venv_dir, winerror=5)

    monkeypatch.setattr(rb, "_run", denied_run)

    with pytest.raises(rb.BootstrapError) as excinfo:
        bootstrap.create_venv("runtime_server")

    error = excinfo.value
    assert error.code == rb.READONLY_INSTALL_CODE == "install_dir_readonly"
    assert rb.READONLY_INSTALL_KEYWORD in error.message
    assert str(venv_dir.expanduser().absolute()) in error.message
    # Windows denial keeps its cause visible: WinError 5 from the original error
    assert "WinError 5" in error.message
    assert "PermissionError" in error.message
    assert _under(venv_dir, bootstrap.runtime_root)
    # the frozen hint may name resources; the *target* must not be a code-area path
    assert str(bootstrap.project_root) not in error.message
    assert str(error.log_path) == str(bootstrap.log_path)


def test_venv_create_denied_child_text_maps_readonly(tmp_path, monkeypatch):
    """A non-zero venv child whose stderr says "Access is denied" (pure text)."""
    bootstrap = _bootstrap(tmp_path)
    step_id = "runtime_server"
    venv_dir = bootstrap._venv_dir(step_id)
    recorder = _Recorder(returncodes=(1,), stderr="ERROR: Access is denied (WinError 5)")
    monkeypatch.setattr(rb, "_run", recorder)

    with pytest.raises(rb.BootstrapError) as excinfo:
        bootstrap.create_venv(step_id)

    error = excinfo.value
    assert error.code == "install_dir_readonly"
    assert rb.READONLY_INSTALL_KEYWORD in error.message
    assert str(venv_dir.expanduser().absolute()) in error.message
    assert recorder.calls[0]["args"][-1] == str(venv_dir)
    assert len(recorder.calls) == 1, "no retry may mask a denied write"


def test_log_sink_open_denied_maps_readonly(tmp_path, monkeypatch):
    """The JSONL sink lives under runtime\\logs; a denial names that exact file."""
    bootstrap = _bootstrap(tmp_path)
    log_file = Path(bootstrap.log_path).expanduser().absolute()
    assert _under(log_file, bootstrap.runtime_root)
    original_open = pathlib.Path.open

    def guarded_open(self, *args, **kwargs):
        if Path(self) == log_file:
            raise _denied(self, winerror=5, text="拒绝访问。")
        return original_open(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "open", guarded_open)

    with pytest.raises(rb.BootstrapError) as excinfo:
        bootstrap.ensure_runtime_layout()

    error = excinfo.value
    assert error.code == "install_dir_readonly"
    assert rb.READONLY_INSTALL_KEYWORD in error.message
    assert str(log_file) in error.message
    assert str(error.log_path) == str(log_file)
    assert not (bootstrap.project_root / "logs").exists(), "nothing lands in resources/"


def test_logs_dir_mkdir_denied_maps_readonly(tmp_path, monkeypatch):
    """``runtime\\logs`` itself denied (plain PermissionError, no winerror)."""
    bootstrap = _bootstrap(tmp_path)
    logs_dir = bootstrap.runtime_root / "logs"
    original_mkdir = pathlib.Path.mkdir

    def guarded_mkdir(self, *args, **kwargs):
        if Path(self) == logs_dir:
            raise _denied(self, text="Access is denied")
        return original_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "mkdir", guarded_mkdir)

    with pytest.raises(rb.BootstrapError) as excinfo:
        bootstrap.ensure_runtime_layout()

    error = excinfo.value
    assert error.code == "install_dir_readonly"
    assert rb.READONLY_INSTALL_KEYWORD in error.message
    assert str(logs_dir.expanduser().absolute()) in error.message
    assert not (bootstrap.project_root / "logs").exists()


def test_staging_tempfile_denied_names_models_root(tmp_path, monkeypatch):
    """``mkstemp`` for the HF child report is denied -> models staging path."""
    bootstrap = _bootstrap(tmp_path)
    destination = bootstrap.models_root / rb.MODEL_DIR_NAMES[rb.ASR_WORKFLOW_REPOS[0]]
    destination.mkdir(parents=True, exist_ok=True)
    staging = destination.parent / rb.MODEL_STAGING_DIRNAME
    staging.mkdir(parents=True, exist_ok=True)

    def denied_mkstemp(*args, **kwargs):
        assert str(kwargs.get("dir")) == str(staging), "staging must be under models root"
        raise _denied(staging, winerror=5)

    monkeypatch.setattr(rb.tempfile, "mkstemp", denied_mkstemp)

    with pytest.raises(rb.BootstrapError) as excinfo:
        rb._staging_file(staging, suffix=".json")

    error = excinfo.value
    assert error.code == "install_dir_readonly"
    assert rb.READONLY_INSTALL_KEYWORD in error.message
    assert str(staging.expanduser().absolute()) in error.message
    assert _under(staging, bootstrap.models_root)
    assert str(bootstrap.project_root) not in error.message


def test_snapshot_staging_dir_denied_maps_readonly(tmp_path, monkeypatch):
    """The snapshot helper's ``models\\.staging`` create is denied (no child run)."""
    bootstrap = _bootstrap(tmp_path)
    repo = rb.ASR_WORKFLOW_REPOS[0]
    destination = bootstrap.models_root / rb.MODEL_DIR_NAMES[repo]
    staging = destination.parent / rb.MODEL_STAGING_DIRNAME
    original_mkdir = pathlib.Path.mkdir

    def guarded_mkdir(self, *args, **kwargs):
        if Path(self) == staging:
            raise _denied(self, winerror=5, text="拒绝访问。")
        return original_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "mkdir", guarded_mkdir)

    started = []

    def forbidden_popen(*args, **kwargs):
        started.append(args)
        raise AssertionError("no download child may start after a denied staging dir")

    monkeypatch.setattr(rb.subprocess, "Popen", forbidden_popen)

    with pytest.raises(rb.BootstrapError) as excinfo:
        rb.snapshot_via_runtime_python(
            Path(sys.executable), repo, destination, "https://hf-mirror.com"
        )

    error = excinfo.value
    assert error.code == "install_dir_readonly"
    assert rb.READONLY_INSTALL_KEYWORD in error.message
    assert str(staging.expanduser().absolute()) in error.message
    assert not started


# ------------------------------------------- 3. write paths stay in roots ---
def test_write_paths_are_rooted_in_runtime_and_models_only(tmp_path):
    bootstrap = _bootstrap(tmp_path)
    runtime = bootstrap.runtime_root.expanduser().absolute()
    models = bootstrap.models_root.expanduser().absolute()

    layout = bootstrap.write_paths()

    assert layout["runtime_root"] == runtime
    assert layout["logs"] == runtime / "logs"
    assert layout["pip_cache"] == runtime / "cache" / "pip"
    assert layout["models_root"] == models
    assert layout["staging"] == models / rb.MODEL_STAGING_DIRNAME
    for key in ("runtime_root", "logs", "pip_cache"):
        assert _under(layout[key], runtime), key
    for key in ("models_root", "staging"):
        assert _under(layout[key], models), key
    for key, value in layout.items():
        assert "resources" not in str(value).lower(), (key, value)
    # the data directory is a sibling root, never a model/pip location
    assert not _under(layout["data_directory"], models)

    # ensure_runtime_layout proves the log sink and states every real path once
    written = bootstrap.ensure_runtime_layout()
    assert written["logs"] == layout["logs"]
    records = [
        record["payload"]
        for record in _log_records(bootstrap.log_path)
        if record.get("payload", {}).get("kind") == "write_paths"
    ]
    assert len(records) == 1
    assert records[0]["pip_cache"] == str(layout["pip_cache"])
    assert records[0]["staging"] == str(layout["staging"])
    for key in ("runtime_root", "logs", "pip_cache", "models_root", "staging", "data_directory"):
        assert "resources" not in records[0][key].lower(), key
    # and no log line ever mentions a resources/ write target
    for record in _log_records(bootstrap.log_path):
        assert "resources" not in json.dumps(record, ensure_ascii=False).lower()


def test_model_targets_and_staging_stay_under_models_root(tmp_path):
    bootstrap = _bootstrap(tmp_path)
    models = bootstrap.models_root.expanduser().absolute()

    for step_id in rb.MODEL_STEPS:
        target = rb._step_target(
            step_id, bootstrap.runtime_root, bootstrap.data_directory, bootstrap.models_root
        )
        assert _under(target, models), step_id
        assert "resources" not in str(target).lower(), step_id
    assert _under(models / rb.MODEL_STAGING_DIRNAME, models)
    assert not _under(models, bootstrap.project_root)


# ------------------------------------------------------- 4. regressions -----
def test_t044_constraint_and_pip_baseline_unchanged(tmp_path, monkeypatch):
    assert rb.PYPI_INDEX_URL == "https://pypi.tuna.tsinghua.edu.cn/simple"
    assert rb.PYPI_FALLBACK_INDEXES == (
        "https://mirrors.aliyun.com/pypi/simple/",
        "https://pypi.org/simple/",
    )
    signature = inspect.signature(rb.RuntimeBootstrap.__init__)
    assert signature.parameters["pip_retries"].default == 2

    bootstrap = _bootstrap(tmp_path)
    recorder = _Recorder()
    monkeypatch.setattr(rb, "_run", recorder)

    bootstrap._pip(bootstrap.server_python(), [PACKAGE], "runtime_server")
    call = recorder.calls[0]
    argv = call["args"]
    # T-044: constraint first, still an option before the packages
    assert argv.index("--constraint") < argv.index("--cache-dir") < argv.index(PACKAGE)
    assert call["timeout"] == 7200
    assert call["env"]["PIP_CONSTRAINT"] == str(rb.runtime_constraints_file())
    for mirror in rb.PYPI_FALLBACK_INDEXES:
        assert mirror in argv

    # retries: 3 attempts, every pass still constrained + cached
    attempts = []

    def failing(python, args, step_id, extra_constraint=None):
        attempts.append(step_id)
        return subprocess.CompletedProcess(args, 1, "", "simulated failure")

    bootstrap._pip = failing
    with pytest.raises(rb.BootstrapError) as excinfo:
        bootstrap._install_packages(
            "runtime_server",
            bootstrap.server_python(),
            [PACKAGE],
            bootstrap.tracker,
            0.1,
            0.9,
        )
    assert excinfo.value.code == "pip_install_failed"
    assert len(attempts) == bootstrap.pip_retries + 1 == 3

    # the installed pass keeps --prefer-binary and the primary mirror
    recorder2 = _Recorder()
    bootstrap2 = _bootstrap(tmp_path)
    monkeypatch.setattr(rb, "_run", recorder2)
    installed = bootstrap2._install_packages(
        "runtime_server",
        bootstrap2.server_python(),
        [PACKAGE],
        bootstrap2.tracker,
        0.1,
        0.9,
    )
    assert installed is None  # success path returns nothing, pip_ok is logged
    ok_lines = [
        record["payload"]
        for record in _log_records(bootstrap2.log_path)
        if record.get("payload", {}).get("kind") == "pip_ok"
    ]
    assert len(ok_lines) == 1
    argv2 = recorder2.calls[0]["args"]
    assert "--prefer-binary" in argv2
    assert argv2[argv2.index("--index-url") + 1] == rb.PYPI_INDEX_URL
    assert "--no-build-isolation" not in argv2
    # both frozen options survive the success path too
    assert argv2.count("--constraint") == 1 and argv2.count("--cache-dir") == 1


def test_t039_models_root_still_cli_or_data_dir(tmp_path):
    data, models = tmp_path / "Z", tmp_path / "Y"

    assert rb.model_root(data, models) == models.expanduser().absolute()
    assert rb.model_root(data, None) == (data / "models").expanduser().absolute()

    plan = rb.build_plan(
        project_root=tmp_path / "project",
        data_directory=data,
        runtime_root=tmp_path / "X",
        python_exe=Path(sys.executable),
        steps=("model_asr",),
        models_dir=models,
    )
    assert plan["models_root"] == str(models)
    assert plan["models_root_source"] == "cli"
    assert plan["steps"][0]["writes"] == "models_root"
    # T-042 adds the scoped pip cache to the same plan surface
    assert plan.get("pip_cache") == str(rb.pip_cache_root(tmp_path / "X"))
    assert _under(Path(plan["pip_cache"]), tmp_path / "X")


def test_torch_constraint_fallback_stays_under_runtime_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(rb, "TORCH_CONSTRAINTS_PATH", tmp_path / "missing" / "torch.txt")
    cache = tmp_path / "install" / "runtime" / "cache"

    path = rb.torch_constraints_file(cache)

    assert _under(path, cache)
    assert path.is_file()
    assert path.read_text(encoding="utf-8") == rb.TORCH_CONSTRAINTS_FALLBACK
    assert "resources" not in str(path).lower()
