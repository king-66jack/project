"""T-004 item 2: schema/layout, atomic persistence, idempotence and retry."""

from __future__ import annotations

import json
import os

from runner import SCHEMA_VERSION, Status
from runner.runner import STAGE_ORDER
from runner.store import JobStore, atomic_write_json
from runner.stages import STAGE_PLANS, _publish_file
from runner_helpers import create_job, synthetic_runner, stage_names


def test_atomic_job_and_publish_writes_use_same_directory_replace(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "jobs")
    state = create_job(store)
    replacements = []
    real_replace = os.replace

    def checked_replace(src, dst):
        src, dst = type(tmp_path)(src), type(tmp_path)(dst)
        assert src.parent == dst.parent
        assert ".tmp" in src.name
        assert src.is_file()
        replacements.append((src, dst))
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", checked_replace)
    state.status = Status.RUNNING.value
    atomic_write_json(store.paths(state.id).job_json, state.to_job_dict())
    src = tmp_path / "source.txt"
    dst = tmp_path / "published.txt"
    src.write_text("complete", encoding="utf-8")
    _publish_file(src, dst)
    assert len(replacements) == 2
    assert dst.read_text(encoding="utf-8") == "complete"
    assert not list(tmp_path.rglob("*.tmp"))


def test_job_schema_layout_and_completed_stage_reentry(tmp_path):
    runner, store, calls, order, _ = synthetic_runner(tmp_path)
    create_job(store)
    runner.start()
    try:
        runner.submit("job-a")
        runner._queue.join()
        paths = store.paths("job-a")
        assert all(path.is_dir() for path in (paths.input, paths.work, paths.output))
        data = json.loads(paths.job_json.read_text(encoding="utf-8"))
        assert set(data) == {"schema_version", "id", "status", "stage", "percent",
                             "failed_unit_count", "error", "voice_id", "artifacts"}
        assert data["schema_version"] == SCHEMA_VERSION == 1
        assert data["status"] == "succeeded"
        assert data["failed_unit_count"] == 0
        assert all(set(item) == {"kind", "path"} for item in data["artifacts"])
        assert len(calls) == len(STAGE_PLANS)
        before = dict(calls)
        state = store.load("job-a")
        state.status = Status.RUNNING.value
        store.save(state)
        runner._run_job("job-a")
        assert calls == before
        assert store.load("job-a").status == "succeeded"
    finally:
        runner.stop()


def test_retry_reruns_only_failed_stage(tmp_path, wait_until):
    runner, store, calls, order, _ = synthetic_runner(tmp_path, fail_once=("stage1",))
    create_job(store)
    runner.start()
    try:
        runner.submit("job-a")
        wait_until(lambda: store.load("job-a").status == "failed")
        failed = store.load("job-a")
        assert failed.error["code"] == "stage1_failed"
        assert stage_names(order, "job-a") == ["asr", "survey", "stage1"]
        runner.retry("job-a")
        wait_until(lambda: store.load("job-a").status == "succeeded")
        assert calls[("job-a", "asr")] == 1
        assert calls[("job-a", "survey")] == 1
        assert calls[("job-a", "stage1")] == 2
        assert stage_names(order, "job-a") == ["asr", "survey", "stage1", "stage1", "tts", "compress", "render"]
        stage_state = store.load_stage_state("job-a")
        assert set(stage_state["stages"]) == set(STAGE_ORDER)
    finally:
        runner.stop()


def test_retry_clears_previous_translate_failure_audit(tmp_path):
    """重跑前删掉上次的 translate/failure.json，避免 UI 读到陈旧失败详情。"""
    runner, store, _, _, _ = synthetic_runner(tmp_path)
    create_job(store)
    paths = store.paths("job-a")
    audit = paths.stage_dir("asr") / "refine" / "source" / "translate" / "failure.json"
    audit.parent.mkdir(parents=True, exist_ok=True)
    audit.write_text(json.dumps({"status": "failed", "error": {
        "code": "translation_failed", "message": "stale audit"}}), encoding="utf-8")
    # Everything else the rerun still needs must survive the cleanup.
    cache = audit.parent / "translation.json"
    cache.write_text('{"units": []}', encoding="utf-8")
    units = audit.parent / "units" / "unit_0001.json"
    units.parent.mkdir(parents=True, exist_ok=True)
    units.write_text('{"status": "ok"}', encoding="utf-8")
    gate_audit = paths.stage_dir("compress") / "subtitle_gate_failure.json"
    gate_audit.parent.mkdir(parents=True, exist_ok=True)
    gate_audit.write_text("{}\n", encoding="utf-8")
    stage_state = store.paths("job-a").stage_state
    stage_state.parent.mkdir(parents=True, exist_ok=True)
    stage_state.write_text('{"schema_version": 1, "stages": {}}', encoding="utf-8")
    state = store.load("job-a")
    state.status = Status.FAILED.value
    state.stage = "stage1"
    state.percent = 40
    state.error = {"code": "translation_failed",
                   "message": "old audit={0}".format(audit.resolve())}
    store.save(state)

    retried = runner.retry("job-a")

    assert retried.status == "queued"
    assert retried.stage is None and retried.percent == 0 and retried.error is None
    assert not audit.exists(), "旧的 translate/failure.json 未清除"
    assert runner.status("job-a").error is None
    assert cache.is_file() and units.is_file(), "翻译缓存不得被重跑清理"
    assert gate_audit.is_file(), "其他阶段审计文件不得被清理"
    assert stage_state.is_file()
    assert runner.pending() == 1


def test_retry_keeps_the_audit_when_there_is_nothing_to_clear(tmp_path):
    """没有历史 failure.json 时重跑照常成功（清理是幂等的）。"""
    runner, store, _, _, _ = synthetic_runner(tmp_path)
    create_job(store)
    state = store.load("job-a")
    state.status = Status.CANCELLED.value
    store.save(state)

    assert runner.retry("job-a").status == "queued"
    assert not (store.paths("job-a").stage_dir("asr") / "refine").exists()
    assert runner.pending() == 1


def test_zero_exit_with_half_finished_outputs_fails_without_artifacts(tmp_path, wait_until):
    runner, store, _, _, _ = synthetic_runner(tmp_path, omit_output="compress")
    create_job(store)
    paths = store.paths("job-a")
    (paths.runner_state_dir / "executor.marker").write_text(
        "stale executor marker\n", encoding="utf-8")
    runner.start()
    try:
        runner.submit("job-a")
        wait_until(lambda: store.load("job-a").status == "failed")
        state = store.load("job-a")
        assert state.stage == "compress"
        assert state.error["code"] == "compress_output_missing"
        assert state.artifacts == []
        assert "compress" not in store.load_stage_state("job-a")["stages"]
        assert not store.paths("job-a").output.joinpath("bilingual.srt").exists()
        assert not (paths.runner_state_dir / "executor.pid").exists(), "executor.pid 未清理"
        assert not (paths.runner_state_dir / "executor.marker").exists(), "executor.marker 未清理"
    finally:
        runner.stop()
