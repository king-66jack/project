"""T-032: startup reconcile of stale ``cancelling`` jobs and safe deletion.

Liveness needs all three facts (PID + job marker on command line + plausible
start time); an unanswerable process query is conservatively "possibly active".
All fixtures stay under tests/server/.tmp/ via the local tmp_path fixture.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from runner import JobStore, Runner, RunnerSettings, Status
from runner.models import SCHEMA_VERSION
from runner.runner import ProcessInfo, ProcessInspector

REPO_ROOT = Path(__file__).resolve().parents[2]


class FakeInspector(ProcessInspector):
    """Deterministic process table; ``None`` models a failed query."""

    def __init__(self, processes=None):
        self.processes = processes

    def snapshot(self):
        return self.processes


def _make_runner(tmp_path, processes=None):
    settings = RunnerSettings.default(REPO_ROOT)
    settings.jobs_root = tmp_path / "jobs"
    store = JobStore(settings.jobs_root)
    inspector = FakeInspector([] if processes is None else processes)
    runner = Runner(store=store, settings=settings, plans=(),
                    process_inspector=inspector, reconcile_on_start=False)
    return runner, store, inspector


def _seed(store, job_id, status="cancelling", percent=42, *, created_at=None):
    store.create(job_id, voice_id="voice_odette")
    state = store.load(job_id)
    state.status = status
    state.percent = percent
    store.emit(state)
    if created_at is not None:
        # Backdate the first event so the plausibility window is deterministic.
        path = store.paths(job_id).events_jsonl
        lines = path.read_text(encoding="utf-8").splitlines()
        event = json.loads(lines[0])
        event["ts"] = created_at.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        lines[0] = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return state


def _snapshot(root, job_id):
    """Byte hash of every file under one job directory, keyed by relative path."""
    job_root = root / job_id
    return {
        str(path.relative_to(job_root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in job_root.rglob("*") if path.is_file()
    }


def _active_process(job_id, root, *, offset=-3.0, marker=True):
    command = "python stage_child.py --job {0}".format(job_id) if marker else "python unrelated.py"
    return ProcessInfo(pid=os.getpid() + 1000, command_line=command,
                       started_at=time.time() + offset)


def test_status_enum_is_frozen_six_values():
    assert {status.value for status in Status} == {
        "queued", "running", "cancelling", "succeeded", "failed", "cancelled"}
    assert SCHEMA_VERSION == 1


def test_inactive_cancelling_job_is_converged_to_cancelled(tmp_path):
    """无活动执行者：cancelling → cancelled，并追加一条终态事件。"""
    runner, store, inspector = _make_runner(tmp_path, processes=[])
    _seed(store, "orphan-cancelling")
    before_events = store.events("orphan-cancelling")

    assert runner.reconcile() == ["orphan-cancelling"]
    state = store.load("orphan-cancelling")
    assert state.status == "cancelled"
    assert state.percent == 42  # 进度不倒退
    events = store.events("orphan-cancelling")
    assert len(events) == len(before_events) + 1
    last = events[-1]
    assert set(last) == {"seq", "ts", "payload"}
    assert last["seq"] == before_events[-1]["seq"] + 1
    assert last["payload"]["status"] == "cancelled"
    assert last["payload"] == state.to_payload()


def test_active_job_with_pid_marker_and_time_window_is_kept(tmp_path):
    """PID + 命令行含任务标记 + 启动时间合理：保持 cancelling，不杀进程。"""
    job_id = "live-cancelling"
    runner, store, inspector = _make_runner(tmp_path)
    _seed(store, job_id, created_at=datetime.now(timezone.utc) - timedelta(seconds=60))
    inspector.processes = [_active_process(job_id, store.paths(job_id).root)]
    before_events = store.events(job_id)

    verdict = runner.executor_verdict(job_id)
    assert verdict.active and not verdict.uncertain and verdict.deletable is False
    assert runner.reconcile() == []
    assert store.load(job_id).status == "cancelling"
    assert store.events(job_id) == before_events
    with pytest.raises(Exception):
        runner.delete(job_id)
    assert store.load(job_id).status == "cancelling"


def test_pid_reuse_without_job_marker_is_inactive(tmp_path):
    """PID 被无关进程复用（命令行无任务标记）→ 判不活跃并落 cancelled。"""
    job_id = "reused-pid"
    runner, store, inspector = _make_runner(tmp_path)
    _seed(store, job_id)
    inspector.processes = [_active_process(job_id, store.paths(job_id).root, marker=False)]
    assert runner.executor_verdict(job_id).active is False
    assert runner.reconcile() == [job_id]
    assert store.load(job_id).status == "cancelled"


def test_process_started_before_job_creation_is_inactive(tmp_path):
    """启动时间早于任务创建（超出时间窗）→ 判不活跃（合理边界 CREATED-2s）。"""
    job_id = "early-process"
    runner, store, inspector = _make_runner(tmp_path)
    _seed(store, job_id)
    inspector.processes = [_active_process(job_id, store.paths(job_id).root, offset=-10_000)]
    assert runner.executor_verdict(job_id).active is False
    assert runner.reconcile() == [job_id]
    assert store.load(job_id).status == "cancelled"


def test_process_started_in_future_is_inactive(tmp_path):
    """启动时间在未来 → 不是本任务的执行者，落 cancelled。"""
    job_id = "future-process"
    runner, store, inspector = _make_runner(tmp_path)
    _seed(store, job_id)
    inspector.processes = [_active_process(job_id, store.paths(job_id).root, offset=+10_000)]
    assert runner.executor_verdict(job_id).active is False
    assert runner.reconcile() == [job_id]
    assert store.load(job_id).status == "cancelled"


def test_uncertain_snapshot_failure_keeps_cancelling(tmp_path):
    """进程查询失败（snapshot=None）→ 保守保留，不落 cancelled、不改写事件。"""
    job_id = "uncertain-job"
    runner, store, inspector = _make_runner(tmp_path, processes=None)
    inspector.snapshot = lambda: None  # 模拟查询失败
    _seed(store, job_id)
    before_events = store.events(job_id)

    verdict = runner.executor_verdict(job_id)
    assert verdict.active and verdict.uncertain
    assert runner.reconcile() == []
    assert store.load(job_id).status == "cancelling"
    assert store.events(job_id) == before_events


def test_queued_and_running_orphans_are_not_touched(tmp_path):
    """queued/running 孤儿不在本卡范围：保持原状态、无新事件。"""
    runner, store, inspector = _make_runner(tmp_path, processes=[])
    for status in ("queued", "running"):
        _seed(store, "orphan-{0}".format(status), status=status)
    before = {status: store.events("orphan-{0}".format(status)) for status in ("queued", "running")}

    assert runner.reconcile() == []
    for status in ("queued", "running"):
        job_id = "orphan-{0}".format(status)
        assert store.load(job_id).status == status
        assert store.events(job_id) == before[status]


def test_reconcile_writes_only_job_json_and_events_jsonl(tmp_path):
    """reconcile 只写目标 job.json/events.jsonl；其余文件字节哈希不变。"""
    live_id, dead_id, queued_id = "make-live", "make-dead", "make-queued"
    runner, store, inspector = _make_runner(tmp_path)
    created = datetime.now(timezone.utc) - timedelta(seconds=60)
    for job_id, status in ((live_id, "cancelling"), (dead_id, "cancelling"),
                           (queued_id, "queued")):
        _seed(store, job_id, status=status, created_at=created)
        paths = store.paths(job_id).ensure()
        for folder, name in (("input", "source.mp4"), ("work", "partial.bin"),
                             ("output", "dubbed.mp4")):
            (getattr(paths, folder) / name).write_bytes((job_id + name).encode("utf-8"))
    inspector.processes = [_active_process(live_id, store.paths(live_id).root)]

    before = {job_id: _snapshot(store.jobs_root, job_id)
              for job_id in (live_id, dead_id, queued_id)}
    assert runner.reconcile() == [dead_id]
    after = {job_id: _snapshot(store.jobs_root, job_id)
             for job_id in (live_id, dead_id, queued_id)}

    assert after[live_id] == before[live_id], "活跃任务文件被改写"
    assert after[queued_id] == before[queued_id], "queued 任务文件被改写"
    changed = {name for name in before[dead_id]
               if before[dead_id][name] != after[dead_id].get(name)}
    assert changed == {"job.json", "events.jsonl"}
    assert set(before[dead_id]) == set(after[dead_id]), "reconcile 删除/新增了文件"
    assert store.load(live_id).status == "cancelling"
    assert store.load(dead_id).status == "cancelled"
    assert store.load(queued_id).status == "queued"


def test_start_calls_reconcile_before_worker_accepts_jobs(tmp_path):
    """Runner.start 在线程接受任务前执行 reconcile（通过注入 inspector 观察）。"""
    runner, store, inspector = _make_runner(tmp_path, processes=[])
    runner._reconcile_on_start = True
    _seed(store, "startup-cancelling")
    runner.start()
    try:
        assert runner.is_alive
        assert store.load("startup-cancelling").status == "cancelled"
    finally:
        runner.stop()


def test_start_reconcile_exception_is_visible_and_does_not_block(tmp_path, caplog):
    """reconcile 异常不得静默导致永久 cancelling：告警可见且线程照常启动。"""
    runner, store, inspector = _make_runner(tmp_path)
    runner._reconcile_on_start = True
    _seed(store, "broken-reconcile")
    inspector.snapshot = lambda: (_ for _ in ()).throw(RuntimeError("probe exploded"))
    with caplog.at_level("WARNING"):
        runner.start()
        try:
            assert runner.is_alive
            # 查询失败按“可能活跃”保守保留，且告警可见。
            assert store.load("broken-reconcile").status == "cancelling"
            assert any("process query" in record.getMessage() for record in caplog.records)
        finally:
            runner.stop()
