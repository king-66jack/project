"""T-036 verification: installed-runtime resolution, model-root authority and
preflight hard-fail.  No model is loaded and no real venv is modified.
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

from runner import JobStore, Runner, RunnerSettings, Status
from runner.context import (
    MODELS_DIR_ENV,
    MODEL_SUBDIRS,
    RUNTIME_ROOT_ENV,
    default_runtime_root,
    dev_venv_python,
    resolve_venv_python,
    runtime_venv_python,
)
from runner.runner import ENVIRONMENT_ERROR_CODE, ENVIRONMENT_ERROR_HINT
from runner_helpers import SyntheticProcess

REPO_ROOT = Path(__file__).resolve().parents[2]
ASR_VENV_PYTHON = REPO_ROOT / "server" / "asr" / ".venv" / "Scripts" / "python.exe"


def _fake_venv(root: Path, name: str) -> Path:
    """Create an empty ``<root>/<name>/Scripts/python.exe`` marker file."""
    exe = root / name / "Scripts" / "python.exe"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(b"")
    return exe


def _minimal_repo(root: Path) -> None:
    """A repo root with no dev venvs and a valid pipeline config (preflight isolate)."""
    (root / "pipeline").mkdir(parents=True, exist_ok=True)
    (root / "pipeline" / "config.yaml").write_text("{}\n", encoding="utf-8")


def _probe(code: str, *, models_dir=None, extra_env=None) -> str:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"  # never write bytecode into source dirs
    # Tests run under the ASR venv; the subprocess reuses that interpreter.
    env["PYTHONPATH"] = os.pathsep.join(
        [str(REPO_ROOT / "pipeline" / "asr"), str(REPO_ROOT)]
    )
    env.pop(RUNTIME_ROOT_ENV, None)
    if models_dir is None:
        env.pop(MODELS_DIR_ENV, None)
    else:
        env[MODELS_DIR_ENV] = str(models_dir)
    if extra_env:
        env.update(extra_env)
    result = subprocess.run(
        [str(sys.executable), "-c", code],
        cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


_INFERENCE_PROBE = (
    "import inference;"
    "print(inference.MODELS_DIR);"
    "print(inference.ASR_MODEL_DIR);"
    "print(inference.ALIGNER_MODEL_DIR)"
)
_SUBTITLE_PROBE = r"""
import sys, types, importlib.util
cv = types.ModuleType('cosyvoice'); cli = types.ModuleType('cosyvoice.cli')
cc = types.ModuleType('cosyvoice.cli.cosyvoice'); cc.AutoModel = object
cv.cli = cli; cli.cosyvoice = cc
sys.modules.update({'cosyvoice': cv, 'cosyvoice.cli': cli, 'cosyvoice.cli.cosyvoice': cc})
spec = importlib.util.spec_from_file_location('t036_probe', 'pipeline/subtitle_to_audio.py')
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
print(m.MODELS_DIR)
"""


class _RecordingProcess(SyntheticProcess):
    """SyntheticProcess that captures the env_extra handed to every child."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.envs = []

    def run(self, argv, cwd, stdout_path, stderr_path, timeout=None, env_extra=None):
        self.envs.append(dict(env_extra or {}))
        return super().run(
            argv, cwd, stdout_path, stderr_path, timeout=timeout, env_extra=env_extra
        )


# ---------------------------------------------------------------- 解析顺序 ---

def test_runtime_hit_wins_over_dev(tmp_path, monkeypatch):
    runtime = tmp_path / "runtime"
    asr_py = _fake_venv(runtime, "asr")
    tts_py = _fake_venv(runtime, "tts")
    monkeypatch.setenv(RUNTIME_ROOT_ENV, str(runtime))

    settings = RunnerSettings.default(REPO_ROOT, runtime_root=runtime)
    assert settings.asr_python == asr_py and settings.asr_source == "runtime"
    assert settings.tts_python == tts_py and settings.tts_source == "runtime"
    assert settings.media_python == asr_py and settings.media_source == "runtime"
    # Exact path equality: never a builtin/system python nor runtime\server.
    assert resolve_venv_python(REPO_ROOT, "asr", runtime) == (asr_py, "runtime")
    assert settings.asr_python != Path(sys.executable)


def test_dev_fallback_when_runtime_missing(tmp_path, monkeypatch):
    monkeypatch.setenv(RUNTIME_ROOT_ENV, str(tmp_path / "missing-runtime"))
    settings = RunnerSettings.default(REPO_ROOT, runtime_root=tmp_path / "missing-runtime")
    assert settings.asr_python == dev_venv_python(REPO_ROOT, "asr")
    assert settings.tts_python == dev_venv_python(REPO_ROOT, "tts")
    assert settings.asr_source == settings.tts_source == "dev"
    assert settings.asr_python.is_file() and settings.tts_python.is_file()


def test_both_missing_preflight_names_two_candidates(tmp_path, monkeypatch):
    repo = tmp_path / "bare-repo"
    _minimal_repo(repo)
    runtime = tmp_path / "empty-runtime"
    settings = RunnerSettings.default(repo, runtime_root=runtime)
    assert settings.asr_source == settings.tts_source == "missing"
    # Missing resolution returns the installed-layout target (no system python).
    assert resolve_venv_python(repo, "asr", runtime) == (
        runtime_venv_python(runtime, "asr"), "missing"
    )
    runner = Runner(store=JobStore(settings.jobs_root), settings=settings, plans=())
    problems = runner.preflight()
    assert problems
    joined = "；".join(problems)
    assert ENVIRONMENT_ERROR_HINT in joined
    assert str(runtime_venv_python(runtime, "asr")) in joined
    assert str(dev_venv_python(repo, "asr")) in joined
    assert str(runtime_venv_python(runtime, "tts")) in joined
    assert str(dev_venv_python(repo, "tts")) in joined
    assert str(Path(sys.executable)) not in joined


def test_appdata_derivation_matches_bootstrap(tmp_path, monkeypatch):
    monkeypatch.delenv(RUNTIME_ROOT_ENV, raising=False)
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    assert default_runtime_root() == Path(tmp_path) / "appdata" / "studyHack" / "runtime"
    import runtime_bootstrap

    assert default_runtime_root() == runtime_bootstrap.default_runtime_root()


# ---------------------------------------------------------------- 模型目录 ---

def test_models_dir_env_is_authoritative_in_both_modules(tmp_path):
    models = tmp_path / "custom models"
    inference_lines = _probe(_INFERENCE_PROBE, models_dir=models).splitlines()
    assert inference_lines[0] == str(models)
    assert inference_lines[1] == str(models / "Qwen3-ASR-1.7B-hf")
    assert inference_lines[2] == str(models / "Qwen3-ForcedAligner-0.6B-hf")
    assert _probe(_SUBTITLE_PROBE, models_dir=models) == str(models)


def test_models_dir_unset_falls_back_to_repo_models():
    inference_lines = _probe(_INFERENCE_PROBE).splitlines()
    assert inference_lines[0] == str(REPO_ROOT / "models")
    assert _probe(_SUBTITLE_PROBE) == str(REPO_ROOT / "models")


def test_models_dir_missing_is_not_second_guessed_and_preflight_reports(tmp_path):
    missing = tmp_path / "absent-models"
    settings = RunnerSettings.default(REPO_ROOT, models_dir=missing)
    assert settings.models_dir_source == "env"
    assert settings.effective_models_dir() == missing
    assert settings.effective_models_dir() != REPO_ROOT / "models"
    runner = Runner(store=JobStore(settings.jobs_root), settings=settings, plans=())
    problems = "；".join(runner.preflight())
    assert str(missing) in problems
    assert "缺少" in problems
    assert ENVIRONMENT_ERROR_HINT in problems


def test_dual_dirs_log_override_and_deps_read_env(tmp_path, monkeypatch, caplog):
    import sys
    import types

    # The ASR venv has no fastapi; deps.py only needs ApiError from api.errors.
    errors_stub = types.ModuleType("api.errors")
    errors_stub.ApiError = type("ApiError", (Exception,), {})
    monkeypatch.setitem(sys.modules, "api.errors", errors_stub)
    from api.deps import runner_settings

    models = tmp_path / "configured-models"
    monkeypatch.setenv(MODELS_DIR_ENV, str(models))
    from api.deps import runner_settings

    settings = runner_settings(REPO_ROOT)
    assert settings.models_dir == models and settings.models_dir_source == "env"
    runner = Runner(store=JobStore(settings.jobs_root), settings=settings, plans=())
    with caplog.at_level(logging.INFO, logger="studyhack.runner"):
        runner.preflight()
    assert "覆盖" in caplog.text


# ---------------------------------------------------------- 启动前硬失败 ---

def test_preflight_failure_fails_job_without_popen_then_retry(tmp_path, wait_until):
    runtime = tmp_path / "empty-runtime"  # no interpreters; dev venvs still win
    models = tmp_path / "models"
    models.mkdir()
    settings = RunnerSettings.default(REPO_ROOT, runtime_root=runtime, models_dir=models)
    settings.jobs_root = tmp_path / "jobs"
    store = JobStore(settings.jobs_root)
    managers = []

    def factory(cancel_flag):
        manager = _RecordingProcess(store, settings, {}, [], [])
        manager.cancel_flag = cancel_flag
        managers.append(manager)
        return manager

    runner = Runner(
        store=store, settings=settings, process_factory=factory, reconcile_on_start=False
    )
    paths = store.paths("t036-job").ensure()
    (paths.input / "source.mp4").write_bytes(b"synthetic mp4\n")
    store.create("t036-job", voice_id="voice_odette")
    runner.start()
    try:
        runner.submit("t036-job")
        wait_until(lambda: store.load("t036-job").status == Status.FAILED.value)
        state = store.load("t036-job")
        assert state.error["code"] == ENVIRONMENT_ERROR_CODE
        assert ENVIRONMENT_ERROR_HINT in state.error["message"]
        assert managers == []  # zero Popen
        events = store.events("t036-job")
        assert any(
            event["payload"]["status"] == "failed"
            and event["payload"]["error"]
            and event["payload"]["error"]["code"] == ENVIRONMENT_ERROR_CODE
            for event in events
        )
        assert not any(e["payload"]["status"] == "running" for e in events)
        assert all(float(e["payload"]["percent"]) == 0.0 for e in events)

        for _key, subdir in MODEL_SUBDIRS:
            (models / subdir).mkdir(parents=True, exist_ok=True)
        runner.retry("t036-job")
        wait_until(lambda: store.load("t036-job").status == Status.SUCCEEDED.value)
        assert managers and managers[0].envs
        assert all(
            env.get(MODELS_DIR_ENV) == str(models) for env in managers[0].envs
        )
    finally:
        runner.stop()


# ------------------------------------------------------------ dev 等价 ---

def test_dev_default_matches_legacy_behavior(monkeypatch, tmp_path):
    monkeypatch.delenv(RUNTIME_ROOT_ENV, raising=False)
    monkeypatch.delenv(MODELS_DIR_ENV, raising=False)
    monkeypatch.setenv("APPDATA", str(tmp_path / "empty-appdata"))
    settings = RunnerSettings.default(REPO_ROOT)
    assert settings.asr_python == dev_venv_python(REPO_ROOT, "asr")
    assert settings.tts_python == dev_venv_python(REPO_ROOT, "tts")
    assert settings.media_python == settings.asr_python
    assert settings.interpreter_sources() == {
        "asr": "dev", "tts": "dev", "media": "dev"
    }
    assert settings.models_dir == REPO_ROOT / "models"
    assert settings.models_dir_source == "dev"
    assert settings.effective_models_dir() == REPO_ROOT / "models"
    runner = Runner(store=JobStore(settings.jobs_root), settings=settings, plans=())
    assert runner.stage_env() == {MODELS_DIR_ENV: str(REPO_ROOT / "models")}
    assert runner.preflight() == []
