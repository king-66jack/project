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
        assert set(data) == {"schema_version", "id", "status", "stage", "percent", "error", "voice_id", "artifacts"}
        assert data["schema_version"] == SCHEMA_VERSION == 1
        assert data["status"] == "succeeded"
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
