"""T-004 item 4: real Windows taskkill /T /F against child + grandchild."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from runner import ProcessManager, ProcessResult, Runner, RunnerSettings, Stage
from runner.store import JobStore
from runner.stages import StagePlan
from runner.process import pid_alive
from runner_helpers import REPO_ROOT, create_job

if sys.platform != "win32":
    pytest.skip("Windows real process-tree acceptance requires win32", allow_module_level=True)


class TreeStage(StagePlan):
    stage = Stage.ASR
    venv = "media"
    start_percent = 1
    end_percent = 10

    def requires(self, ctx):
        return [ctx.video]

    def outputs(self, ctx):
        return [ctx.paths.stage_dir("asr") / "done.txt"]

    def command(self, ctx):
        return [
            sys.executable,
            str(Path(__file__).with_name("tree_worker.py")),
            "--depth", "2",
            "--pid-dir", str(ctx.paths.stage_dir("asr") / "pids"),
        ]


class RecordingManager(ProcessManager):
    def __init__(self, cancel_flag):
        super().__init__(cancel_flag=cancel_flag, poll_interval=0.05, kill_grace_seconds=5)
        self.last_result = None

    def run(self, *args, **kwargs):
        self.last_result = super().run(*args, **kwargs)
        return self.last_result


def test_cancel_flag_and_real_windows_process_tree_termination(tmp_path, wait_until):
    if not shutil.which("taskkill"):
        pytest.skip("taskkill.exe is unavailable")
    settings = RunnerSettings.default(REPO_ROOT)
    settings.jobs_root = tmp_path / "jobs"
    store = JobStore(settings.jobs_root)
    managers = []

    def factory(cancel_flag):
        manager = RecordingManager(cancel_flag)
        managers.append(manager)
        return manager

    runner = Runner(store=store, settings=settings, plans=(TreeStage(),), process_factory=factory)
    create_job(store)
    pid_dir = store.paths("job-a").stage_dir("asr") / "pids"
    pids = []
    def pids_ready():
        try:
            return all(int((pid_dir / "pid-{0}.txt".format(depth)).read_text()) > 0 for depth in range(3))
        except (OSError, ValueError):
            return False

    runner.start()
    try:
        runner.submit("job-a")
        wait_until(pids_ready)
        pids = [int((pid_dir / "pid-{0}.txt".format(depth)).read_text()) for depth in range(3)]
        assert all(pid_alive(pid) for pid in pids)
        runner.cancel("job-a")
        wait_until(lambda: store.load("job-a").status == "cancelled")
        wait_until(lambda: all(not pid_alive(pid) for pid in pids))
        assert store.paths("job-a").cancel_flag.is_file()
        assert managers[0].last_result.cancelled
        assert "taskkill rc=0" in managers[0].last_result.kill_note
        assert "/T /F /PID" in managers[0].last_result.kill_note or "taskkill rc=0" in managers[0].last_result.kill_note
        events = store.events("job-a")
        assert events[-1]["payload"]["status"] == "cancelled"
        assert events[-1]["payload"] == store.load("job-a").to_payload()
        assert store.load("job-a").artifacts == []
    finally:
        runner.stop()
        for pid in pids:
            if pid_alive(pid):
                subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(pid)],
                    capture_output=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW,
                )
