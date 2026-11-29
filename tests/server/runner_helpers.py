"""Synthetic stage runner: exercises real Runner state logic without models."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from runner import JobStore, ProcessResult, Runner, RunnerSettings, Stage
from runner.context import build_context
from runner.runner import STAGE_ORDER
from runner.stages import STAGE_PLANS

REPO_ROOT = Path(__file__).resolve().parents[2]


class SyntheticProcess:
    """Materializes declared stage outputs and records serial execution."""

    def __init__(self, store, settings, calls, order, observations, fail_once=(), omit_output=None):
        self.store = store
        self.settings = settings
        self.calls = calls
        self.order = order
        self.observations = observations
        self.fail_once = fail_once if isinstance(fail_once, set) else set(fail_once)
        self.omit_output = omit_output
        self.cancel_flag = None
        self._active = 0
        self._max_active = 0
        self._lock = threading.Lock()
        self.threads = []

    @property
    def busy(self):
        with self._lock:
            return self._active > 0

    @property
    def active_pid(self):
        return None

    def kill_active(self):
        return None

    def run(self, argv, cwd, stdout_path, stderr_path, timeout=None, env_extra=None):
        job_id = self.cancel_flag.parent.parent.name
        state = self.store.load(job_id)
        ctx = build_context(self.settings, self.store.paths(job_id), state)
        script = Path(argv[1]).name
        plan = next(
            item for item in STAGE_PLANS
            if Path(item.command(ctx)[1]).name == script
        )
        stage = plan.stage.value
        key = (job_id, stage)
        with self._lock:
            self.calls[key] = self.calls.get(key, 0) + 1
            self.order.append(key)
            self.threads.append(threading.get_ident())
            self._active += 1
            self._max_active = max(self._max_active, self._active)
        try:
            self.observations.append((job_id, stage, self.store.load(job_id).status))
            time.sleep(0.002)
            if stage in self.fail_once:
                self.fail_once.remove(stage)
                Path(stderr_path).parent.mkdir(parents=True, exist_ok=True)
                Path(stderr_path).write_text("synthetic injected failure\n", encoding="utf-8")
                return ProcessResult(argv=list(argv), returncode=7, pid=123)
            outputs = list(plan.outputs(ctx))
            if stage == self.omit_output:
                outputs = outputs[:-1]
            for output in outputs:
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes(("synthetic {0}/{1}\n".format(stage, output.name)).encode())
            return ProcessResult(argv=list(argv), returncode=0, pid=123)
        finally:
            with self._lock:
                self._active -= 1

    @property
    def max_active(self):
        return self._max_active


def synthetic_runner(tmp_path, *, fail_once=(), omit_output=None):
    settings = RunnerSettings.default(REPO_ROOT)
    settings.jobs_root = tmp_path / "jobs"
    store = JobStore(settings.jobs_root)
    calls, order, observations, managers = {}, [], [], []
    remaining_failures = set(fail_once)

    def factory(cancel_flag):
        manager = SyntheticProcess(
            store, settings, calls, order, observations,
            fail_once=remaining_failures, omit_output=omit_output,
        )
        manager.cancel_flag = cancel_flag
        managers.append(manager)
        return manager

    runner = Runner(store=store, settings=settings, process_factory=factory)
    return runner, store, calls, order, managers


def create_job(store, job_id="job-a"):
    paths = store.paths(job_id).ensure()
    video = paths.input / "source.mp4"
    video.write_bytes(b"synthetic mp4 container\n")
    state = store.create(job_id, voice_id="voice_odette")
    return state


def stage_names(order, job_id):
    return [stage for current_id, stage in order if current_id == job_id]


def assert_monotonic(events):
    values = [event["payload"]["percent"] for event in events]
    assert values == sorted(values), values
    assert all(0 <= value <= 100 for value in values)
