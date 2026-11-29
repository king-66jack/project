"""T-004 item 1: one worker, in-memory FIFO, serial child boundary."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import traceback
from pathlib import Path

import pytest

from runner import STAGE_ORDER
from runner_helpers import create_job, stage_names, synthetic_runner


def _fifo_snapshot(runner, store, calls, order):
    jobs = {}
    for job_id in ("job-a", "job-b"):
        try:
            state = store.load(job_id)
            jobs[job_id] = {
                "status": state.status,
                "stage": state.stage,
                "error": state.error,
            }
        except Exception as exc:
            jobs[job_id] = {"load_error": repr(exc)}

    frames = sys._current_frames()
    thread_stacks = {}
    for thread in threading.enumerate():
        frame = frames.get(thread.ident)
        name = "{0} (ident={1})".format(thread.name, thread.ident)
        thread_stacks[name] = (
            "".join(traceback.format_stack(frame))
            if frame is not None else "<no Python frame>\n"
        )

    return {
        "jobs": jobs,
        "runner": {
            "last_error": repr(runner.last_error),
            "pending": runner.pending(),
            "active_job_id": runner.active_job_id,
        },
        "calls": {
            "{0}/{1}".format(job_id, stage): count
            for (job_id, stage), count in sorted(list(calls.items()))
        },
        "order": [list(item) for item in list(order)],
        "thread_stacks": thread_stacks,
    }


def test_fifo_single_thread_and_one_active_stage(tmp_path, wait_until):
    runner, store, calls, order, managers = synthetic_runner(tmp_path)
    create_job(store, "job-a")
    create_job(store, "job-b")
    runner.submit("job-a")
    runner.submit("job-b")
    runner.start()

    def reject_failed_or_cancelled():
        stopped = []
        for job_id in ("job-a", "job-b"):
            state = store.load(job_id)
            if state.status in ("failed", "cancelled"):
                stopped.append({
                    "id": job_id,
                    "status": state.status,
                    "stage": state.stage,
                    "error": state.error,
                })
        if stopped:
            raise AssertionError("FIFO job failed or was cancelled:\n{0}".format(
                json.dumps(stopped, ensure_ascii=False, indent=2)
            ))

    def diagnostics():
        snapshot = _fifo_snapshot(runner, store, calls, order)
        report_path = tmp_path / "fifo-diagnostics.json"
        snapshot["tmp_path"] = str(tmp_path)
        snapshot["diagnostics_file"] = str(report_path)
        text = json.dumps(snapshot, ensure_ascii=False, indent=2, sort_keys=True)
        try:
            report_path.write_text(text + "\n", encoding="utf-8")
        except OSError as exc:
            snapshot["diagnostics_write_error"] = repr(exc)
            text = json.dumps(snapshot, ensure_ascii=False, indent=2, sort_keys=True)
        return "FIFO diagnostic snapshot: {0}\n{1}".format(report_path, text)

    try:
        wait_until(
            lambda: all(store.load(job).status == "succeeded" for job in ("job-a", "job-b")),
            check=reject_failed_or_cancelled,
            diagnostics=diagnostics,
        )
        assert runner.pending() == 0
        assert stage_names(order, "job-a") == list(STAGE_ORDER)
        assert stage_names(order, "job-b") == list(STAGE_ORDER)
        first_b = order.index(next(item for item in order if item[0] == "job-b"))
        assert all(item[0] == "job-a" for item in order[:first_b])
        assert all(manager.max_active == 1 for manager in managers)
        worker_threads = {thread.ident for thread in threading.enumerate() if thread.name == "pipeline-runner"}
        assert len(worker_threads) == 1
        assert len({ident for manager in managers for ident in manager.threads}) == 1
        assert len(calls) == 12
    finally:
        runner.stop()


def test_wait_until_reports_early_failure_with_diagnostics(wait_until):
    def reject_failed_job():
        raise AssertionError("job-a status=failed stage=asr error=stage_failed")

    with pytest.raises(AssertionError) as caught:
        wait_until(
            lambda: False,
            check=reject_failed_job,
            diagnostics=lambda: '{"job-a": {"status": "failed", "stage": "asr"}}',
        )

    assert "status=failed stage=asr error=stage_failed" in str(caught.value)
    assert caught.value.__notes__ == [
        'Diagnostics:\n{"job-a": {"status": "failed", "stage": "asr"}}'
    ]


def test_wait_until_timeout_includes_diagnostics(wait_until):
    with pytest.raises(pytest.fail.Exception) as caught:
        wait_until(lambda: False, timeout=0.01, diagnostics=lambda: "runner pending=2")

    message = str(caught.value)
    assert "condition did not become true within 0.01s" in message
    assert "Diagnostics:\nrunner pending=2" in message


def test_runner_import_has_no_model_dependency():
    code = (
        "import sys; sys.path.insert(0, 'server'); import runner; "
        "assert runner.imported_model_modules() == [], runner.imported_model_modules()"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(Path(__file__).resolve().parents[2]),
        env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
