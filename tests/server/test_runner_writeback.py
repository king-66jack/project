"""T-052 A2/A3/A5/A6: crash writeback, retry reset, fingerprint, stage_state.

Contract sources: docs/tasks/T-052-scheduler-cache-stopgap.md §一 A2/A3/A5/A6,
docs/DESIGN.md §7.3/§7.8/§9/§10, docs/SPEC.md §6 T-052 增补.

* A2 -- every ``BaseException`` leaving ``_run_job`` must land ``failed`` with
  ``error.code=runner_error`` in ``job.json`` (plus the matching event) and drop
  the ``executor.pid``/``executor.marker`` breadcrumbs.
* A3 -- ``retry`` resets ``stage/percent/error`` while keeping ``artifacts``,
  ``stage_state`` and ``work/``; ``cancel.flag`` is cleared.
* A5 -- ``stage_fingerprint`` is a content identity (size + SHA-256, no mtime):
  touching inputs never reruns a stage, changing one byte does.
* A6 -- a lost ``stage_state`` still reruns from ASR (never "outputs exist so
  skip") but appends a ``stage_state_missing`` audit event.

No real child process, model or network: the synthetic process factory writes
the declared outputs, like ``tests/server/runner_helpers.py`` does.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from runner import JobStore, ProcessResult, Runner, RunnerSettings, Status
from runner.context import file_fingerprint
from runner_helpers import create_job, synthetic_runner, stage_names

REPO_ROOT = Path(__file__).resolve().parents[2]


class ExplodingProcess:
    """Runtime manager whose single ``run`` call raises the injected exception."""

    def __init__(self, exc):
        self.exc = exc
        self.calls = 0
        self.cancel_flag = None

    @property
    def active_pid(self):
        return None

    def kill_active(self):
        return None

    def run(self, argv, cwd, stdout_path, stderr_path, timeout=None, env_extra=None):
        self.calls += 1
        Path(stderr_path).parent.mkdir(parents=True, exist_ok=True)
        Path(stderr_path).write_text("simulated executor crash\n", encoding="utf-8")
        raise self.exc


class TimedOutProcess:
    """Runtime manager whose single ``run`` call reports a timeout kill."""

    def __init__(self):
        self.calls = 0
        self.cancel_flag = None

    @property
    def active_pid(self):
        return None

    def kill_active(self):
        return None

    def run(self, argv, cwd, stdout_path, stderr_path, timeout=None, env_extra=None):
        self.calls += 1
        return ProcessResult(
            argv=list(argv),
            returncode=None,
            timed_out=True,
            kill_note="synthetic timeout kill",
        )


def _crashing_runner(tmp_path, exc):
    settings = RunnerSettings.default(REPO_ROOT)
    settings.jobs_root = tmp_path / "jobs"
    store = JobStore(settings.jobs_root)
    managers = []

    def factory(cancel_flag):
        manager = ExplodingProcess(exc)
        manager.cancel_flag = cancel_flag
        managers.append(manager)
        return manager

    runner = Runner(store=store, settings=settings, process_factory=factory)
    return runner, store, managers


def _reopen(store, job_id="job-a"):
    """Put a finished job back to ``queued`` so ``_run_job`` accepts it again."""
    state = store.load(job_id)
    state.status = Status.QUEUED.value
    store.save(state)


# --------------------------------------------------------------- A2 writeback ---


def test_unhandled_exception_lands_failed_runner_error_and_clears_executor(tmp_path):
    """未捕获异常：job.json+events 落 failed/runner_error，执行器面包屑清理。"""
    runner, store, managers = _crashing_runner(tmp_path, RuntimeError("launch exploded"))
    create_job(store)
    paths = store.paths("job-a")
    stale_marker = paths.runner_state_dir / "executor.marker"
    stale_marker.write_text("stale executor marker\n", encoding="utf-8")
    before_events = store.events("job-a")

    with pytest.raises(RuntimeError):
        runner._run_job("job-a")

    assert managers and managers[0].calls == 1
    state = store.load("job-a")
    assert state.status == "failed"
    assert state.error["code"] == "runner_error"
    assert "RuntimeError" in state.error["message"]
    # 失败点保留：不把 stage/percent 抹回 null/0。
    assert state.stage == "asr"
    events = store.events("job-a")
    assert len(events) == len(before_events) + 3  # running + asr + failed
    assert events[-1]["payload"] == state.to_payload()
    assert events[-1]["payload"]["status"] == "failed"
    assert not (paths.runner_state_dir / "executor.pid").exists(), "executor.pid 未清理"
    assert not stale_marker.exists(), "executor.marker 未清理"


def test_keyboard_interrupt_is_written_back_before_it_propagates(tmp_path):
    """KeyboardInterrupt：先回写 failed/runner_error，再原样上抛。"""
    runner, store, _ = _crashing_runner(tmp_path, KeyboardInterrupt())
    create_job(store)
    paths = store.paths("job-a")
    before_events = store.events("job-a")

    with pytest.raises(KeyboardInterrupt):
        runner._run_job("job-a")

    state = store.load("job-a")
    assert state.status == "failed"
    assert state.error["code"] == "runner_error"
    assert "KeyboardInterrupt" in state.error["message"]
    events = store.events("job-a")
    assert len(events) == len(before_events) + 3
    assert events[-1]["payload"] == state.to_payload()
    assert not (paths.runner_state_dir / "executor.pid").exists()


def test_nonzero_child_exit_is_failed_with_stage_code_and_event(tmp_path):
    """子进程非零退出：failed 回写 + 事件，stage 保留（不冻结在 running）。"""
    runner, store, calls, _order, _managers = synthetic_runner(tmp_path, fail_once=("asr",))
    create_job(store)
    paths = store.paths("job-a")
    (paths.runner_state_dir / "executor.marker").write_text(
        "stale executor marker\n", encoding="utf-8")

    runner._run_job("job-a")

    state = store.load("job-a")
    assert state.status == "failed"
    assert "exit code 7" in state.error["message"]
    assert state.stage == "asr"
    events = store.events("job-a")
    assert events[-1]["payload"] == state.to_payload()
    assert events[-1]["payload"]["status"] == "failed"
    assert calls[("job-a", "asr")] == 1 and len(calls) == 1
    assert not (paths.runner_state_dir / "executor.pid").exists(), "executor.pid 未清理"
    assert not (paths.runner_state_dir / "executor.marker").exists(), "executor.marker 未清理"


def test_timeout_is_failed_and_clears_executor_breadcrumbs(tmp_path):
    """子进程超时：failed/asr_timeout 回写，并清理 executor.pid/executor.marker。"""
    settings = RunnerSettings.default(REPO_ROOT)
    settings.jobs_root = tmp_path / "jobs"
    store = JobStore(settings.jobs_root)
    managers = []

    def factory(cancel_flag):
        manager = TimedOutProcess()
        manager.cancel_flag = cancel_flag
        managers.append(manager)
        return manager

    runner = Runner(store=store, settings=settings, process_factory=factory)
    create_job(store)
    paths = store.paths("job-a")
    (paths.runner_state_dir / "executor.marker").write_text(
        "stale executor marker\n", encoding="utf-8")

    runner._run_job("job-a")

    state = store.load("job-a")
    assert state.status == "failed"
    assert state.error["code"] == "asr_timeout"
    assert state.stage == "asr"
    assert managers and managers[0].calls == 1
    assert not (paths.runner_state_dir / "executor.pid").exists(), "executor.pid 未清理"
    assert not (paths.runner_state_dir / "executor.marker").exists(), "executor.marker 未清理"


# ------------------------------------------------------------- A3 retry reset ---


def test_retry_resets_progress_and_keeps_artifacts_stage_state(tmp_path):
    """retry：stage=null/percent=0/error=null，artifacts/stage_state 保持，清 cancel.flag。"""
    runner, store, _calls, _order, _managers = synthetic_runner(tmp_path)
    create_job(store)
    paths = store.paths("job-a").ensure()
    artifact = {"kind": "wav", "path": str(paths.output / "final.wav")}
    state = store.load("job-a")
    state.status = Status.FAILED.value
    state.stage = "stage1"
    state.percent = 53
    state.error = {"code": "stage1_failed", "message": "synthetic injected failure"}
    state.artifacts = [dict(artifact)]
    store.emit(state)
    store.save_stage_state(
        "job-a",
        {"schema_version": 1, "stages": {"asr": {"fingerprint": "f" * 64}}},
    )
    stage_state_bytes = paths.stage_state.read_bytes()
    paths.cancel_flag.write_text("cancel requested\n", encoding="utf-8")
    before_events = store.events("job-a")

    returned = runner.retry("job-a")

    assert returned.status == "queued"
    assert returned.stage is None and returned.percent == 0 and returned.error is None
    persisted = store.load("job-a")
    assert persisted.status == "queued"
    assert persisted.stage is None
    assert persisted.percent == 0
    assert persisted.error is None
    assert persisted.artifacts == [artifact], "artifacts 必须保留可下载"
    assert paths.stage_state.read_bytes() == stage_state_bytes, "stage_state 不得改动"
    assert not paths.cancel_flag.exists(), "cancel.flag 必须清掉"
    events = store.events("job-a")
    assert len(events) == len(before_events) + 1
    assert events[-1]["payload"]["status"] == "queued"
    assert events[-1]["payload"] == persisted.to_payload()
    assert runner.pending() == 1


# --------------------------------------------------------- A5 stage fingerprint ---


def test_file_fingerprint_ignores_mtime_and_tracks_single_byte(tmp_path):
    """fingerprint 形状 {path,exists,size,sha256}；同内容改 mtime 不变，改 1 字节变。"""
    target = tmp_path / "stage-input.bin"
    target.write_bytes(b"abcdefgh")
    first = file_fingerprint(target)
    assert set(first) == {"path", "exists", "size", "sha256"}
    assert first["exists"] is True and first["size"] == 8

    mtime_before = target.stat().st_mtime_ns
    os.utime(target, (1_600_000_000, 1_600_000_000))
    assert target.stat().st_mtime_ns != mtime_before
    assert file_fingerprint(target) == first, "mtime 不得进入指纹"

    data = bytearray(target.read_bytes())
    data[3] ^= 0xFF
    target.write_bytes(bytes(data))
    third = file_fingerprint(target)
    assert third["size"] == first["size"]
    assert third["sha256"] != first["sha256"], "1 字节内容变化必须换指纹"

    missing = file_fingerprint(tmp_path / "missing.bin")
    assert missing["exists"] is False and "sha256" not in missing


def test_same_content_new_mtime_skips_every_stage(tmp_path):
    """整链已完成后只改 mtime：所有阶段跳过、任务仍 succeeded。"""
    runner, store, calls, _order, _managers = synthetic_runner(tmp_path)
    create_job(store)
    runner._run_job("job-a")
    assert store.load("job-a").status == "succeeded"
    before = dict(calls)
    assert len(before) == 6

    touched = 0
    for path in store.paths("job-a").root.rglob("*"):
        if path.is_file():
            os.utime(path, (1_600_000_000, 1_600_000_000))
            touched += 1
    assert touched > 0

    _reopen(store)
    runner._run_job("job-a")

    assert calls == before, "仅改 mtime 不得重跑阶段: {0}".format(calls)
    assert store.load("job-a").status == "succeeded"


def test_single_byte_change_reruns_from_asr(tmp_path):
    """输入视频改 1 字节（大小不变）：ASR 指纹失效并重跑。"""
    runner, store, calls, order, _managers = synthetic_runner(tmp_path)
    create_job(store)
    runner._run_job("job-a")
    assert calls[("job-a", "asr")] == 1

    video = store.paths("job-a").input / "source.mp4"
    original = bytearray(video.read_bytes())
    size = len(original)
    original[0] ^= 0xFF
    video.write_bytes(bytes(original))
    assert video.stat().st_size == size

    order.clear()
    _reopen(store)
    runner._run_job("job-a")

    assert calls[("job-a", "asr")] == 2, "改字节必须让 ASR 重跑"
    # asr/survey/compress 都把输入视频列进 requires，其余阶段内容未变则跳过。
    assert stage_names(order, "job-a") == ["asr", "survey", "compress"]
    for stage in ("stage1", "tts", "render"):
        assert calls[("job-a", stage)] == 1, "{0} 输入未变却重跑".format(stage)
    assert store.load("job-a").status == "succeeded"


# ------------------------------------------------------- A6 stage_state missing ---


def test_missing_stage_state_is_audited_and_still_reruns_from_asr(tmp_path, caplog):
    """stage_state 缺失：落 stage_state_missing 审计事件，且仍从 ASR 全链重跑。"""
    runner, store, calls, order, _managers = synthetic_runner(tmp_path)
    create_job(store)
    runner._run_job("job-a")
    first_asr = calls[("job-a", "asr")]
    paths = store.paths("job-a")
    assert paths.stage_state.is_file()
    paths.stage_state.unlink()

    order.clear()
    _reopen(store)
    with caplog.at_level("WARNING"):
        runner._run_job("job-a")

    assert calls[("job-a", "asr")] == first_asr + 1, "不得因产物存在而跳过 ASR"
    assert stage_names(order, "job-a")[0] == "asr"
    assert len(stage_names(order, "job-a")) == 6, "stage_state 缺失时整链重跑"

    audits = [event for event in store.events("job-a")
              if event.get("check") == "stage_state_missing"]
    assert len(audits) == 1
    audit = audits[0]
    assert set(audit) == {"seq", "ts", "payload", "check", "level", "details"}
    assert audit["level"] == "warning"
    assert audit["details"]["from_stage"] == "asr"
    assert audit["details"]["existing_outputs"], "必须报出被无视的旧产物"
    assert set(audit["details"]["existing_outputs"]) == {
        "asr", "survey", "stage1", "tts", "compress", "render"}
    assert audit["payload"]["id"] == "job-a"
    assert any("stage_state missing" in record.getMessage() for record in caplog.records)
    assert store.load("job-a").status == "succeeded"


def test_first_run_without_stage_state_has_no_audit_event(tmp_path):
    """首次运行没有旧产物：不得误报 stage_state_missing。"""
    runner, store, _calls, _order, _managers = synthetic_runner(tmp_path)
    create_job(store)
    runner._run_job("job-a")
    checks = [event.get("check") for event in store.events("job-a") if event.get("check")]
    assert "stage_state_missing" not in checks
    assert json.loads(store.paths("job-a").job_json.read_text(encoding="utf-8"))["status"] == (
        "succeeded")
