"""T-025 Runner acceptance using the frozen server-venv unittest contract."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parents[1]
SERVER_DIR = REPO_ROOT / "server"
for path in (str(SERVER_DIR), str(TESTS_DIR)):
    if path not in sys.path:
        sys.path.insert(0, path)

from runner import JobStore, ProcessResult, Runner, RunnerSettings, Stage
from runner.context import build_context
from runner.stages import STAGE_PLANS
from runner_helpers import SyntheticProcess, create_job, stage_names


class SubtitleGateFailureProcess(SyntheticProcess):
    """Real Runner state machine with a synthetic failed Compress child."""

    def run(self, argv, cwd, stdout_path, stderr_path, timeout=None, env_extra=None):
        job_id = self.cancel_flag.parent.parent.name
        state = self.store.load(job_id)
        ctx = build_context(self.settings, self.store.paths(job_id), state)
        script = Path(argv[1]).name
        plan = next(item for item in STAGE_PLANS
                    if Path(item.command(ctx)[1]).name == script)
        if plan.stage != Stage.COMPRESS:
            return super().run(argv, cwd, stdout_path, stderr_path, timeout, env_extra)

        self.order.append((job_id, Stage.COMPRESS.value))
        self.calls[(job_id, Stage.COMPRESS.value)] = 1
        base = ctx.paths.stage_dir("compress")
        base.mkdir(parents=True, exist_ok=True)
        audit_path = base / "subtitle_gate_failure.json"
        violations = [{
            "unit_id": "unit_0001", "sub_cue_index": 0, "language": "cue",
            "actual": 600, "limit": 800, "reason": "duration_too_short",
        }]
        audit_path.write_text(json.dumps({
            "schema_version": 1, "status": "failed", "stage": "compress",
            "error": {"code": "subtitle_gate_failed", "message": "synthetic gate failure"},
            "violations": violations,
        }, ensure_ascii=False), encoding="utf-8")
        # Even if a failed child leaves partial candidates, Runner must not
        # publish them.  Padding also proves its 600-byte stderr tail keeps the
        # final marker and absolute audit path.
        (base / "bilingual.srt").write_text("partial over-limit candidate\n", encoding="utf-8")
        (base / "final.wav").write_bytes(b"partial")
        stderr_path = Path(stderr_path)
        stderr_path.parent.mkdir(parents=True, exist_ok=True)
        stderr_path.write_text(
            "SUBTITLE_GATE_FAILED\n"
            + json.dumps(violations, ensure_ascii=False, separators=(",", ":"))
            + "\n" + "x" * 1200 + "\n"
            + "SUBTITLE_GATE_FAILED audit={0}\n".format(audit_path.resolve()),
            encoding="utf-8")
        return ProcessResult(argv=list(argv), returncode=1, pid=123)


class RunnerSubtitleGateFailureTests(unittest.TestCase):
    def setUp(self):
        root = TESTS_DIR / ".tmp" / "t025-runner"
        root.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix="case-", dir=root))
        settings = RunnerSettings.default(REPO_ROOT)
        settings.jobs_root = self.tmp / "jobs"
        self.store = JobStore(settings.jobs_root)
        calls, order, observations = {}, [], []

        def factory(cancel_flag):
            manager = SubtitleGateFailureProcess(
                self.store, settings, calls, order, observations)
            manager.cancel_flag = cancel_flag
            return manager

        self.runner = Runner(store=self.store, settings=settings, process_factory=factory)
        self.order = order

    def test_compress_gate_failure_is_failed_consistent_and_unpublished(self):
        create_job(self.store, "job-a")
        self.runner._run_job("job-a")

        state = self.store.load("job-a")
        paths = self.store.paths("job-a")
        job_data = json.loads(paths.job_json.read_text(encoding="utf-8"))
        events = self.store.events("job-a")
        final_payload = events[-1]["payload"]
        audit_path = paths.stage_dir("compress") / "subtitle_gate_failure.json"

        self.assertEqual(state.status, "failed")
        self.assertEqual(state.stage, "compress")
        self.assertEqual(state.error["code"], "compress_failed")
        self.assertIn("SUBTITLE_GATE_FAILED", state.error["message"])
        self.assertIn(str(audit_path.resolve()), state.error["message"])
        self.assertEqual(job_data, state.to_job_dict())
        self.assertEqual(job_data["status"], "failed")
        self.assertEqual(job_data["stage"], "compress")
        self.assertEqual(job_data["error"], state.error)
        self.assertEqual(job_data["artifacts"], [])
        self.assertEqual(final_payload, state.to_payload())
        self.assertEqual(final_payload["status"], "failed")
        self.assertEqual(final_payload["stage"], "compress")
        self.assertEqual(final_payload["error"], state.error)
        self.assertEqual(final_payload["artifacts"], [])
        self.assertEqual([event["seq"] for event in events],
                         list(range(1, len(events) + 1)))
        raw_last = json.loads(paths.events_jsonl.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(raw_last["payload"], final_payload)
        self.assertEqual(self.runner.artifacts("job-a"), {})
        self.assertEqual(stage_names(self.order, "job-a"),
                         ["asr", "survey", "stage1", "tts", "compress"])
        self.assertNotIn("render", stage_names(self.order, "job-a"))
        self.assertNotIn("compress", self.store.load_stage_state("job-a")["stages"])
        self.assertNotIn("render", self.store.load_stage_state("job-a")["stages"])

        self.assertTrue(audit_path.is_file())
        self.assertFalse(any(item["kind"] == "subtitle_gate_failure"
                             for item in state.artifacts))
        for name in ("bilingual.srt", "zh.srt", "final.wav", "dubbed.mp4"):
            self.assertFalse((paths.output / name).exists(), name)
        self.assertIsNone(self.runner.last_error)


if __name__ == "__main__":
    unittest.main()
