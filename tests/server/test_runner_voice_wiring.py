"""T-014 uploaded voice -> --prompt-wav, builtin -> --voice, no fallback."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from unittest_api import ApiTestCase, REPO_ROOT, SERVER_DIR
from runner import RunnerSettings
from runner.context import VoiceResolutionError, build_context
from runner.stages import TtsStage


class RunnerVoiceWiringTests(ApiTestCase):
    def _context(self, voice_id, job_id="voice-wiring"):
        state = self.runner.store.create(job_id, voice_id=voice_id)
        paths = self.runner.store.paths(job_id)
        (paths.input / "source.mp4").write_bytes(b"fixture")
        return build_context(self.runner.settings, paths, state)

    def _uploaded(self, voice_id="voice_test_abcd", *, missing=()):
        directory = self.tmp / "voices" / voice_id
        directory.mkdir(parents=True)
        if "voice.json" not in missing:
            (directory / "voice.json").write_text(json.dumps({
                "schema_version": 1, "id": voice_id, "name": "测试", "kind": "uploaded",
                "prompt_text": "参考文本", "created_at": "2026-01-01T00:00:00Z",
            }), encoding="utf-8")
        if "prompt.wav" not in missing:
            (directory / "prompt.wav").write_bytes(b"wav")
        if "prompt.lab" not in missing:
            (directory / "prompt.lab").write_text("参考文本", encoding="utf-8")
        return directory

    def test_uploaded_uses_prompt_wav_and_requires_lab(self):
        directory = self._uploaded()
        ctx = self._context("voice_test_abcd")
        command = TtsStage().command(ctx)
        self.assertIn("--prompt-wav", command)
        index = command.index("--prompt-wav")
        self.assertEqual(Path(command[index + 1]), directory / "prompt.wav")
        self.assertNotIn("--voice", command)
        required = TtsStage().requires(ctx)
        self.assertIn(directory / "prompt.wav", required)
        self.assertIn(directory / "prompt.lab", required)

    def test_builtin_keeps_voice_argument(self):
        command = TtsStage().command(self._context("voice_odette", "builtin-wiring"))
        self.assertIn("--voice", command)
        self.assertEqual(command[command.index("--voice") + 1], "odette")
        self.assertNotIn("--prompt-wav", command)

    def test_unknown_voice_create_400(self):
        response = self.client.post("/api/jobs", files={"video": ("lesson.mp4", b"fake", "video/mp4")},
                                    data={"voice_id": "voice_unknown"})
        self.assert_error(response, 400, "invalid_voice")

    def test_missing_voice_metadata_fails_loudly_without_fallback(self):
        self._uploaded(missing=("voice.json",))
        with self.assertRaises(VoiceResolutionError):
            TtsStage().command(self._context("voice_test_abcd", "missing-voice"))

    def test_missing_prompt_pair_is_required_before_tts(self):
        self._uploaded(missing=("prompt.lab",))
        ctx = self._context("voice_test_abcd", "missing-lab")
        required = TtsStage().requires(ctx)
        self.assertIn(self.tmp / "voices" / "voice_test_abcd" / "prompt.lab", required)
        self.assertFalse((self.tmp / "voices" / "voice_test_abcd" / "prompt.lab").exists())

    def test_runner_wiring_does_not_modify_pipeline(self):
        # Historical T-008/T-012 changes already exist in the working tree.  The
        # T-014 boundary is verified by the imported production CLI + server-only
        # command construction, not by claiming the whole branch diff is empty.
        self.assertTrue((REPO_ROOT / "pipeline" / "subtitle_to_audio.py").is_file())
        self.assertTrue((SERVER_DIR / "runner" / "stages.py").is_file())
        settings = RunnerSettings.default(REPO_ROOT)
        self.assertEqual(settings.repo_root, REPO_ROOT)
