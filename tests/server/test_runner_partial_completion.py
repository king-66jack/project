"""T-060/T-063/T-067: ``completed_partial`` terminal state and the ASR sub-band.

Scope (docs/tasks/T-063.md §验收 1 + docs/DESIGN.md §5.19/§7.2/§8.1):

* a *successful* stage whose stdout ends with ``translation_partial: failed=N``
  ends the job in the 7th terminal status ``completed_partial`` and publishes
  ``failed_unit_count`` into ``job.json``, ``events.jsonl`` and the payload;
* a stage without that line leaves the counter untouched, and a legacy
  ``job.json`` without the key reads ``0``;
* the percent of the ASR band is split into observable milestones
  (``2 -> 8/14/26/35 -> 39.5 -> 40``) instead of one frozen number;
* a stage log of a previous run is archived before the next run writes it, so a
  *stale* ``translation_failed:`` line can never re-classify the new run.

Everything is synthetic (no models, no real pipeline); fixtures stay under
``tests/server/.tmp`` through the local ``tmp_path`` fixture.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

from runner import JobStore, ProcessResult, Runner, RunnerSettings, Stage
from runner.context import build_context
from runner.models import TERMINAL_STATUSES
from runner.process import ProcessManager, archive_stage_log
from runner.runner import (
    ASR_MILESTONE_PERCENT,
    ASR_TRANSLATE_PERCENT,
    _translate_percent,
)
from runner.stages import STAGE_PLANS
from runner_helpers import SyntheticProcess, create_job, stage_names

REPO_ROOT = Path(__file__).resolve().parents[2]
PARTIAL_LINE = "translation_partial: failed={0}; failures={1}"
PARTIAL_LINE_WITHOUT_COUNT = "translation_partial: failures={0}"


class PartialProcess(SyntheticProcess):
    """Synthetic stage child that can emit the frozen ``translation_partial`` line."""

    def __init__(self, *args, partial=None, fail_stage=None, **kwargs):
        super().__init__(*args, fail_once=(fail_stage,) if fail_stage else (), **kwargs)
        # ``partial`` = (failed_units | None, failures-file suffix | None)
        self.partial = partial
        # Mirrors ProcessManager.run (T-067): a rerun never inherits the
        # previous attempt's log, so a stale ``translation_partial:`` line can
        # not be read back as the rerun's outcome.
        self.archive = True

    def run(self, argv, cwd, stdout_path, stderr_path, timeout=None, env_extra=None):
        archived = []
        if self.archive:
            # Mirrors ProcessManager.run: the previous run's logs never survive
            # into the current run (T-067).
            archived = [str(item) for item in
                        (archive_stage_log(stdout_path), archive_stage_log(stderr_path))
                        if item is not None]
        result = super().run(argv, cwd, stdout_path, stderr_path, timeout, env_extra)
        if self.partial is None or result.returncode != 0:
            return result
        job_id = self.cancel_flag.parent.parent.name
        ctx = _ctx(self.settings, self.store, job_id)
        plan = _plan_for(ctx, argv)
        if plan.stage != Stage.ASR:
            return result
        failed, suffix = self.partial
        failures = ctx.paths.stage_dir("asr") / "refine" / ctx.stem / "translate" / "failures.json"
        if suffix is not None:
            failures = failures.with_name(suffix)
        Path(stdout_path).parent.mkdir(parents=True, exist_ok=True)
        line = (PARTIAL_LINE.format(failed, failures) if failed is not None
                else PARTIAL_LINE_WITHOUT_COUNT.format(failures))
        with open(stdout_path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
        return ProcessResult(argv=result.argv, returncode=result.returncode,
                             pid=result.pid, archived_logs=archived)


def _plan_for(ctx, argv):
    return next(item for item in STAGE_PLANS
                if Path(item.command(ctx)[1]).name == Path(argv[1]).name)


def _ctx(settings, store, job_id="job-a"):
    return build_context(settings, store.paths(job_id), store.load(job_id))


def _runner(tmp_path, *, partial=None, fail_stage=None):
    settings = RunnerSettings.default(REPO_ROOT)
    settings.jobs_root = tmp_path / "jobs"
    store = JobStore(settings.jobs_root)
    order, calls = [], {}

    def factory(cancel_flag):
        manager = PartialProcess(store, settings, calls, order, [],
                                 partial=partial, fail_stage=fail_stage)
        manager.cancel_flag = cancel_flag
        return manager

    runner = Runner(store=store, settings=settings, process_factory=factory)
    return runner, store, settings, order


# ------------------------------------------------------ completed_partial ---


def test_partial_marker_ends_job_completed_partial_with_unit_count(tmp_path):
    runner, store, settings, order = _runner(tmp_path, partial=(3, None))
    create_job(store)

    runner._run_job("job-a")

    state = store.load("job-a")
    paths = store.paths("job-a")
    job_data = json.loads(paths.job_json.read_text(encoding="utf-8"))
    events = store.events("job-a")

    assert state.status == "completed_partial"
    assert state.status in TERMINAL_STATUSES, "completed_partial 必须是终态"
    assert state.error is None
    assert state.stage == "render"
    assert float(state.percent) == 100
    assert state.failed_unit_count == 3
    # The run is a success: every stage ran and all four artifacts are published.
    assert [stage for _job, stage in order] == [
        "asr", "survey", "stage1", "tts", "compress", "render"]
    assert [item["kind"] for item in state.artifacts] == [
        "video", "bilingual_srt", "zh_srt", "wav"]

    # job.json / SSE event / payload / list item are isomorphic on the field.
    assert job_data["status"] == "completed_partial"
    assert job_data["failed_unit_count"] == 3
    assert job_data == state.to_job_dict()
    assert events[-1]["payload"] == state.to_payload()
    assert events[-1]["payload"]["failed_unit_count"] == 3
    assert set(events[-1]["payload"]) == {
        "id", "status", "stage", "percent", "failed_unit_count", "error", "artifacts"}
    assert [item.failed_unit_count for item in store.list_states()] == [3]


def test_stage_without_partial_line_stays_succeeded_with_zero(tmp_path):
    runner, store, _settings, _order = _runner(tmp_path)
    create_job(store)

    runner._run_job("job-a")

    state = store.load("job-a")
    assert state.status == "succeeded"
    assert state.failed_unit_count == 0


def test_partial_count_falls_back_to_failures_json_without_a_number(tmp_path):
    """``translation_partial:`` 未带 ``failed=N`` 时以 failures.json 计数兜底。"""
    runner, store, _settings, _order = _runner(tmp_path, partial=(None, None))
    create_job(store)
    paths = store.paths("job-a")
    failures = paths.stage_dir("asr") / "refine" / "source" / "translate" / "failures.json"
    failures.parent.mkdir(parents=True, exist_ok=True)
    failures.write_text(json.dumps({
        "schema_version": 1, "status": "completed_partial", "video": "source.mp4",
        "failed_unit_count": 2,
        "units": [{"unit_id": "unit_0001", "status": "failed", "violations": [],
                   "retries": 1, "fallback_text": "a"}],
        "generated_at": "2026-12-06T00:00:00Z"}, ensure_ascii=False), encoding="utf-8")

    runner._run_job("job-a")

    state = store.load("job-a")
    assert state.failed_unit_count == 2
    assert state.status == "completed_partial"


# ---------------------------------------------- backwards compatibility ---


def test_legacy_job_json_without_count_reads_zero(tmp_path):
    runner, store, _settings, _order = _runner(tmp_path)
    state = create_job(store)
    paths = store.paths(state.id)
    legacy = state.to_job_dict()
    legacy.pop("failed_unit_count")
    paths.job_json.write_text(json.dumps(legacy), encoding="utf-8")

    loaded = store.load(state.id)
    assert loaded.failed_unit_count == 0
    assert loaded.to_payload()["failed_unit_count"] == 0
    assert loaded.to_job_dict()["failed_unit_count"] == 0
    # Garbage / negative values are clamped instead of failing the load.
    for raw, expected in ((7, 7), (-4, 0), ("x", 0), (True, 0), (None, 0), (3.9, 3)):
        broken = dict(legacy, failed_unit_count=raw)
        paths.job_json.write_text(json.dumps(broken), encoding="utf-8")
        assert store.load(state.id).failed_unit_count == expected, (raw, expected)


# ------------------------------------------------------------ retry reset ---


def test_retry_from_completed_partial_resets_count_stage_and_percent(tmp_path):
    runner, store, _settings, _order = _runner(tmp_path)
    state = create_job(store)
    paths = store.paths(state.id)
    translate = paths.stage_dir("asr") / "refine" / "source" / "translate"
    translate.mkdir(parents=True, exist_ok=True)
    (translate / "failures.json").write_text('{"units": []}', encoding="utf-8")
    (translate / "failure.json").write_text('{"status": "failed"}', encoding="utf-8")
    state.status = "completed_partial"
    state.stage = "render"
    state.percent = 100
    state.failed_unit_count = 5
    store.save(state)

    retried = runner.retry(state.id)

    assert retried.status == "queued"
    assert retried.stage is None
    assert retried.percent == 0
    assert retried.failed_unit_count == 0
    assert retried.error is None
    assert runner.pending() == 1
    persisted = json.loads(paths.job_json.read_text(encoding="utf-8"))
    assert persisted["failed_unit_count"] == 0
    assert persisted["status"] == "queued"
    assert not (translate / "failure.json").exists(), "旧 failure.json 必须被清除"
    assert (translate / "failures.json").is_file(), "failures.json 由下次翻译覆盖"


def test_retry_of_completed_partial_reenters_translate(tmp_path):
    """T-060/T-067：completed_partial 重跑必须真正重入 translate，不能 no-op。

    原缺陷：``retry`` 保留 ``stage_state`` 的 ``asr``/``stage1`` 条目，
    ``_stage_complete`` 判定 ASR 完成 → translate 不再执行；随后
    ``_apply_translation_partial_marker`` 从上一轮 asr 日志回读
    ``translation_partial: failed=N``，作业又落回 ``completed_partial``，
    一个单元都没重译。
    """
    settings = RunnerSettings.default(REPO_ROOT)
    settings.jobs_root = tmp_path / "jobs"
    store = JobStore(settings.jobs_root)
    order, calls, observations = [], {}, []
    partial = {"value": (2, None)}

    def factory(cancel_flag):
        manager = PartialProcess(store, settings, calls, order, observations,
                                 partial=partial["value"])
        manager.cancel_flag = cancel_flag
        return manager

    runner = Runner(store=store, settings=settings, process_factory=factory)
    create_job(store)

    runner._run_job("job-a")
    first = store.load("job-a")
    assert first.status == "completed_partial"
    assert first.failed_unit_count == 2
    stage_state = store.load_stage_state("job-a")
    assert {"asr", "stage1"} <= set(stage_state["stages"]), "首轮应已提交 asr/stage1"

    partial["value"] = None  # 重跑时所有单元通过（不再有 marker 行）
    retried = runner.retry("job-a")
    assert retried.status == "queued"
    assert retried.failed_unit_count == 0
    reset = store.load_stage_state("job-a")
    assert "asr" not in reset["stages"], "重跑必须让 asr（含 translate）重入"
    assert "stage1" not in reset["stages"], "重跑必须让 stage1（含 translate）重入"
    assert "survey" in reset["stages"], "其余已完成阶段仍跳过"
    assert "tts" in reset["stages"] and "render" in reset["stages"]

    runner._run_job("job-a")

    state = store.load("job-a")
    assert calls[("job-a", "asr")] == 2, "重跑必须真正执行 asr/translate"
    assert stage_names(order, "job-a") == [
        "asr", "survey", "stage1", "tts", "compress", "render", "asr", "stage1"]
    assert state.status == "succeeded", "上一轮日志的翻译行不得被回读"
    assert state.failed_unit_count == 0
    assert float(state.percent) == 100
    persisted = json.loads(store.paths("job-a").job_json.read_text(encoding="utf-8"))
    assert persisted["failed_unit_count"] == 0
    assert persisted["status"] == "succeeded"


def test_retry_without_failed_units_keeps_the_stage_state(tmp_path):
    """未发生单元失败（failed_unit_count==0）的重跑仍按 fingerprint 跳过阶段。"""
    runner, store, _settings, _order = _runner(tmp_path)
    state = create_job(store)
    paths = store.paths(state.id)
    state.status = "failed"
    state.error = {"code": "tts_failed", "message": "synthetic"}
    store.save(state)
    stage_state = {"schema_version": 1, "stages": {
        "asr": {"fingerprint": "asr-fp"}, "stage1": {"fingerprint": "stage1-fp"}}}
    paths.stage_state.write_text(json.dumps(stage_state), encoding="utf-8")

    runner.retry(state.id)

    kept = json.loads(paths.stage_state.read_text(encoding="utf-8"))
    assert kept["stages"] == stage_state["stages"], "无失败单元时不得清空阶段状态"


def test_retry_still_refuses_succeeded(tmp_path):
    runner, store, _settings, _order = _runner(tmp_path)
    state = create_job(store)
    state.status = "succeeded"
    store.save(state)
    with pytest.raises(Exception) as excinfo:
        runner.retry(state.id)
    assert "completed_partial" in str(excinfo.value)
    assert runner.pending() == 0


# ------------------------------------------------- ASR percent sub-band ---


def test_asr_band_is_split_into_monotonic_milestones(tmp_path):
    runner, store, settings, _order = _runner(tmp_path)
    create_job(store)
    ctx = _ctx(settings, store)
    base = ctx.paths.stage_dir("asr")

    plan = next(item for item in STAGE_PLANS if item.stage == Stage.ASR)
    assert (plan.start_percent, plan.end_percent) == (2, 40), "ASR 整段仍是冻结的 2 -> 40"
    ordered = [ASR_MILESTONE_PERCENT[key]
               for key in ("wav", "split", "transcript", "alignment")]
    assert ordered == [8.0, 14.0, 26.0, 35.0]
    assert ordered == sorted(ordered)
    assert all(2 <= value < 40 for value in ordered)
    assert runner._asr_sub_progress(ctx) is None, "没有任何里程碑时不清零也不前进"

    def touch(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n", encoding="utf-8")

    steps = [
        (base / "audio" / "{0}.wav".format(ctx.stem), 8.0),
        (base / "split" / ctx.stem / "vad_intervals.json", 14.0),
        (base / "transcript" / ctx.stem / "full.txt", 26.0),
        (base / "alignment" / ctx.stem / "full.json", 35.0),
    ]
    reached = []
    for path, expected in steps:
        touch(path)
        value = runner._asr_sub_progress(ctx)
        assert float(value) == expected, (path.name, value)
        reached.append(float(value))
    assert reached == sorted(reached) == [8.0, 14.0, 26.0, 35.0]


def test_translate_sub_phase_interpolates_inside_its_own_band(tmp_path):
    runner, store, settings, _order = _runner(tmp_path)
    create_job(store)
    ctx = _ctx(settings, store)
    translate = ctx.paths.stage_dir("asr") / "refine" / ctx.stem / "translate"
    (translate / "units").mkdir(parents=True, exist_ok=True)
    log_path = ctx.paths.log_path(Stage.ASR.value)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("translate: total=4\n", encoding="utf-8")
    (translate / "units.json").write_text(json.dumps(
        {"units": [{"unit_id": "unit_{0:04d}".format(index)} for index in range(4)]}),
        encoding="utf-8")

    low, high = ASR_TRANSLATE_PERCENT
    assert (low, high) == (35.0, 40.0)
    assert float(_translate_percent(translate, log_path)) == low, "0/4 单元时停在下界"

    for index in (1, 2, 3):
        (translate / "units" / "unit_{0:04d}.json".format(index)).write_text(
            "{}\n", encoding="utf-8")
        value = float(_translate_percent(translate, log_path))
        assert low < value < high, (index, value)
        assert float(runner._asr_sub_progress(ctx)) == value, "translate 值进入 ASR 采样"

    # T-060/T-067: ``failures.json`` is rewritten after *every* failed unit, so
    # it is audit data, not "the loop is over".  Treating its existence as the
    # end of the loop pinned the bar at ``high - 0.5`` from the first failure on
    # (39.5 卡死) -- the value must stay where the unit count put it.
    (translate / "failures.json").write_text('{"units": []}', encoding="utf-8")
    assert float(_translate_percent(translate, log_path)) == value
    assert float(runner._asr_sub_progress(ctx)) == value, "failures.json 不得提前收尾"

    (translate / "metrics.json").write_text("{}\n", encoding="utf-8")
    tail = float(_translate_percent(translate, log_path))
    assert tail == high - 0.5, "收尾值留给阶段自身的 end_percent"
    assert float(runner._asr_sub_progress(ctx)) == tail


def test_previous_run_translate_artifacts_are_not_progress_evidence(tmp_path):
    """T-067：上一轮留下的 units/metrics 不得把重跑的 translate percent 顶满。"""
    runner, store, settings, _order = _runner(tmp_path)
    create_job(store)
    ctx = _ctx(settings, store)
    translate = ctx.paths.stage_dir("asr") / "refine" / ctx.stem / "translate"
    (translate / "units").mkdir(parents=True, exist_ok=True)
    (translate / "units.json").write_text(json.dumps(
        {"units": [{"unit_id": "unit_{0:04d}".format(index)} for index in range(4)]}),
        encoding="utf-8")
    for index in range(4):
        (translate / "units" / "unit_{0:04d}.json".format(index)).write_text(
            "{}\n", encoding="utf-8")
    (translate / "metrics.json").write_text("{}\n", encoding="utf-8")
    log_path = ctx.paths.log_path(Stage.ASR.value)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("translate: total=4\n", encoding="utf-8")

    launched = time.time()
    aged = launched - 3600.0
    for path in translate.rglob("*.json"):
        os.utime(path, (aged, aged))

    low, high = ASR_TRANSLATE_PERCENT
    assert float(_translate_percent(translate, log_path, not_before=launched)) == low, (
        "上一轮的 4 个单元与 metrics.json 都不是本轮的进度证据")
    # 没有 not_before（无 run 上下文）时退回既有语义，便于单独调试缓存目录。
    assert float(_translate_percent(translate, log_path)) == high - 0.5

    (translate / "units" / "unit_0000.json").write_text("{}\n", encoding="utf-8")
    fresh = float(_translate_percent(translate, log_path, not_before=launched))
    assert low < fresh < high - 0.5, fresh

    (translate / "metrics.json").write_text("{}\n", encoding="utf-8")
    assert float(_translate_percent(translate, log_path, not_before=launched)) == high - 0.5


# --------------------------------------------------- archived stage logs ---


def test_process_manager_archives_previous_stage_log(tmp_path):
    """T-067：上一轮日志改名 ``<name>.log.N``，新文件只含本轮输出。"""
    stdout = tmp_path / "logs" / "asr.log"
    stderr = tmp_path / "logs" / "asr.stderr.log"
    stdout.parent.mkdir(parents=True, exist_ok=True)
    stdout.write_text(
        "translation_failed: stale run; audit=/old/failure.json\n", encoding="utf-8")
    stderr.write_text("old stderr line\n", encoding="utf-8")

    manager = ProcessManager(cancel_flag=None)
    result = manager.run(
        [sys.executable, "-c", "print('fresh run')"],
        cwd=tmp_path,
        stdout_path=stdout,
        stderr_path=stderr,
    )

    assert result.returncode == 0
    assert stdout.read_text(encoding="utf-8") == "fresh run\n"
    assert len(result.archived_logs) == 2, result.archived_logs
    stale = tmp_path / "logs" / "asr.log.1"
    assert stale.is_file()
    assert "translation_failed: stale run" in stale.read_text(encoding="utf-8")

    manager.run([sys.executable, "-c", "print('second run')"], cwd=tmp_path,
                stdout_path=stdout, stderr_path=stderr)
    assert stdout.read_text(encoding="utf-8") == "second run\n"
    assert (tmp_path / "logs" / "asr.log.1").is_file(), "归档编号不得被覆盖"
    assert (tmp_path / "logs" / "asr.log.2").read_text(encoding="utf-8") == "fresh run\n"


def test_archive_of_missing_or_empty_log_is_a_noop(tmp_path):
    path = tmp_path / "empty.log"
    assert archive_stage_log(tmp_path / "missing.log") is None
    path.write_text("", encoding="utf-8")
    assert archive_stage_log(path) is None
    assert path.is_file() and not list(tmp_path.glob("*.log.1"))


def test_stale_translation_marker_in_archived_log_is_not_reclassified(tmp_path):
    """归档后新 stderr 无 marker → 本轮按 ``asr_failed`` 判，不复读旧 marker。"""
    runner, store, settings, _order = _runner(tmp_path, fail_stage="asr")
    create_job(store)
    paths = store.paths("job-a")
    stale_err = paths.stage_err_log_path("asr")
    stale_err.parent.mkdir(parents=True, exist_ok=True)
    stale_err.write_text(
        "pipeline.semantic_units.TranslationError: translation_failed: "
        "stale previous run; audit={0}\n".format(paths.work / "old" / "failure.json"),
        encoding="utf-8")

    runner._run_job("job-a")

    state = store.load("job-a")
    assert state.status == "failed"
    assert state.stage == "asr"
    assert state.error["code"] == "asr_failed", state.error
    archived = stale_err.with_name("asr.stderr.log.1")
    assert archived.is_file(), "旧 stderr 必须被归档而不是被覆盖"
    assert "translation_failed:" in archived.read_text(encoding="utf-8")
