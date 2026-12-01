"""T-039 formal acceptance -- install layout: ``--models-dir`` is the only model root.

Read-only plan + a fully monkeypatched install run: no network, no venv, no model
download and no real installer.  The card (docs/tasks/T-039-install-layout-runtime-models.md
"验收 1") freezes four points, mapped to the tests below:

* explicit ``--runtime-root X --models-dir Y --data-dir Z`` -> ``runtime_root==X``,
  ``models_root==Y``, model steps ``writes=="models_root"``; the default voice keeps
  writing into the data directory (``Z/voices``, never ``Y``);
* ``--data-dir Z`` alone -> ``models_root == Z/models`` (exact, no second guess);
* ``--install`` writes each model to ``Y/<repo-name>``; ``X`` only receives
  venv/logs, ``Z`` only voices/jobs -- no model payload outside ``Y``;
* ``server_python()``, pip argv, retry count and the T-044 constraint path are
  untouched by the new root.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

import runtime_bootstrap as rb


def _plan(tmp_path, steps=("model_asr",), **kwargs):
    return rb.build_plan(
        project_root=tmp_path / "project",
        data_directory=tmp_path / "data",
        runtime_root=tmp_path / "runtime",
        python_exe=Path(sys.executable),
        steps=steps,
        **kwargs,
    )


def _under(path, root):
    """True when ``path`` is ``root`` or sits below it (no string prefix tricks)."""
    target, base = Path(path), Path(root)
    return target == base or base in target.parents


def _cli(args, capsys) -> dict:
    code = rb.main([str(part) for part in args])
    captured = capsys.readouterr()
    assert code == 0, captured.err
    return json.loads(captured.out.strip().splitlines()[-1])


def _voice_project(tmp_path) -> Path:
    """A project root carrying the bundled default voice prompt files."""
    source = tmp_path / "project" / "server" / "tts" / rb.VOICE_ID
    source.mkdir(parents=True, exist_ok=True)
    (source / "prompt.wav").write_bytes(b"\0" * rb.VOICE_PROMPT_MIN_BYTES)
    (source / "prompt.lab").write_bytes(b"hello default voice\n")
    return tmp_path / "project"


# ------------------------------------------------------------- plan (CLI) ---

def test_explicit_models_dir_is_authoritative_in_plan(tmp_path):
    models = tmp_path / "models-root"
    plan = _plan(tmp_path, models_dir=models)

    assert plan.get("models_root") == str(models)
    assert plan.get("models_root_source") == "cli"
    entry = plan["steps"][0]
    assert entry["writes"] == "models_root"
    assert entry["target"] == str(models / rb.MODEL_DIR_NAMES[rb.workflow_repos("model_asr")[0]])
    assert _under(entry["target"], models)


def test_cli_plan_json_keeps_three_roots_separate(tmp_path, capsys):
    """`--plan-json --runtime-root X --models-dir Y --data-dir Z` (card 验收 1-1)."""
    runtime, models, data = tmp_path / "X", tmp_path / "Y", tmp_path / "Z"
    plan = _cli(
        [
            "--plan-json",
            "--runtime-root", runtime,
            "--models-dir", models,
            "--data-dir", data,
            "--project-root", tmp_path / "project",
            "--python", sys.executable,
        ],
        capsys,
    )

    assert plan["runtime_root"] == str(runtime)
    assert plan["models_root"] == str(models)
    assert plan["data_directory"] == str(data)
    assert plan["models_root_source"] == "cli"

    by_id = {entry["step_id"]: entry for entry in plan["steps"]}
    for step_id in rb.MODEL_STEPS:
        assert by_id[step_id]["writes"] == "models_root", step_id
        assert _under(by_id[step_id]["target"], models), step_id
        assert not _under(by_id[step_id]["target"], data), step_id
    for step_id in rb.RUNTIME_STEPS:
        assert by_id[step_id]["writes"] == "runtime_root", step_id
        assert _under(by_id[step_id]["target"], runtime), step_id

    # The default voice is not a plan step (it is written by ensure_voice_prompt
    # as part of model_tts); its data-directory classification is asserted by
    # the install-side test below, and no plan step may claim a data/voice path
    # under the model root.
    assert "default_voice" not in plan["steps"]
    assert not any(_under(entry["target"], data) for entry in plan["steps"])


def test_models_root_defaults_to_data_dir_when_not_given(tmp_path, capsys):
    """Only `--data-dir Z` (card 验收 1-2): exact ``Z/models``, no second guess."""
    data = tmp_path / "Z"
    plan = _cli(
        [
            "--plan-json",
            "--data-dir", data,
            "--project-root", tmp_path / "project",
            "--python", sys.executable,
        ],
        capsys,
    )

    assert plan["models_root"] == str(data / "models")
    assert Path(plan["models_root"]) == data / "models"
    assert plan["models_root_source"] == "data_dir"
    by_id = {entry["step_id"]: entry for entry in plan["steps"]}
    for step_id in rb.MODEL_STEPS:
        assert by_id[step_id]["writes"] == "models_root", step_id
        assert _under(by_id[step_id]["target"], data / "models"), step_id


def test_default_voice_target_stays_in_data_directory(tmp_path):
    """`default_voice` destination is ``Z/voices`` even with a separate model root."""
    data, models = tmp_path / "Z", tmp_path / "Y"
    project = _voice_project(tmp_path)

    result = rb.ensure_voice_prompt(project, data)

    assert Path(result["destination"]) == data / "voices" / rb.VOICE_ID
    assert (data / "voices" / rb.VOICE_ID / "prompt.wav").is_file()
    assert (data / "voices" / rb.VOICE_ID / "prompt.lab").is_file()
    assert not (models / "voices").exists()


# ------------------------------------------------------- install (fake I/O) ---

class _FakeDownloader:
    """Stand-in for ``ModelDownloader``: records the real target root only."""

    def __init__(self, bootstrap):
        self.bootstrap = bootstrap
        self.targets = []

    def download(self, step_id, tracker, allow_patterns=None):
        for repo_id in rb.workflow_repos(step_id):
            destination = self.bootstrap.models_root / rb.MODEL_DIR_NAMES[repo_id]
            destination.mkdir(parents=True, exist_ok=True)
            (destination / "manifest.json").write_text("{}\n", encoding="utf-8")
            self.targets.append((repo_id, destination))
        return {"step_id": step_id, "status": "downloaded", "repos": [r for r, _ in self.targets]}


def test_install_writes_models_under_models_dir_only(tmp_path, monkeypatch):
    """`--install` model targets (card 验收 1-3): models in ``Y``, nowhere else."""
    runtime, models, data = tmp_path / "X", tmp_path / "Y", tmp_path / "Z"
    project = _voice_project(tmp_path)
    bootstrap = rb.RuntimeBootstrap(
        Path(sys.executable),
        data,
        runtime_root=runtime,
        models_dir=models,
        project_root=project,
        emit=lambda event: None,
        run_id="t039-run",
        # Mirrors the real layout: the bootstrap log lives under runtime\logs.
        log_path=runtime / "logs" / "bootstrap.jsonl",
        pip_retries=2,
        free_bytes_getter=lambda path: 100 * rb.GIB,
    )
    plan = rb.build_plan(
        project_root=project,
        data_directory=data,
        runtime_root=runtime,
        python_exe=Path(sys.executable),
        models_dir=models,
    )

    def fake_install_venv(self, step_id, tracker=None):
        (runtime / rb.VENV_SPECS[step_id]["dirname"]).mkdir(parents=True, exist_ok=True)
        return {"step_id": step_id, "status": "installed"}

    downloaders = []

    def factory(bs):
        downloader = _FakeDownloader(bs)
        downloaders.append(downloader)
        return downloader

    monkeypatch.setattr(rb.RuntimeBootstrap, "install_venv", fake_install_venv)
    monkeypatch.setattr(rb, "ModelDownloader", factory)

    steps = ("runtime_server", "model_asr", "model_tts")
    result = rb.InstallRun(bootstrap, plan).execute(steps)

    assert result["status"] == "succeeded", result
    assert downloaders, "the model steps must go through the (faked) downloader"

    # Card 验收 1-3: every model lands at Y/<repo_name>, and _step_target agrees.
    targets = [target for downloader in downloaders for _repo, target in downloader.targets]
    expected_names = {rb.MODEL_DIR_NAMES[repo_id] for repo_id in (rb.ASR_WORKFLOW_REPOS + rb.TTS_WORKFLOW_REPOS)}
    assert {target.name for target in targets} == expected_names
    for target in targets:
        assert target == models / target.name
        assert target.is_dir()
        assert _under(target, models)
    for step_id in rb.MODEL_STEPS:
        assert _under(rb._step_target(step_id, runtime, data, bootstrap.models_root), models), step_id

    # X (runtime root) only carries the venv plus the bootstrap log directory.
    assert bootstrap.server_python().parent.parent == runtime / "server"
    assert {entry.name for entry in runtime.iterdir() if entry.is_dir()} == {"server", "logs"}
    assert not (runtime / "models").exists()
    for name in expected_names:
        assert not (runtime / name).exists(), name

    # Z (data root) only carries voices/jobs -- never a model payload.
    data_dirs = {entry.name for entry in data.iterdir() if entry.is_dir()}
    assert data_dirs <= {"voices", "jobs"}, data_dirs
    assert "voices" in data_dirs  # default voice really written by the same run
    assert (data / "voices" / rb.VOICE_ID / "prompt.wav").is_file()
    assert not (data / "models").exists()
    for name in expected_names:
        assert not (data / name).exists(), name

    # Y is exactly the model root: three repo dirs and no voices/jobs inside.
    assert {entry.name for entry in models.iterdir() if entry.is_dir()} == expected_names
    assert not (models / "voices").exists()
    assert not (models / "jobs").exists()

    # The run states the model root once, with the truthful source label.
    records = [
        json.loads(line)
        for line in (runtime / "logs" / "bootstrap.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    stated = [record["payload"] for record in records
              if record.get("payload", {}).get("kind") == "models_root"]
    assert len(stated) == 1, stated
    assert stated[0]["root"] == str(models)
    assert stated[0]["source"] == "cli"


def test_install_cli_forwards_models_dir_to_bootstrap(tmp_path, monkeypatch, capsys):
    """`--install` feeds the executor the same `--models-dir` source as the plan."""
    runtime, models, data = tmp_path / "X", tmp_path / "Y", tmp_path / "Z"
    common = [
        "--data-dir", str(data),
        "--models-dir", str(models),
        "--runtime-root", str(runtime),
        "--project-root", str(tmp_path / "project"),
        "--python", sys.executable,
    ]
    plan = rb.build_plan(
        project_root=tmp_path / "project",
        data_directory=data,
        runtime_root=runtime,
        python_exe=Path(sys.executable),
        models_dir=models,
    )
    captured = {}

    class _BootstrapStub:
        def __init__(self, python_exe, data_directory, runtime_root=None, *,
                     models_dir=None, project_root=None, emit=None):
            captured.update(
                python=python_exe, data=data_directory, runtime=runtime_root,
                models=models_dir, project=project_root,
            )

    class _RunStub:
        def __init__(self, bootstrap, plan):
            captured["plan"] = plan

        def execute(self, steps, allow_patterns=None):
            return {"run_id": "t039-cli", "status": "succeeded", "results": [],
                    "log_path": "unused", "executed": True}

    monkeypatch.setattr(rb, "RuntimeBootstrap", _BootstrapStub)
    monkeypatch.setattr(rb, "InstallRun", _RunStub)

    code = rb.main(common + ["--install", "--accepted", "--plan-id", plan["plan_id"]])
    events = [json.loads(line) for line in capsys.readouterr().out.strip().splitlines() if line.strip()]

    assert code == 0, events
    assert captured["models"] == models
    assert captured["runtime"] == runtime
    assert captured["data"] == data
    assert captured["plan"]["models_root"] == str(models)
    assert events[-1]["payload"]["status"] == "succeeded"


# ------------------------------------------------- invariants (T-044 etc.) ---
def test_models_dir_does_not_touch_server_python_or_pip(tmp_path, monkeypatch):
    """Card 验收 1-4: interpreter, pip argv, retries and constraint file unchanged."""
    runtime, models, data = tmp_path / "X", tmp_path / "Y", tmp_path / "Z"
    bootstrap = rb.RuntimeBootstrap(
        Path(sys.executable),
        data,
        runtime_root=runtime,
        models_dir=models,
        project_root=tmp_path / "project",
        emit=lambda event: None,
        run_id="t039-invariants",
        log_path=tmp_path / "trace.jsonl",
        pip_retries=2,
        free_bytes_getter=lambda path: 100 * rb.GIB,
    )

    # server_python() stays the runtime\server interpreter, never inside models.
    assert bootstrap.server_python() == runtime / "server" / "Scripts" / "python.exe"
    assert not _under(bootstrap.server_python(), models)

    calls = []

    def recorder(args, *, timeout=None, env=None, cwd=None):
        calls.append({"args": [str(part) for part in args], "timeout": timeout, "env": dict(env or {})})
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(rb, "_run", recorder)
    completed = bootstrap._pip(bootstrap.server_python(), ["pkg==1.0"], "runtime_server")
    assert completed.returncode == 0
    assert len(calls) == 1
    argv, timeout, env = calls[0]["args"], calls[0]["timeout"], calls[0]["env"]

    assert argv[:4] == [str(bootstrap.server_python()), "-m", "pip", "install"]
    assert "--disable-pip-version-check" in argv
    assert argv.count("--constraint") == 1
    constraint_at = argv.index("--constraint")
    assert argv[constraint_at + 1] == str(rb.runtime_constraints_file())
    assert constraint_at < argv.index("pkg==1.0")  # T-044 order: option before packages
    assert timeout == 7200
    assert env.get("PIP_CONSTRAINT") == str(rb.runtime_constraints_file())

    # Retry count is still pip_retries+1 (3 attempts by default), not changed by T-039.
    attempts = []

    def failing(python, args, step_id, extra_constraint=None):
        attempts.append(step_id)
        return subprocess.CompletedProcess(args, 1, "", "simulated failure")

    bootstrap._pip = failing
    with pytest.raises(rb.BootstrapError) as exc:
        bootstrap._install_packages(
            "runtime_server", bootstrap.server_python(), ["pkg==1.0"], bootstrap.tracker, 0.1, 0.9
        )
    assert exc.value.code == "pip_install_failed"
    assert len(attempts) == bootstrap.pip_retries + 1 == 3
