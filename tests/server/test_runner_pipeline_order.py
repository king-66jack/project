"""T-004 item 3: frozen ASR/survey/stage1/TTS/compress/render command graph."""

from __future__ import annotations

from pathlib import Path

from runner import RunnerSettings, Stage, STAGE_ORDER, STAGE_PLANS, JobState
from runner.context import build_context
from runner_helpers import REPO_ROOT, create_job, synthetic_runner


def test_stage_enum_and_commands_follow_audio_led_contract(tmp_path):
    runner, store, _, _, _ = synthetic_runner(tmp_path)
    create_job(store)
    state = store.load("job-a")
    ctx = build_context(runner.settings, store.paths(state.id), state)
    assert STAGE_ORDER == ("asr", "survey", "stage1", "tts", "compress", "render")
    assert Stage.COMPRESS.value == "compress"
    commands = {plan.stage.value: plan.command(ctx) for plan in STAGE_PLANS}
    tts = commands["tts"]
    assert Path(tts[1]).name == "subtitle_to_audio.py"
    assert "smart_dub.py" not in " ".join(tts)
    assert Path(commands["compress"][1]).name == "stage3_compress.py"
    render = commands["render"]
    assert Path(render[1]).name == "stage4_render.py"
    assert "compressed_silent.mp4" in " ".join(render)
    assert "final.wav" in " ".join(render)
    assert "bilingual.srt" in " ".join(render)
    assert "apad" not in " ".join(render)
    assert "-shortest" not in " ".join(render)
    assert Path(commands["tts"][0]) == runner.settings.tts_python
    assert Path(commands["asr"][0]) == runner.settings.asr_python
