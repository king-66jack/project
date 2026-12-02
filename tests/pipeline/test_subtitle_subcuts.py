"""T-007/T-012 regression: display-only bilingual subtitle sub-cue splitting.

These tests exercise the production DP splitter and independently prove that the
new display granularity cannot change audio, the compression timeline, or media
endpoints.  All generated evidence stays below tests/.
"""
import hashlib
import json
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest

from loader import load_production

ROOT = Path(__file__).resolve().parents[2]
c = load_production("stage3_compress")
r = load_production("stage4_render")

# Historic real-job artifact (2026-11-28 T-007 run) used only as the "before"
# evidence frame.  It was removed by the 12-01 artifact prune, so the forensic
# replay below is skipped when it is missing instead of failing on ffmpeg.
OLD_JOB_VIDEO = (ROOT / "tests" / ".real_t007" / "20261128T040800-25c25212" /
                 "jobs" / "20261128120801-edf8773f" / "output" / "dubbed.mp4")

LONG_EN = (
    "This is a deliberately long semantic unit for subtitle acceptance. "
    "It contains several complete sentences and enough words to require "
    "multiple paired bilingual cues without changing the audio timeline. "
    "The final sentence checks that ASCII words remain intact."
)
LONG_ZH = (
    "这是一个用于字幕验收的故意很长的语义单元。"
    "它包含多个完整句子并且需要拆成多条英中成对字幕。"
    "最后一句用于检查英文单词不会被拆开。"
)


def _row(*, start=1.0, end=13.0, natural_start=0.0, natural_end=12.0,
         text_en=LONG_EN, text_zh=LONG_ZH, unit_id="unit_0001"):
    return {
        "start": start,
        "end": end,
        "out_start": start,
        "out_end": end,
        "natural_start": natural_start,
        "natural_end": natural_end,
        "unit_id": unit_id,
        "text_en": text_en,
        "text_zh": text_zh,
        "unit": {"text_en": text_en, "text_zh": text_zh},
    }


def _assert_readable(cues):
    assert cues
    for cue in cues:
        en_lines = cue["text_en"].splitlines()
        zh_lines = cue["text_zh"].splitlines()
        assert en_lines and zh_lines, "every sub-cue must remain bilingual"
        assert len(en_lines) <= c.SUB_MAX_LINES
        assert len(zh_lines) <= c.SUB_MAX_LINES
        assert max(map(len, en_lines)) <= c.SUB_EN_LINE_CHARS
        assert max(map(len, zh_lines)) <= c.SUB_ZH_LINE_CHARS
        assert cue["end"] > cue["start"]
        assert cue["end"] - cue["start"] >= c.SUB_MIN_CUE_SECONDS - 0.001


def _assert_contiguous_span(cues, start, end):
    assert cues[0]["start"] == pytest.approx(start, abs=0.0011)
    assert cues[-1]["end"] == pytest.approx(end, abs=0.0011)
    assert (cues[-1]["end"] - cues[0]["start"]) == pytest.approx(end - start, abs=0.0011)
    for left, right in zip(cues, cues[1:]):
        assert left["end"] == pytest.approx(right["start"], abs=0.0011)
        assert left["end"] <= right["start"] + 0.0011
        assert left["unit_id"] == right["unit_id"]


def test_long_unit_becomes_paired_readable_contiguous_subcues():
    cues, audit = c.finalize_subtitles([_row()], final_duration=15.0, fps=25)

    assert len(cues) > 1
    _assert_readable(cues)
    _assert_contiguous_span(cues, 1.0, 13.0)
    assert {cue["unit_id"] for cue in cues} == {"unit_0001"}
    assert audit["count"] == len(cues)
    assert audit["unit_count"] == 1
    assert audit["sub_cues_added"] == len(cues) - 1
    assert audit["unit_spans_preserved"] is True
    assert audit["monotonic"] is True
    assert audit["all_ends_le_next_start"] is True
    assert audit["split_units"][0]["sub_cues"] == len(cues)
    assert audit["readability"]["over_limit_cues"] == []

    # Splitting may add whitespace/newlines, but may not drop or rewrite words.
    assert " ".join(cue["text_en"].replace("\n", " ") for cue in cues) == LONG_EN
    assert "".join(cue["text_zh"].replace("\n", "") for cue in cues) == LONG_ZH


@pytest.mark.parametrize(
    "row",
    [
        _row(start=0, end=10, text_en="Short", text_zh="短句"),
        _row(start=0, end=10, text_en="One readable sentence.", text_zh="这是一个可读的单句。"),
    ],
    ids=["short", "single-readable-sentence"],
)
def test_documented_boundaries_do_not_split(row):
    cues = c.split_cue_entry(row, 25)
    assert len(cues) == 1
    assert cues[0]["start"] == row["out_start"]
    assert cues[0]["end"] == row["out_end"]


def test_extreme_short_unit_fails_instead_of_publishing_over_limit():
    with pytest.raises(c.CompressError) as caught:
        c.finalize_subtitles(
            [_row(start=0, end=0.4, natural_start=0, natural_end=0.4)],
            final_duration=0.4,
            fps=25,
        )
    assert caught.value.code == "subtitle_gate_failed"
    assert any(v["reason"] == "unit_span_below_min_duration"
               for v in caught.value.violations)


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _write_long_inputs(root):
    root.mkdir(parents=True, exist_ok=True)
    video = root / "source.mp4"
    audio = root / "natural.wav"
    manifest = root / "unit_manifest.json"
    vad = root / "vad_intervals.json"
    subprocess.run([
        c.FFMPEG, "-y", "-v", "error", "-f", "lavfi", "-i",
        "testsrc2=size=320x180:rate=25:duration=13",
        "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video),
    ], check=True, capture_output=True)
    sample_rate = 24000
    t = np.arange(12 * sample_rate) / sample_rate
    pcm = (0.2 * np.sin(2 * np.pi * 440 * t) * 32767).astype("<i2")
    with wave.open(str(audio), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm.tobytes())
    manifest.write_text(json.dumps({
        "schema_version": 1,
        "natural_duration": 12.0,
        "units": [{
            "unit_id": "unit_0001", "unit_index": 1,
            "source_start": 0.0, "source_end": 13.0,
            "natural_start": 0.0, "natural_end": 12.0,
            "natural_duration": 12.0,
            "text_en": LONG_EN, "text_zh": LONG_ZH,
        }],
    }, ensure_ascii=False), encoding="utf-8")
    vad.write_text(json.dumps({
        "schema_version": 1,
        "source": {"method": "silero_vad", "duration_seconds": 13.0,
                   "speech": [{"start": 0.0, "end": 13.0}]},
    }, ensure_ascii=False), encoding="utf-8")
    return video, manifest, vad, audio


def _timeline_projection(payload):
    m = payload["map"]
    return {key: m[key] for key in (
        "segments", "units", "pauses", "frame_allocation",
        "expected_output_frames", "total_output_frames", "total_output_duration",
    )}


def test_subtitle_split_changes_only_srt_not_audio_or_compression_timeline(tmp_path):
    inputs = _write_long_inputs(tmp_path / "inputs")
    before_cfg = c.load_compress_config()
    before_cfg["subtitle_gate"].update(en_line_chars=30, zh_line_chars=15)

    # Two valid hard-gate configurations deliberately choose different display
    # granularity while executing the same production compress/audio/map code.
    before = c.compress(*inputs, tmp_path / "before", config=before_cfg)
    after = c.compress(*inputs, tmp_path / "after")

    assert len(r.parse_srt(tmp_path / "before" / "bilingual.srt")) > 1
    assert len(r.parse_srt(tmp_path / "after" / "bilingual.srt")) > 1
    assert _sha256(tmp_path / "before" / "final.wav") == _sha256(tmp_path / "after" / "final.wav")
    assert _sha256(tmp_path / "before" / "compressed_silent.mp4") == _sha256(
        tmp_path / "after" / "compressed_silent.mp4")
    assert _timeline_projection(before) == _timeline_projection(after)

    durations = after["durations"]
    endpoints = [durations["final_wav"], durations["silent_video"], durations["map_end"]]
    assert max(endpoints) - min(endpoints) <= 0.04 + 1e-6
    assert after["checks"]["durations_ok"] is True
    assert after["checks"]["map_continuous"] is True


def _srt_metrics(path):
    entries = r.parse_srt(path)
    return {
        "cue_count": len(entries),
        "en_max_lines": max((len(e["en"].splitlines()) for e in entries), default=0),
        "zh_max_lines": max((len(e["zh"].splitlines()) for e in entries), default=0),
        "en_max_line_chars": max((len(line) for e in entries for line in e["en"].splitlines()), default=0),
        "zh_max_line_chars": max((len(line) for e in entries for line in e["zh"].splitlines()), default=0),
        "first_cue": {
            "start": entries[0]["start"], "end": entries[0]["end"],
            "en": entries[0]["en"], "zh": entries[0]["zh"],
        } if entries else None,
    }


def _extract_frame(video, timestamp, output):
    subprocess.run([
        c.FFMPEG, "-v", "error", "-y", "-ss", f"{timestamp:.3f}",
        "-i", str(video), "-frames:v", "1", str(output),
    ], check=True, capture_output=True)
    assert output.is_file() and output.stat().st_size > 0


@pytest.mark.skipif(
    not OLD_JOB_VIDEO.is_file(),
    reason="真实产物缺失（取证回放跳过）：tests/.real_t007/.../dubbed.mp4",
)
def test_real_smoke30_rerun_preserves_timeline_and_fixes_first_cue_readability():
    """Reuse real ASR/TTS intermediates; rerun only CPU compress + render."""
    scratch = ROOT / "tests" / ".real_subcut" / "smoke30_rerun"
    scratch.mkdir(parents=True, exist_ok=True)
    source = ROOT / "workspace" / "smoke30" / "input" / "smoke30.mp4"
    tts_dir = ROOT / "workspace" / "smoke30" / "tts_work" / "t008_natural"
    inputs = (source, tts_dir / "unit_manifest.json", tts_dir / "vad_intervals.json",
              tts_dir / "natural.wav")
    assert all(path.is_file() for path in inputs)

    current_dir = scratch / "after"
    baseline_dir = scratch / "before_display_split"
    current = c.compress(*inputs, current_dir)
    baseline_cfg = c.load_compress_config()
    baseline_cfg["subtitle_gate"].update(en_line_chars=30, zh_line_chars=15)
    baseline = c.compress(*inputs, baseline_dir, config=baseline_cfg)

    assert _sha256(current_dir / "final.wav") == _sha256(baseline_dir / "final.wav")
    assert _sha256(current_dir / "compressed_silent.mp4") == _sha256(
        baseline_dir / "compressed_silent.mp4")
    assert _timeline_projection(current) == _timeline_projection(baseline)

    after_metrics = _srt_metrics(current_dir / "bilingual.srt")
    before_metrics = _srt_metrics(baseline_dir / "bilingual.srt")
    first_unit_cues = [e for e in r.parse_srt(current_dir / "bilingual.srt")
                       if e["start"] < 11.689]
    assert len(first_unit_cues) >= 2
    for entry in first_unit_cues:
        assert len(entry["en"].splitlines()) <= 2
        assert len(entry["zh"].splitlines()) <= 2
        assert all(len(line) <= c.SUB_EN_LINE_CHARS for line in entry["en"].splitlines())
        assert all(len(line) <= c.SUB_ZH_LINE_CHARS for line in entry["zh"].splitlines())
    assert first_unit_cues[0]["start"] == pytest.approx(0.0, abs=0.001)
    assert first_unit_cues[-1]["end"] == pytest.approx(11.689, abs=0.001)
    for left, right in zip(first_unit_cues, first_unit_cues[1:]):
        assert left["end"] == pytest.approx(right["start"], abs=0.001)

    output = scratch / "render.mp4"
    audit = r.render_video(
        str(current_dir / "compressed_silent.mp4"), str(current_dir / "final.wav"),
        str(current_dir / "bilingual.srt"), str(output),
        compress_map=str(current_dir / "compress_map.json"),
        work_dir=str(scratch / "render_work"),
        check_frame_path=str(scratch / "check_frame.png"),
    )
    assert audit["ok"] is True
    assert audit["frame_check"]["burn_in_visible"] is True
    assert audit["durations"]["ok"] is True
    endpoint_values = [
        audit["durations"]["compress_map_end"],
        audit["durations"]["final_wav_duration"],
        audit["durations"]["output_durations"]["video"],
        audit["durations"]["output_durations"]["audio"],
        audit["durations"]["output_durations"]["container"],
    ]
    assert max(endpoint_values) - min(endpoint_values) <= 0.04 + 1e-6

    # Keep compact before/after evidence and a frame from the first repaired cue.
    _extract_frame(output, 1.0, scratch / "frame_1s_after.png")
    _extract_frame(OLD_JOB_VIDEO, 1.0, scratch / "frame_1s_before.png")
    evidence = {
        "inputs": {key: str(value) for key, value in zip(
            ("video", "manifest", "vad_intervals", "natural_wav"), inputs)},
        "hashes": {
            "final_wav_before_display_split": _sha256(baseline_dir / "final.wav"),
            "final_wav_after": _sha256(current_dir / "final.wav"),
            "silent_video_before_display_split": _sha256(baseline_dir / "compressed_silent.mp4"),
            "silent_video_after": _sha256(current_dir / "compressed_silent.mp4"),
        },
        "timeline_projection_equal": _timeline_projection(current) == _timeline_projection(baseline),
        "before": before_metrics,
        "after": after_metrics,
        "first_unit_subcue_count": len(first_unit_cues),
        "render_ok": audit["ok"],
        "endpoint_values": endpoint_values,
        "endpoint_max_delta": max(endpoint_values) - min(endpoint_values),
        "frame_check": audit["frame_check"],
        "frames": {
            "before": str(scratch / "frame_1s_before.png"),
            "after": str(scratch / "frame_1s_after.png"),
        },
    }
    (scratch / "verification.json").write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
