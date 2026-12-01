"""T-012 regressions: frame-level motion limits and endpoint quantization.

All media is synthesized locally; these tests exercise the production map,
audio assembly and ffmpeg entry point without loading any models.
"""
import json
import math
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest

from loader import load_production

c = load_production("stage3_compress")


def unit(uid, index, s0, s1, n0, n1):
    return {
        "unit_id": uid, "unit_index": index,
        "source_start": s0, "source_end": s1,
        "natural_start": n0, "natural_end": n1,
        "natural_duration": n1 - n0,
        "text_zh": "中", "text_en": "en",
    }


def _write_wav(path, seconds, sample_rate=24000):
    t = np.arange(int(seconds * sample_rate)) / sample_rate
    pcm = (0.25 * np.sin(2 * np.pi * 440 * t) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm.tobytes())
    return len(pcm)


def _motion_inputs(root, units, natural_duration, speech, *, frames=10, fps=10):
    """Synthetic moving picture at 10fps; no GPU/model dependency."""
    root.mkdir(parents=True, exist_ok=True)
    video = root / "source.mp4"
    audio = root / "natural.wav"
    manifest = root / "unit_manifest.json"
    vad = root / "vad_intervals.json"
    subprocess.run([
        c.FFMPEG, "-y", "-v", "error", "-f", "lavfi", "-i",
        f"testsrc2=size=160x90:rate={fps}:duration={frames / fps}",
        "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video),
    ], check=True, capture_output=True)
    samples = _write_wav(audio, natural_duration)
    manifest.write_text(json.dumps({
        "schema_version": 1, "natural_duration": natural_duration,
        "units": units,
    }, ensure_ascii=False), encoding="utf-8")
    vad.write_text(json.dumps({
        "schema_version": 1,
        "source": {"method": "silero_vad", "duration_seconds": frames / fps,
                   "speech": speech},
    }, ensure_ascii=False), encoding="utf-8")
    return video, manifest, vad, audio, samples


def _assert_continuous_segments(segments):
    cursor = 0.0
    for seg in segments:
        assert seg["out_start"] == pytest.approx(cursor, abs=1.1e-6)
        assert seg["out_end"] > seg["out_start"]
        cursor = seg["out_end"]
    return cursor


def test_all_motion_frame_allocation_never_exceeds_limit():
    cfg = c.load_compress_config()
    cmap = c.build_compression_map(
        [unit("unit_0001", 1, 0, 1, 0, 0.4)], 1, 10,
        [{"start": 0, "end": 1}], [{"start": 0, "end": 1}], cfg)
    assert cmap["segments"][0]["motion"] is True
    rows = c.assign_output_frames(cmap, cfg)

    # Regression: 10 source frames used to be rounded down to 8 output frames
    # once the static/blank donor pool was exhausted => effective_speed=1.25.
    motion = [r for r in rows if r["motion"]]
    assert len(motion) == 1
    assert motion[0]["input_frames"] == 10
    assert motion[0]["output_frames"] >= math.ceil(10 / 1.2) == 9
    assert motion[0]["effective_speed"] == pytest.approx(10 / 9)
    assert motion[0]["effective_speed"] <= 1.2
    assert all(r["effective_speed"] <= 1.2 for r in rows if r["motion"])

    for prev, cur in zip(rows, rows[1:]):
        assert cur["out_start_frame"] == prev["out_start_frame"] + prev["output_frames"]
        assert cur["src_start_frame"] == prev["src_end_frame"]
    # Segment-to-segment continuity is exact; _round_seg_end may add 1us to
    # the final segment, which compress() propagates to total_output_duration.
    assert _assert_continuous_segments(cmap["segments"]) - cmap["total_output_duration"] <= 1.000001e-6


def test_round_seg_end_does_not_round_exact_limit_into_overspeed():
    # 0.4s / 1.2 = 0.333333...; ordinary 6-place rounding gives 1.200001x.
    for start in (0.0, 0.123456):
        end, duration = c._round_seg_end(start, 0.333333, 0.4, 1.2)
        assert duration >= 0.4 / 1.2
        assert 0.4 / duration <= 1.2 + 1e-9
        assert round(duration, 6) >= 0.4 / 1.2
        # The safety correction may add at most one microsecond to the record.
        assert end - round(start + 0.333333, 6) <= 1e-6 + 1e-12


def test_short_wav_endpoint_is_absorbed_by_slack_static_gap(tmp_path, monkeypatch):
    # Both speech units are motion (6 source frames -> exactly 5 output frames
    # at 25fps). The 0.4s speech/static source gap has ample speed slack; its
    # 0.00002s natural budget makes the WAV exactly 20us shorter than the map.
    # Unit spans satisfy the frozen 800ms subtitle gate; short-span rejection is
    # covered explicitly by test_subtitle_density_gate.py.
    units = [
        unit("unit_0001", 1, 0, 0.24, 0, 0.8),
        unit("unit_0002", 2, 0.64, 0.88, 1.00002, 1.80002),
    ]
    natural_duration = 1.8
    inputs = _motion_inputs(
        tmp_path / "short_endpoint", units, natural_duration,
        [{"start": 0, "end": 0.88}], frames=22, fps=25)
    monkeypatch.setattr(c, "analyze_motion", lambda *a, **kw: {
        "motion_intervals": [{"start": 0, "end": 0.24}, {"start": 0.64, "end": 0.88}],
    })
    commands = []
    real_run = subprocess.run

    def recording_run(cmd, *args, **kwargs):
        commands.append([str(x) for x in cmd])
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(c.subprocess, "run", recording_run)
    payload = c.compress(*inputs[:4], tmp_path / "short_out")

    segments = payload["map"]["segments"]
    gap = next(s for s in segments if s["kind"] == c.SPEECH_STATIC)
    second_unit = next(s for s in segments if s["unit_id"] == "unit_0002")
    assert gap["speed"] < c.APPROVED_DEFAULTS["static_max_speed"]
    assert second_unit["out_start"] == pytest.approx(1.00002, abs=1e-6)
    assert second_unit["speed"] <= 1.2 + 1e-9
    assert _assert_continuous_segments(segments) == pytest.approx(
        payload["map"]["total_output_duration"])
    assert all(s["speed"] <= 1.2 + 1e-9 for s in segments if s["motion"])
    assert not payload["checks"]["speed_violations"]
    assert payload["checks"]["map_continuous"]
    assert payload["checks"]["durations_ok"]
    d = payload["durations"]
    endpoints = [d["final_wav"], d["silent_video"], d["map_end"]]
    assert max(endpoints) - min(endpoints) <= d["output_frame_seconds"] + 1e-6
    # Absorbed cleanly from the static gap, not retained as a limit residual.
    assert not any("压缩图终点比最终 WAV 长" in w for w in payload["checks"]["warnings"])
    # The static gap absorbed the shortfall; frame quantization may then add
    # its own separately audited silence, but no endpoint warning may remain.
    assert not any("压缩图终点比最终 WAV 长" in w for w in payload["checks"]["warnings"])
    assert all("apad" not in token.lower() for cmd in commands
               for token in cmd if token.startswith("-"))


def test_all_segments_at_limit_keep_microsecond_residual_and_warn(tmp_path):
    # 12 source frames need exactly 10 output frames at 1.2x, so no frame
    # quantization pause can hide the deliberately introduced one-sample gap.
    units = [unit("unit_0001", 1, 0, 1.2, 0, 1 - 0.4 / 24000)]
    inputs = _motion_inputs(
        tmp_path / "at_limit", units, units[0]["natural_end"],
        [{"start": 0, "end": 1.2}], frames=12)
    payload = c.compress(*inputs[:4], tmp_path / "at_limit_out")

    segments = payload["map"]["segments"]
    assert len(segments) == 1 and segments[0]["motion"] is True
    assert segments[0]["speed"] <= 1.2 + 1e-9
    residual = payload["durations"]["map_end"] - payload["durations"]["final_wav"]
    assert residual == pytest.approx(1 / 24000, abs=2e-6)
    assert residual < payload["durations"]["output_frame_seconds"] / 100
    warnings = payload["checks"]["warnings"]
    assert any("压缩图终点比最终 WAV 长" in w and "μs" in w for w in warnings)
    assert not payload["checks"]["speed_violations"]
    assert payload["checks"]["durations_ok"]
    assert payload["checks"]["map_continuous"]


def test_missing_motion_frame_appends_equal_silent_limit_pause(tmp_path, monkeypatch):
    # 0.8s audio (the legal subtitle floor) < 10/1.2s video minimum. Frame
    # rounding needs 9 frames while the map initially targets 8, so one whole
    # frame must be appended as silence.
    units = [unit("unit_0001", 1, 0, 1, 0, 0.8)]
    inputs = _motion_inputs(
        tmp_path / "frame_pause", units, 0.8, [{"start": 0, "end": 1}])
    natural_samples = inputs[4]
    commands = []
    real_run = subprocess.run

    def recording_run(cmd, *args, **kwargs):
        commands.append([str(x) for x in cmd])
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(c.subprocess, "run", recording_run)
    out = tmp_path / "frame_pause_out"
    payload = c.compress(*inputs[:4], out)

    pauses = payload["map"]["pauses"]
    quantized = [p for p in pauses if p["reason"] == "speed_limit_frame_quantization"]
    assert len(quantized) == 1
    assert quantized[0]["seconds"] == pytest.approx(1 / 10)
    row = payload["map"]["frame_allocation"][0]
    assert row["output_frames"] == 9
    assert row["effective_speed"] == pytest.approx(10 / 9)
    assert payload["video"]["actual_frames"] == payload["map"]["total_output_frames"] == 9
    assert payload["checks"]["durations_ok"]
    assert payload["audio"]["final_samples"] == round(
        payload["durations"]["final_wav"] * 24000)
    assert payload["durations"]["final_wav"] == pytest.approx(0.8 + 0.033333 + 0.1)

    with wave.open(str(inputs[3]), "rb") as src, wave.open(str(out / "final.wav"), "rb") as dst:
        natural_pcm = src.readframes(src.getnframes())
        final_pcm = dst.readframes(dst.getnframes())
    assert natural_samples == 0.8 * 24000
    # Original samples are untouched (no atempo/stretch); only zero-valued
    # pause samples are appended after the natural audio.
    assert final_pcm[:len(natural_pcm)] == natural_pcm
    assert not any(final_pcm[len(natural_pcm):])
    assert all("apad" not in token.lower() for cmd in commands
               for token in cmd if token.startswith("-"))
