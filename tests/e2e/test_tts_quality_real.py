"""Audit real natural-unit TTS artifacts emitted by the completed T-007 job."""
from __future__ import annotations

import json
import math
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _run_dir() -> Path:
    raw = os.environ.get("STUDYHACK_REAL_EVIDENCE")
    if not raw:
        pytest.skip("set STUDYHACK_REAL_EVIDENCE to a completed real smoke run directory")
    run = Path(raw).resolve()
    evidence = json.loads((run / "verification.json").read_text(encoding="utf-8"))
    assert evidence["status"] == "passed"
    return run


def _seconds(value: str) -> float:
    hh, mm, rest = value.split(":")
    ss, ms = rest.split(",")
    return int(hh) * 3600 + int(mm) * 60 + int(ss) + int(ms) / 1000


def _cues(path: Path, layout: list[dict] | None = None) -> list[dict]:
    """Parse英上中下 SRT; final layout supplies exact per-language line counts."""
    rows = []
    blocks = path.read_text(encoding="utf-8-sig").strip().split("\n\n")
    if layout is not None:
        assert len(blocks) == len(layout)
    for index, block in enumerate(blocks):
        lines = block.splitlines()
        assert int(lines[0]) == index + 1
        start, end = lines[1].split(" --> ")
        text_lines = lines[2:]
        if layout is not None:
            expected = layout[index]
            en_count, zh_count = expected["en_lines"], expected["zh_lines"]
            assert len(text_lines) == en_count + zh_count
            assert _seconds(start) == pytest.approx(expected["start"], abs=0.001)
            assert _seconds(end) == pytest.approx(expected["end"], abs=0.001)
        else:
            en_count = next((i for i, line in enumerate(text_lines)
                             if any("\u3400" <= ch <= "\u9fff" for ch in line)),
                            max(0, len(text_lines) - 1))
            zh_count = len(text_lines) - en_count
        rows.append({
            "start": _seconds(start), "end": _seconds(end),
            "en": "\n".join(text_lines[:en_count]),
            "zh": "\n".join(text_lines[en_count:en_count + zh_count]),
            **({"unit_id": layout[index]["unit_id"]} if layout is not None else {}),
        })
    return rows


def _aggregate_english(units: list[dict], cues: list[dict]) -> list[str]:
    result = []
    for unit in units:
        pieces = []
        for cue in cues:
            overlap = min(unit["source_end"], cue["end"]) - max(unit["source_start"], cue["start"])
            if overlap > 1e-9:
                pieces.extend(cue["en"].splitlines())
        result.append(" ".join(pieces))
    return result


def _nonwhite(text: str) -> str:
    return "".join(ch for ch in text if not ch.isspace())


def _wav(path: Path) -> tuple[int, int, int]:
    """Read exact sample frames from PCM16 or float WAV via ffprobe."""
    proc = subprocess.run([
        "ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
        "stream=sample_rate,channels,duration_ts,time_base", "-of", "json", str(path),
    ], check=True, capture_output=True, text=True, timeout=60)
    stream = json.loads(proc.stdout)["streams"][0]
    rate, channels = int(stream["sample_rate"]), int(stream["channels"])
    num, den = map(int, stream["time_base"].split("/"))
    frames = int(round(int(stream["duration_ts"]) * rate * num / den))
    return rate, channels, frames


def _wav_peak(path: Path) -> float:
    """Measure the decoded artifact rather than trusting the decision audit."""
    np = pytest.importorskip("numpy")
    proc = subprocess.run([
        "ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0",
        "-f", "f32le", "-acodec", "pcm_f32le", "pipe:1",
    ], check=True, capture_output=True, timeout=60)
    pcm = np.frombuffer(proc.stdout, dtype="<f4")
    assert pcm.size
    return float(np.max(np.abs(pcm)))


def test_real_tts_manifest_vad_peak_no_truncation_and_retimed_srt():
    run = _run_dir()
    evidence = json.loads((run / "verification.json").read_text(encoding="utf-8"))
    job = Path(evidence["job_dir"])
    tts = job / "work" / "tts"
    compress = job / "work" / "compress"
    source_srt = job / "work" / "asr" / "subtitle" / "smoke30.srt"
    manifest = json.loads((tts / "unit_manifest.json").read_text(encoding="utf-8"))
    decisions = json.loads((tts / "tts_decisions.json").read_text(encoding="utf-8"))
    vad = json.loads((tts / "vad_intervals.json").read_text(encoding="utf-8"))
    units = manifest["units"]
    required = {"unit_id", "source_start", "source_end", "natural_start", "natural_end",
                "natural_duration", "text_zh", "text_en"}
    assert manifest["schema_version"] == 1 and manifest["unit_count"] == len(units) > 0
    assert all(required <= set(unit) for unit in units)
    assert [unit["unit_id"] for unit in units] == [f"unit_{i:04d}" for i in range(1, len(units) + 1)]
    assert [unit["text_en"] for unit in units] == _aggregate_english(units, _cues(source_srt))
    for unit in units:
        assert unit["source_end"] > unit["source_start"] >= 0
        assert unit["natural_end"] > unit["natural_start"] >= 0
        # Manifest timestamps are persisted at millisecond precision; the
        # separate duration field is sample-derived and may differ by <=1 ms.
        assert math.isclose(unit["natural_duration"], unit["natural_end"] - unit["natural_start"],
                            abs_tol=0.00101)
        assert unit["text_zh"].strip() and unit["text_en"].strip()
    assert decisions["mode"] == "units"
    assert decisions["config"] == {
        "peak_fix_threshold": 0.95, "peak_target": 0.7, "peak_fix_retries": 1}
    assert decisions["peaks"]["after_normalize"] == pytest.approx(0.7, abs=1e-6)
    assert len(decisions["units"]) == len(units)
    assert set(decisions["peak_trace"]) == {unit["unit_id"] for unit in units}
    for unit in decisions["units"]:
        attempts = unit["peak_fix_attempts"]
        trace = decisions["peak_trace"][unit["unit_id"]]
        assert attempts in (0, 1)
        assert len(trace) == attempts + 1 <= 2
        if trace[0] > 0.95:  # trace is persisted at 4-decimal precision
            assert attempts == 1
        assert unit["peak_natural"] == pytest.approx(min(trace), abs=0.00011)
    assert decisions["summary"]["peak_fix_attempts"] == sum(
        unit["peak_fix_attempts"] for unit in decisions["units"])
    assert vad["schema_version"] == 1
    assert vad["source"]["method"] == "silero_vad" and vad["source"]["speech"]
    assert vad["natural"]["method"] == "unit_placement"
    assert len(vad["natural"]["speech"]) == len(units)

    natural_rate, natural_channels, natural_frames = _wav(tts / "natural.wav")
    final_rate, final_channels, final_frames = _wav(compress / "final.wav")
    assert (natural_rate, natural_channels) == (final_rate, final_channels) == (24000, 1)
    assert final_frames >= natural_frames
    assert math.isclose(manifest["natural_duration"], natural_frames / natural_rate, abs_tol=0.01)
    natural_peak = _wav_peak(tts / "natural.wav")
    final_peak = _wav_peak(compress / "final.wav")
    assert natural_peak == pytest.approx(0.7, abs=1e-4)
    assert final_peak == pytest.approx(0.7, abs=1e-4)
    assert decisions["peaks"]["gain"] > 0
    assert math.isclose(decisions["peaks"]["before_normalize"] * decisions["peaks"]["gain"],
                        natural_peak, abs_tol=0.00011)
    clips = sorted((tts / "clips").glob("*.wav"))
    assert len(clips) == len(units)
    for clip, unit in zip(clips, units):
        rate, channels, frames = _wav(clip)
        assert rate == natural_rate and channels == natural_channels
        assert math.isclose(frames / rate, unit["natural_duration"], abs_tol=0.06), (clip, unit)

    comp = json.loads((compress / "compress_map.json").read_text(encoding="utf-8"))
    subtitle_audit = comp["checks"]["subtitles"]
    gate = subtitle_audit["hard_gate"]
    assert gate["status"] == "passed" and not gate["violations"]
    assert all(gate[key] for key in (
        "paired", "order_preserved", "text_preserved", "unit_spans_preserved",
        "audio_unchanged", "map_unchanged", "total_duration_unchanged"))
    assert subtitle_audit["count"] == gate["cue_count"] == len(gate["cues"])
    assert subtitle_audit["unit_count"] == len(units)
    assert subtitle_audit["sub_cues_added"] == len(gate["cues"]) - len(units)
    assert subtitle_audit["unit_spans_preserved"] and subtitle_audit["monotonic"]
    assert subtitle_audit["all_ends_le_next_start"]
    cues = _cues(compress / "bilingual.srt", gate["cues"])
    assert len(cues) >= len(units)  # T-025 may split a frozen unit into sub-cues
    assert all(0 <= cue["start"] < cue["end"] <= comp["durations"]["map_end"] + 0.04
               for cue in cues)
    assert all(a["end"] <= b["start"] + 1e-6 for a, b in zip(cues, cues[1:]))
    assert all(cue["en"].strip() and cue["zh"].strip() for cue in cues)
    for cue in cues:
        assert cue["end"] - cue["start"] >= 0.8 - 1e-6
        assert len(cue["en"].splitlines()) <= 2 and len(cue["zh"].splitlines()) <= 2
        assert all(len(line) <= 42 for line in cue["en"].splitlines())
        assert all(len(line) <= 20 for line in cue["zh"].splitlines())
    compressed_units = comp["map"]["units"]
    assert [row["unit_id"] for row in compressed_units] == [unit["unit_id"] for unit in units]
    for unit, compressed in zip(units, compressed_units):
        group = [cue for cue in cues if cue["unit_id"] == unit["unit_id"]]
        assert group
        assert group[0]["start"] == pytest.approx(compressed["output_start"], abs=0.001)
        assert group[-1]["end"] == pytest.approx(compressed["output_end"], abs=0.001)
        assert all(compressed["output_start"] - 0.001 <= cue["start"] < cue["end"]
                   <= compressed["output_end"] + 0.001 for cue in group)
        assert _nonwhite("".join(cue["en"] for cue in group)) == _nonwhite(unit["text_en"])
        assert _nonwhite("".join(cue["zh"] for cue in group)) == _nonwhite(unit["text_zh"])
    assert (compress / "bilingual.srt").read_bytes() == (job / "output" / "bilingual.srt").read_bytes()
    print(json.dumps({
        "units": len(units), "clips": len(clips), "natural_s": natural_frames / natural_rate,
        "final_s": final_frames / final_rate, "peak": natural_peak, "final_peak": final_peak,
        "config": decisions["config"], "retries": decisions["summary"]["peak_fix_attempts"],
        "retry_units": [unit["unit_id"] for unit in decisions["units"]
                        if unit["peak_fix_attempts"]],
        "peak_trace": decisions["peak_trace"], "subtitle_cues": len(cues),
        "subtitle_units_preserved": gate["unit_spans_preserved"],
    }, ensure_ascii=False))
