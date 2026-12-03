"""T-032/T-052 A1: startup reconcile of stale ``cancelling``/``running`` jobs.

Liveness needs all three facts (PID + job marker on command line + plausible
start time); an unanswerable process query is conservatively "possibly active".
T-052 A1 adds the ``running`` branch: no live executor -> ``failed``/
``runner_lost`` with ``stage``/``percent`` kept.  ``queued`` is never rewritten
either, but its in-memory FIFO slot (lost with the previous process) is restored
by reconcile after the same liveness verdict; terminal states are never touched.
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
from runner import JobConflict, JobStore, Runner, RunnerSettings, Status
from runner.models import SCHEMA_VERSION
from runner.runner import (
    RUNNER_LOST_CODE,
    RUNNER_LOST_MESSAGE,
    ProcessInfo,
    ProcessInspector,
)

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


def _seed(store, job_id, status="cancelling", percent=42, *, created_at=None,
          stage=None):
    store.create(job_id, voice_id="voice_odette")
    state = store.load(job_id)
    state.status = status
    state.percent = percent
    state.stage = stage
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


def test_status_enum_is_frozen_seven_values():
    """T-060/T-063 裁决 a：状态枚举 7 值（新增终态 ``completed_partial``）。"""
    from runner.models import RETRYABLE_STATUSES, TERMINAL_STATUSES

    assert {status.value for status in Status} == {
        "queued", "running", "cancelling", "succeeded", "completed_partial",
        "failed", "cancelled"}
    assert TERMINAL_STATUSES == {
        "succeeded", "completed_partial", "failed", "cancelled"}
    # SPEC §5 裁决 a：retry 放行 failed/cancelled/completed_partial 三态。
    assert RETRYABLE_STATUSES == {"failed", "cancelled", "completed_partial"}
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


def test_running_orphan_without_executor_fails_with_runner_lost(tmp_path):
    """T-052 A1：running 无执行器 → failed/runner_lost，stage/percent 保留，追加 1 事件。"""
    job_id = "orphan-running"
    runner, store, inspector = _make_runner(tmp_path, processes=[])
    _seed(store, job_id, status="running", percent=2, stage="asr")
    # A live-looking artifact set must survive untouched.
    paths = store.paths(job_id).ensure()
    (paths.work / "partial.bin").write_bytes(b"partial work\n")
    before_events = store.events(job_id)
    before_files = _snapshot(store.jobs_root, job_id)

    assert runner.reconcile() == [job_id]

    state = store.load(job_id)
    assert state.status == "failed"
    assert state.error == {"code": RUNNER_LOST_CODE, "message": RUNNER_LOST_MESSAGE}
    assert state.stage == "asr" and state.percent == 2, "进度/阶段不得回退为 null/0"
    events = store.events(job_id)
    assert len(events) == len(before_events) + 1, "只允许追加 1 条事件"
    last = events[-1]
    assert set(last) == {"seq", "ts", "payload"}
    assert last["seq"] == before_events[-1]["seq"] + 1
    assert last["payload"] == state.to_payload()
    assert last["payload"]["status"] == "failed"
    after_files = _snapshot(store.jobs_root, job_id)
    changed = {name for name in before_files
               if before_files[name] != after_files.get(name)}
    assert changed == {"job.json", "events.jsonl"}, "只写 job.json + events.jsonl"
    assert set(before_files) == set(after_files), "不得删除目录/产物"
    assert (paths.work / "partial.bin").read_bytes() == b"partial work\n"


def test_queued_orphan_is_requeued_but_never_rewritten(tmp_path):
    """queued 不在自动改写范围（无新事件、字节不变），但重启后必须重新入队。"""
    job_id = "orphan-queued"
    runner, store, inspector = _make_runner(tmp_path, processes=[])
    _seed(store, job_id, status="queued", percent=0)
    before_events = store.events(job_id)
    before_files = _snapshot(store.jobs_root, job_id)

    assert runner.reconcile() == []
    assert runner.last_requeued == [job_id]
    assert runner.pending() == 1
    assert runner._queue.get_nowait() == job_id, "queued 作业未进入 FIFO"
    assert store.load(job_id).status == "queued"
    assert store.events(job_id) == before_events
    assert _snapshot(store.jobs_root, job_id) == before_files


def test_every_queued_job_is_requeued_after_restart(tmp_path):
    """重启后所有 queued 作业按 id 顺序回到 FIFO，状态与事件都不改写。"""
    runner, store, inspector = _make_runner(tmp_path, processes=[])
    queued_ids = ["queued-a", "queued-b"]
    for job_id in queued_ids:
        _seed(store, job_id, status="queued", percent=0)
    _seed(store, "done-queued", status="succeeded", percent=100, stage="render")
    before = {job_id: _snapshot(store.jobs_root, job_id) for job_id in queued_ids}

    assert runner.reconcile() == []
    assert runner.last_requeued == queued_ids
    assert runner.pending() == len(queued_ids)
    drained = [runner._queue.get_nowait() for _ in queued_ids]
    assert drained == queued_ids
    for job_id in queued_ids:
        assert store.load(job_id).status == "queued"
        assert _snapshot(store.jobs_root, job_id) == before[job_id]


def test_queued_job_with_live_executor_is_not_requeued(tmp_path):
    """queued 但仍有带任务标记的活跃进程：不重复入队（单 worker 红线）。"""
    job_id = "queued-with-executor"
    runner, store, inspector = _make_runner(tmp_path)
    _seed(store, job_id, status="queued", percent=0,
          created_at=datetime.now(timezone.utc) - timedelta(seconds=60))
    inspector.processes = [_active_process(job_id, store.paths(job_id).root)]
    before_events = store.events(job_id)

    assert runner.reconcile() == []
    assert runner.last_requeued == []
    assert runner.pending() == 0
    assert store.load(job_id).status == "queued"
    assert store.events(job_id) == before_events


def test_repeated_reconcile_does_not_double_enqueue(tmp_path):
    """同一进程内二次 reconcile 不得把同一 job 再入队一次。"""
    job_id = "queued-twice"
    runner, store, inspector = _make_runner(tmp_path, processes=[])
    _seed(store, job_id, status="queued", percent=0)

    assert runner.reconcile() == []
    assert runner.last_requeued == [job_id]
    assert runner.reconcile() == []
    assert runner.last_requeued == []
    assert runner.pending() == 1
    assert runner._queue.get_nowait() == job_id


def test_reconcile_without_queued_jobs_clears_last_requeued(tmp_path):
    """无 queued 作业的一轮 reconcile 必须清空上一轮的 last_requeued。"""
    runner, store, inspector = _make_runner(tmp_path, processes=[])
    _seed(store, "was-queued", status="queued", percent=0)
    assert runner.reconcile() == []
    assert runner.last_requeued == ["was-queued"]
    # 上一轮的 queued 作业已入队并离开 queued 状态；本轮只剩 cancelling 孤儿。
    state = store.load("was-queued")
    state.status = "failed"
    store.save(state)
    _seed(store, "only-cancelling", status="cancelling", percent=30)

    assert runner.reconcile() == ["only-cancelling"]
    assert runner.last_requeued == [], "queued 为空时 last_requeued 不得残留陈旧列表"


def test_interleaved_enqueue_during_reconcile_does_not_double_queue(tmp_path):
    """双 reconcile/retry 在判重与入队之间交错：同一 job 在 FIFO 只占一个槽。

    判重与 add+put 必须在同一 _state_lock 临界区内完成（_try_enqueue）；
    本用例把并发入队注入在 _requeue_queued 判重之后、入队之前的窗口里。
    """
    job_id = "queued-race"
    runner, store, inspector = _make_runner(tmp_path, processes=[])
    _seed(store, job_id, status="queued", percent=0)
    real_verdict = runner._executor_verdict
    raced = []

    def verdict_with_interleave(candidate, snapshot):
        if candidate == job_id and not raced:
            raced.append(candidate)
            # 模拟并发的 retry/第二次 reconcile 恰在判重后、入队前完成入队。
            assert runner._try_enqueue(job_id) is True
        return real_verdict(candidate, snapshot)

    runner._executor_verdict = verdict_with_interleave

    assert runner.reconcile() == []
    assert runner.last_requeued == [], "交错方已占 FIFO 槽，本轮不得重复入队"
    assert runner.pending() == 1
    assert runner._queue.get_nowait() == job_id


def test_restarted_runner_actually_runs_the_requeued_job(tmp_path, wait_until):
    """重启（start → reconcile → worker）后 queued 作业被 worker 取走执行。"""
    job_id = "queued-after-restart"
    runner, store, inspector = _make_runner(tmp_path, processes=[])
    runner._reconcile_on_start = True
    _seed(store, job_id, status="queued", percent=0)
    before_events = store.events(job_id)
    seen = []
    runner._run_job = lambda current: seen.append(current)

    runner.start()
    try:
        wait_until(lambda: seen == [job_id])
    finally:
        runner.stop()
    assert store.load(job_id).status == "queued", "reconcile 只恢复队列，不改写状态"
    assert store.events(job_id) == before_events


def test_live_running_executor_is_kept_and_delete_conflicts(tmp_path):
    """T-052 A1：活跃 PID（命令行含标记 + 启动时间合理）不误杀，DELETE 仍 409。"""
    job_id = "live-running"
    runner, store, inspector = _make_runner(tmp_path)
    _seed(store, job_id, status="running", percent=12, stage="tts",
          created_at=datetime.now(timezone.utc) - timedelta(seconds=60))
    inspector.processes = [_active_process(job_id, store.paths(job_id).root)]
    before_events = store.events(job_id)

    verdict = runner.executor_verdict(job_id)
    assert verdict.active and not verdict.uncertain and verdict.deletable is False
    assert runner.reconcile() == []
    state = store.load(job_id)
    assert state.status == "running" and state.stage == "tts" and state.percent == 12
    assert state.error is None
    assert store.events(job_id) == before_events

    with pytest.raises(JobConflict):
        runner.delete(job_id)
    assert store.load(job_id).status == "running"


def test_uncertain_snapshot_keeps_running_orphan(tmp_path):
    """进程查询失败（不可知）→ running 保守保留，不改写、不落 failed。"""
    job_id = "uncertain-running"
    runner, store, inspector = _make_runner(tmp_path, processes=None)
    inspector.snapshot = lambda: None
    _seed(store, job_id, status="running", percent=2, stage="asr")
    before_events = store.events(job_id)

    assert runner.executor_verdict(job_id).uncertain is True
    assert runner.reconcile() == []
    assert store.load(job_id).status == "running"
    assert store.events(job_id) == before_events


def test_succeeded_job_is_never_rewritten(tmp_path):
    """终态永不改写：succeeded 字节不变、无新事件。"""
    job_id = "done-job"
    runner, store, inspector = _make_runner(tmp_path, processes=[])
    _seed(store, job_id, status="succeeded", percent=100, stage="render")
    before_events = store.events(job_id)
    before_files = _snapshot(store.jobs_root, job_id)

    assert runner.reconcile() == []
    assert store.load(job_id).status == "succeeded"
    assert store.events(job_id) == before_events
    assert _snapshot(store.jobs_root, job_id) == before_files


def test_reconcile_splits_cancelling_from_running_in_one_pass(tmp_path):
    """同一批：cancelling→cancelled（不变）、running→failed、queued/succeeded 不动。"""
    runner, store, inspector = _make_runner(tmp_path, processes=[])
    ids = {
        "cancelling": "batch-cancelling",
        "running": "batch-running",
        "queued": "batch-queued",
        "succeeded": "batch-succeeded",
    }
    _seed(store, ids["cancelling"], status="cancelling", percent=30)
    _seed(store, ids["running"], status="running", percent=45, stage="stage1")
    _seed(store, ids["queued"], status="queued", percent=0)
    _seed(store, ids["succeeded"], status="succeeded", percent=100, stage="render")
    untouched = {name: _snapshot(store.jobs_root, ids[name])
                 for name in ("queued", "succeeded")}

    assert runner.reconcile() == [ids["cancelling"], ids["running"]]
    assert runner.last_requeued == [ids["queued"]], "queued 只恢复入队"
    assert store.load(ids["cancelling"]).status == "cancelled"
    failed = store.load(ids["running"])
    assert failed.status == "failed" and failed.error["code"] == RUNNER_LOST_CODE
    assert failed.stage == "stage1" and failed.percent == 45
    for name in ("queued", "succeeded"):
        assert store.load(ids[name]).status == name
        assert _snapshot(store.jobs_root, ids[name]) == untouched[name]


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
    assert runner.last_requeued == [queued_id]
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
