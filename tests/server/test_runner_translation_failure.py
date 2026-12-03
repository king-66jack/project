"""T-027 Runner failure acceptance, runnable with pytest or stdlib unittest."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import pytest

sys.dont_write_bytecode = True
TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parents[1]
SERVER_DIR = REPO_ROOT / "server"
ASR_PYTHON = REPO_ROOT / "server" / "asr" / ".venv" / "Scripts" / "python.exe"
for path in (str(SERVER_DIR), str(TESTS_DIR)):
    if path not in sys.path:
        sys.path.insert(0, path)

from runner import JobStore, ProcessResult, Runner, RunnerSettings, Stage
from runner.context import build_context
from runner.stages import STAGE_PLANS
from runner_helpers import SyntheticProcess, create_job, stage_names


class TranslationMarkerProcess(SyntheticProcess):
    def __init__(self, *args, marker_mode="valid", **kwargs):
        super().__init__(*args, **kwargs)
        self.marker_mode = marker_mode

    def run(self, argv, cwd, stdout_path, stderr_path, timeout=None, env_extra=None):
        if self.marker_mode == "success":
            return super().run(argv, cwd, stdout_path, stderr_path, timeout, env_extra)
        job_id = self.cancel_flag.parent.parent.name
        state = self.store.load(job_id)
        ctx = build_context(self.settings, self.store.paths(job_id), state)
        script = Path(argv[1]).name
        plan = next(item for item in STAGE_PLANS
                    if Path(item.command(ctx)[1]).name == script)
        if plan.stage != Stage.ASR:
            return super().run(argv, cwd, stdout_path, stderr_path, timeout, env_extra)
        self.order.append((job_id, Stage.ASR.value))
        self.calls[(job_id, Stage.ASR.value)] = 1
        audit = ctx.paths.stage_dir("asr") / "refine" / ctx.stem / "translate" / "failure.json"
        audit.parent.mkdir(parents=True, exist_ok=True)
        audit.write_text(json.dumps({
            "schema_version": 2, "status": "failed",
            "error": {"code": "translation_failed", "audit_path": str(audit.resolve())},
            "word_span_convention": "half_open",
            "source_coverage": {"complete": True, "continuous": True, "non_overlapping": True},
            "units": [{"unit_id": "unit_0001", "word_span": [0, 2],
                       "source_cue_ids": [0], "en_text": "A complete source unit"}],
            "raw_output": ['{"translations":[]}'],
            "violations": [{"unit_id": "unit_0001", "check": "unit_id_set", "level": "error"}],
            "retries": 2, "bilingual_published": False,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        candidate = ctx.paths.stage_dir("asr") / "subtitle" / f"{ctx.stem}.srt"
        candidate.parent.mkdir(parents=True, exist_ok=True)
        candidate.write_text("partial failed-stage candidate\n", encoding="utf-8")
        stderr_path = Path(stderr_path)
        stderr_path.parent.mkdir(parents=True, exist_ok=True)
        if self.marker_mode == "valid":
            marker = f"translation_failed: synthetic missing unit; audit={audit.resolve()}\n"
        elif self.marker_mode == "production_traceback":
            marker = ("Traceback (most recent call last):\n"
                      "  File \"pipeline/asr/pipeline/translate.py\", line 198\n"
                      "    raise TranslationError\n"
                      "pipeline.semantic_units.TranslationError: translation_failed: "
                      f"synthetic missing unit; audit={audit.resolve()}\n")
        elif self.marker_mode == "no_audit":
            marker = "translation_failed: synthetic missing unit\n"
        elif self.marker_mode == "log_prefixed":
            marker = ("INFO pipeline.semantic_units.TranslationError: translation_failed: "
                      f"synthetic missing unit; audit={audit.resolve()}\n")
        elif self.marker_mode == "embedded_log":
            marker = ("worker output: pipeline.semantic_units.TranslationError: "
                      f"translation_failed: synthetic missing unit; audit={audit.resolve()}\n")
        elif self.marker_mode == "systemic":
            # T-059/T-060: the systemic threshold keeps the frozen stage1 failure
            # state, only ``error.code`` differs from ``translation_failed``.
            marker = ("pipeline.semantic_units.TranslationError: translation_systemic: "
                      "5 consecutive unit failures; failures={0}\n".format(audit.resolve()))
        else:
            marker = ("pipeline.semantic_units.TranslationError: translation_error: "
                      f"synthetic missing unit; audit={audit.resolve()}\n")
        stderr_path.write_text("x" * 800 + "\n" + marker, encoding="utf-8")
        return ProcessResult(argv=list(argv), returncode=1, pid=123)


class RunnerTranslationFailureTests(unittest.TestCase):
    def setUp(self):
        root = TESTS_DIR / ".tmp" / "t027-runner"
        root.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix="case-", dir=root))
        settings = RunnerSettings.default(REPO_ROOT)
        settings.jobs_root = self.tmp / "jobs"
        self.store = JobStore(settings.jobs_root)
        self.order = []
        self.marker_mode = "valid"

        def factory(cancel_flag):
            manager = TranslationMarkerProcess(
                self.store, settings, {}, self.order, [],
                marker_mode=self.marker_mode)
            manager.cancel_flag = cancel_flag
            return manager

        self.runner = Runner(store=self.store, settings=settings, process_factory=factory)

    def test_translation_failure_is_stage1_traceable_consistent_and_unpublished(self):
        create_job(self.store, "job-a")
        paths = self.store.paths("job-a")
        state = self.store.load("job-a")
        state.artifacts = [{"kind": "bilingual_srt", "path": str(paths.output / "stale.srt")}]
        self.store.save(state)
        self.runner._run_job("job-a")

        state = self.store.load("job-a")
        job_data = json.loads(paths.job_json.read_text(encoding="utf-8"))
        events = self.store.events("job-a")
        final_payload = events[-1]["payload"]
        audit_path = paths.stage_dir("asr") / "refine" / "source" / "translate" / "failure.json"
        self.assertEqual(state.status, "failed")
        self.assertEqual(state.stage, "stage1")
        self.assertEqual(state.error["code"], "translation_failed")
        self.assertIn(str(audit_path.resolve()), state.error["message"])
        self.assertEqual(job_data, state.to_job_dict())
        self.assertEqual(job_data["status"], "failed")
        self.assertEqual(job_data["stage"], "stage1")
        self.assertEqual(job_data["error"], state.error)
        self.assertEqual(job_data["artifacts"], [])
        self.assertEqual(final_payload, state.to_payload())
        self.assertEqual(final_payload["status"], "failed")
        self.assertEqual(final_payload["stage"], "stage1")
        self.assertEqual(final_payload["error"], state.error)
        self.assertEqual(final_payload["artifacts"], [])
        self.assertEqual([event["seq"] for event in events], list(range(1, len(events) + 1)))
        raw_last = json.loads(paths.events_jsonl.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(raw_last["payload"], final_payload)
        self.assertEqual(self.runner.artifacts("job-a"), {})
        self.assertEqual(stage_names(self.order, "job-a"), ["asr"])
        for stage in ("tts", "compress", "render"):
            self.assertNotIn(stage, stage_names(self.order, "job-a"))
            self.assertFalse(paths.stage_dir(stage).exists(), stage)
        self.assertEqual(self.store.load_stage_state("job-a")["stages"], {})
        for name in ("bilingual.srt", "zh.srt", "final.wav", "dubbed.mp4"):
            self.assertFalse((paths.output / name).exists(), name)
        audit = json.loads(audit_path.read_text(encoding="utf-8"))
        self.assertEqual(audit["error"]["code"], "translation_failed")
        self.assertTrue(audit["source_coverage"]["complete"])
        self.assertEqual(audit["units"][0]["unit_id"], "unit_0001")
        self.assertEqual(audit["retries"], 2)
        self.assertIsNone(self.runner.last_error)

    def test_production_traceback_marker_maps_to_stage1(self):
        self.marker_mode = "production_traceback"
        create_job(self.store, "job-production-traceback")
        self.runner._run_job("job-production-traceback")
        state = self.store.load("job-production-traceback")
        self.assertEqual(state.status, "failed")
        self.assertEqual(state.stage, "stage1")
        self.assertEqual(state.error["code"], "translation_failed")
        self.assertIn("pipeline.semantic_units.TranslationError: translation_failed:",
                      state.error["message"])
        self.assertEqual(stage_names(self.order, "job-production-traceback"), ["asr"])
        self.assertEqual(state.artifacts, [])

    def test_marker_without_audit_or_broad_log_lines_is_not_misclassified(self):
        for mode in ("no_audit", "log_prefixed", "embedded_log", "wrong_code"):
            with self.subTest(mode=mode):
                job_id = f"job-{mode}"
                create_job(self.store, job_id)
                self.marker_mode = mode
                self.runner._run_job(job_id)
                state = self.store.load(job_id)
                self.assertEqual(state.status, "failed")
                self.assertEqual(state.stage, "asr")
                self.assertEqual(state.error["code"], "asr_failed")
                self.assertEqual(stage_names(self.order, job_id), ["asr"])
                self.assertEqual(state.artifacts, [])

    def test_systemic_marker_maps_to_stage1_with_its_own_code(self):
        """T-063：``translation_systemic:`` marker → failed/stage1/translation_systemic。"""
        self.marker_mode = "systemic"
        create_job(self.store, "job-systemic")
        paths = self.store.paths("job-systemic")
        self.runner._run_job("job-systemic")

        state = self.store.load("job-systemic")
        job_data = json.loads(paths.job_json.read_text(encoding="utf-8"))
        audit_path = (paths.stage_dir("asr") / "refine" / "source" / "translate"
                      / "failure.json")
        self.assertEqual(state.status, "failed")
        self.assertEqual(state.stage, "stage1")
        self.assertEqual(state.error["code"], "translation_systemic")
        self.assertIn(str(audit_path.resolve()), state.error["message"])
        self.assertIn("5 consecutive unit failures", state.error["message"])
        self.assertEqual(job_data, state.to_job_dict())
        self.assertEqual(state.artifacts, [])
        self.assertEqual(self.store.events("job-systemic")[-1]["payload"],
                         state.to_payload())
        self.assertEqual(stage_names(self.order, "job-systemic"), ["asr"])
        for stage in ("tts", "compress", "render"):
            self.assertNotIn(stage, stage_names(self.order, "job-systemic"))
            self.assertFalse(paths.stage_dir(stage).exists(), stage)
        # The count field is not a partial success: a failed job keeps 0.
        self.assertEqual(state.failed_unit_count, 0)

    def test_success_path_stage_order_is_unchanged(self):
        self.marker_mode = "success"
        create_job(self.store, "job-ok")
        self.runner._run_job("job-ok")
        state = self.store.load("job-ok")
        self.assertEqual(state.status, "succeeded")
        self.assertEqual(stage_names(self.order, "job-ok"),
                         ["asr", "survey", "stage1", "tts", "compress", "render"])
        self.assertEqual(state.percent, 100)
        self.assertEqual([item["kind"] for item in state.artifacts],
                         ["video", "bilingual_srt", "zh_srt", "wav"])


ACTUAL_INFERENCE_CHILD = r'''
import sys
from pathlib import Path
sys.dont_write_bytecode = True
work = Path(sys.argv[1])
video = sys.argv[2]
import inference
from pipeline import translate

for name, value in {
    "RESOURCE_DIR": work, "VIDEO_DIR": work / "video", "AUDIO_DIR": work / "audio",
    "SPLIT_DIR": work / "split", "TRANSCRIPT_DIR": work / "transcript",
    "ALIGNMENT_DIR": work / "alignment", "SUBTITLE_DIR": work / "subtitle",
    "REFINE_DIR": work / "refine",
}.items():
    setattr(inference, name, value)

cfg = inference.load_config()
inference.get_video_files = lambda path: []
inference.extract_wav_from_video = lambda files: []
inference.split_wav = lambda files: []
inference.load_asr_model = lambda path: (object(), object())
inference.transcribe_chunks = lambda *args, **kwargs: {}
inference.load_aligner_model = lambda path: (object(), object())
inference.align_chunks = lambda *args, **kwargs: {video: work / "alignment" / video / "full.json"}
inference.torch.cuda.is_available = lambda: False
for module in (inference.mapping, inference.nlp_a, inference.nlp_b,
               inference.arbitrate, inference.split):
    module.process_video = lambda *args, **kwargs: None

class MissingUnitClient:
    calls = 0
    retries = 0
    def chat_json(self, prompt, schema, *, num_predict=None):
        self.calls += 1
        return {"translations": []}, '{"translations":[]}'

original_process = translate.process_video
def fail_translation(video_name):
    return original_process(
        video_name, cfg=cfg, refine_dir=work / "refine",
        subtitle_dir=work / "subtitle", client=MissingUnitClient(), unload=False)
translate.process_video = fail_translation
translate.unload_model = lambda *args, **kwargs: None
inference.load_config = lambda *args, **kwargs: {"pipeline": {"use_legacy_grouping": False}}
inference.main()
'''


class ActualInferenceTranslationProcess:
    def __init__(self, store, settings, order, cancel_flag):
        self.store, self.settings, self.order, self.cancel_flag = store, settings, order, cancel_flag

    def run(self, argv, cwd, stdout_path, stderr_path, timeout=None, env_extra=None):
        job_id = self.cancel_flag.parent.parent.name
        state = self.store.load(job_id)
        ctx = build_context(self.settings, self.store.paths(job_id), state)
        self.order.append((job_id, "asr"))
        refine = ctx.paths.stage_dir("asr") / "refine" / ctx.stem
        subtitle = ctx.paths.stage_dir("asr") / "subtitle"
        refine.mkdir(parents=True, exist_ok=True)
        subtitle.mkdir(parents=True, exist_ok=True)
        cues = [
            {"cue_id": 0, "sentence_id": 0, "word_span": [0, 4],
             "start": 0.0, "end": 4.0,
             "en_lines": ["A client sends", "a request"], "zh_lines": []},
            {"cue_id": 1, "sentence_id": 0, "word_span": [5, 7],
             "start": 4.0, "end": 8.0,
             "en_lines": ["to the server"], "zh_lines": []},
        ]
        (refine / "cues.json").write_text(json.dumps(cues), encoding="utf-8")
        (subtitle / f"{ctx.stem}.en.srt").write_text(
            "1\n00:00:00,000 --> 00:00:04,000\nA client sends\na request\n\n"
            "2\n00:00:04,000 --> 00:00:08,000\nto the server\n\n", encoding="utf-8")
        env = dict(os.environ)
        env["PYTHONPATH"] = str(REPO_ROOT / "pipeline" / "asr")
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["NO_PROXY"] = env["no_proxy"] = "localhost,127.0.0.1"
        result = subprocess.run(
            [str(ASR_PYTHON), "-c", ACTUAL_INFERENCE_CHILD,
             str(ctx.paths.stage_dir("asr")), ctx.stem],
            cwd=str(REPO_ROOT), env=env, capture_output=True, timeout=180,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        Path(stdout_path).write_bytes(result.stdout)
        Path(stderr_path).write_bytes(result.stderr)
        return ProcessResult(argv=list(argv), returncode=result.returncode, pid=os.getpid())


class ActualInferenceTranslationFailureTests(unittest.TestCase):
    @pytest.mark.replay
    def test_real_inference_translation_failure_emits_marker_and_maps_to_stage1(self):
        root = TESTS_DIR / ".tmp" / "t027-runner" / "actual-inference"
        root.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(prefix="case-", dir=root))
        settings = RunnerSettings.default(REPO_ROOT)
        settings.jobs_root = tmp / "jobs"
        store = JobStore(settings.jobs_root)
        order = []

        def factory(cancel_flag):
            return ActualInferenceTranslationProcess(store, settings, order, cancel_flag)

        runner = Runner(store=store, settings=settings, process_factory=factory)
        create_job(store, "job-real-inference")
        runner._run_job("job-real-inference")
        paths = store.paths("job-real-inference")
        state = store.load("job-real-inference")
        stderr = paths.stage_err_log_path("asr").read_text(encoding="utf-8", errors="replace")
        audit_path = paths.stage_dir("asr") / "refine" / "source" / "translate" / "failure.json"
        self.assertTrue(audit_path.is_file(), stderr)
        audit = json.loads(audit_path.read_text(encoding="utf-8"))
        self.assertEqual(audit["error"]["code"], "translation_failed")
        self.assertEqual(audit["units"][0]["source_cue_ids"], [0, 1])
        self.assertEqual(audit["violations"][0]["check"], "unit_id_set")
        with self.subTest("production traceback stderr marker"):
            self.assertTrue(any(
                line.startswith("pipeline.semantic_units.TranslationError: translation_failed:")
                and f"audit={audit_path.resolve()}" in line
                for line in stderr.splitlines()), stderr)
        with self.subTest("Runner classification and persistence"):
            self.assertEqual(state.status, "failed")
            self.assertEqual(state.stage, "stage1")
            self.assertEqual(state.error["code"], "translation_failed")
            self.assertIn(str(audit_path.resolve()), state.error["message"])
            job_data = json.loads(paths.job_json.read_text(encoding="utf-8"))
            self.assertEqual(job_data, state.to_job_dict())
            self.assertEqual(store.events("job-real-inference")[-1]["payload"], state.to_payload())
            self.assertEqual(job_data["artifacts"], [])
        self.assertEqual(stage_names(order, "job-real-inference"), ["asr"])
        for stage in ("tts", "compress", "render"):
            self.assertNotIn(stage, stage_names(order, "job-real-inference"))
            self.assertFalse(paths.stage_dir(stage).exists(), stage)
        for name in ("bilingual.srt", "zh.srt", "final.wav", "dubbed.mp4"):
            self.assertFalse((paths.output / name).exists(), name)
        self.assertIsNone(runner.last_error)


if __name__ == "__main__":
    unittest.main()
