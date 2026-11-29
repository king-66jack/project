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


def _cues(path: Path) -> list[dict]:
    rows = []
    for block in path.read_text(encoding="utf-8-sig").strip().split("\n\n"):
        lines = block.splitlines()
        if len(lines) >= 4:
            start, end = lines[1].split(" --> ")
            text_lines = lines[2:]
            rows.append({"start": _seconds(start), "end": _seconds(end),
                         "en": " ".join(text_lines[:-1]),
                         "zh": text_lines[-1] if text_lines else ""})
    return rows


def _aggregate_english(units: list[dict], cues: list[dict]) -> list[str]:
    result = []
    for unit in units:
        pieces = []
        for cue in cues:
            overlap = min(unit["source_end"], cue["end"]) - max(unit["source_start"], cue["start"])
            if overlap > 1e-9:
                pieces.append(cue["en"])
        result.append(" ".join(pieces))
    return result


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
    assert decisions["peaks"]["after_normalize"] == pytest.approx(0.7, abs=1e-6)
    assert len(decisions["units"]) == len(units)
    assert all(unit["peak_fix_attempts"] <= 2 for unit in decisions["units"])
    assert vad["schema_version"] == 1
    assert vad["source"]["method"] == "silero_vad" and vad["source"]["speech"]
    assert vad["natural"]["method"] == "unit_placement"
    assert len(vad["natural"]["speech"]) == len(units)

    natural_rate, natural_channels, natural_frames = _wav(tts / "natural.wav")
    final_rate, final_channels, final_frames = _wav(compress / "final.wav")
    assert (natural_rate, natural_channels) == (final_rate, final_channels) == (24000, 1)
    assert final_frames >= natural_frames
    assert math.isclose(manifest["natural_duration"], natural_frames / natural_rate, abs_tol=0.01)
    clips = sorted((tts / "clips").glob("*.wav"))
    assert len(clips) == len(units)
    for clip, unit in zip(clips, units):
        rate, channels, frames = _wav(clip)
        assert rate == natural_rate and channels == natural_channels
        assert math.isclose(frames / rate, unit["natural_duration"], abs_tol=0.06), (clip, unit)

    comp = json.loads((compress / "compress_map.json").read_text(encoding="utf-8"))
    cues = _cues(compress / "bilingual.srt")
    assert len(cues) == len(units)
    assert all(0 <= cue["start"] < cue["end"] <= comp["durations"]["map_end"] + 0.04 for cue in cues)
    assert all(a["end"] <= b["start"] + 1e-6 for a, b in zip(cues, cues[1:]))
    assert all(cue["en"].strip() and cue["zh"].strip() for cue in cues)
    assert (compress / "bilingual.srt").read_bytes() == (job / "output" / "bilingual.srt").read_bytes()
    print(json.dumps({"units": len(units), "clips": len(clips), "natural_s": natural_frames / natural_rate,
                      "final_s": final_frames / final_rate, "peak": decisions["peaks"]["after_normalize"]},
                     ensure_ascii=False))
