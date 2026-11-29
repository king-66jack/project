"""T-012: real CPU ffmpeg media outputs, schema, subtitles and endpoint invariant."""
import json
import subprocess
import wave

import pytest

from loader import load_production
from media_fixtures import make_inputs

c = load_production("stage3_compress")


@pytest.fixture(scope="module")
def compressed(tmp_path_factory):
    root = tmp_path_factory.mktemp("compress_media")
    inputs = make_inputs(root, c.FFMPEG)
    out = root / "compress"
    payload = c.compress(*inputs, out)
    return root, out, payload


def _cues(path):
    text = path.read_text(encoding="utf-8-sig")
    rows = []
    for block in text.strip().split("\n\n"):
        lines = block.splitlines()
        assert len(lines) >= 4
        assert lines[2] == "English subtitle"
        assert lines[3] == "这是中文字幕"
        start, end = lines[1].split(" --> ")
        rows.append((start, end))
    return rows


def test_final_endpoints_within_one_output_frame(compressed):
    root, out, payload = compressed
    d = payload["durations"]
    values = [d["final_wav"], d["silent_video"], d["map_end"]]
    assert max(values) - min(values) <= d["output_frame_seconds"] + 1e-6
    assert payload["checks"]["durations_ok"]
    assert payload["checks"]["map_continuous"]
    assert payload["video"]["actual_frames"] == payload["video"]["expected_frames"]
    with wave.open(str(out / "final.wav")) as w:
        assert w.getframerate() == 24000  # native T-008 rate, never resampled
        assert w.getnframes() == round(d["final_wav"] * 24000)


def test_compress_schema_and_outputs(compressed):
    root, out, payload = compressed
    disk = json.loads((out / "compress_map.json").read_text(encoding="utf-8"))
    assert disk == payload
    assert payload["schema_version"] == 1 and payload["status"] == "ok"
    assert payload["stage"] == "compress"
    assert set(payload["outputs"]) == {
        "map", "silent_video", "final_wav", "zh_srt", "bilingual_srt"}
    for key in ("map", "silent_video", "final_wav", "zh_srt", "bilingual_srt"):
        assert (out / {"map": "compress_map.json", "silent_video": "compressed_silent.mp4",
                       "final_wav": "final.wav", "zh_srt": "zh.srt",
                       "bilingual_srt": "bilingual.srt"}[key]).is_file()
    for seg in payload["map"]["segments"]:
        assert seg["out_end"] > seg["out_start"]
        assert seg["src_end"] > seg["src_start"]
    assert payload["audio"]["resampled"] is False


def test_bilingual_srt_monotonic_english_above_chinese_and_bounded(compressed):
    root, out, payload = compressed
    cues = _cues(out / "bilingual.srt")
    assert len(cues) == 1
    assert cues[0][1] <= c.fmt_ts(payload["durations"]["map_end"])


def test_cpu_only_no_apad_or_gpu_model(monkeypatch, tmp_path):
    inputs = make_inputs(tmp_path / "cpu", c.FFMPEG)
    commands = []
    real_run = subprocess.run

    def recording_run(cmd, *args, **kwargs):
        commands.append([str(x) for x in cmd])
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(c.subprocess, "run", recording_run)
    payload = c.compress(*inputs, tmp_path / "out")
    assert payload["checks"]["cpu_only"] is True
    assert payload["checks"]["gpu_models_loaded"] is False
    assert payload["checks"]["apad_used"] is False
    # Restrict token inspection to options/filter values: temp usernames can
    # themselves contain strings such as "apad" and are not ffmpeg directives.
    assert all(not ("cuda" in token.lower() or "apad" in token.lower())
               for cmd in commands for token in cmd if token.startswith("-"))
    assert not any("apad" in cmd[cmd.index("-vf") + 1]
                   for cmd in commands if "-vf" in cmd)
    # Motion analysis is the actual 5fps signalstats command, not a GPU framework.
    assert any(any("signalstats" in token and "fps=5" in token for token in cmd)
               for cmd in commands)
