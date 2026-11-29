"""Independent media checks against a completed T-007 real Runner evidence dir."""
from __future__ import annotations

import json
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


def _probe(path: Path) -> dict:
    proc = subprocess.run([
        "ffprobe", "-v", "error", "-show_entries",
        "format=duration:stream=codec_type,codec_name,width,height,avg_frame_rate,"
        "sample_rate,channels,bit_rate,duration", "-of", "json", str(path),
    ], check=True, capture_output=True, text=True, timeout=60)
    return json.loads(proc.stdout)


def test_real_output_duration_encoding_and_burnin_evidence():
    run = _run_dir()
    evidence = json.loads((run / "verification.json").read_text(encoding="utf-8"))
    job = Path(evidence["job_dir"])
    video = job / "output" / "dubbed.mp4"
    wav = job / "output" / "final.wav"
    silent = job / "work" / "compress" / "compressed_silent.mp4"
    comp = json.loads((job / "work" / "compress" / "compress_map.json").read_text(encoding="utf-8"))
    audit = json.loads((job / "work" / "render" / "render.audit.json").read_text(encoding="utf-8"))
    vp, ap, wp, sp = map(_probe, (video, video, wav, silent))
    v = next(x for x in vp["streams"] if x["codec_type"] == "video")
    a = next(x for x in ap["streams"] if x["codec_type"] == "audio")
    endpoints = {
        "video": float(v["duration"]), "audio": float(a["duration"]),
        "container": float(vp["format"]["duration"]),
        "final_wav": float(wp["format"]["duration"]),
        "silent_video": float(sp["format"]["duration"]),
        "map_end": float(comp["durations"]["map_end"]),
    }
    assert max(endpoints.values()) - min(endpoints.values()) <= 0.04 + 1e-6, endpoints
    assert endpoints["container"] < 30.0  # deliberate compression, never source-duration equality
    assert (v["width"], v["height"], v["avg_frame_rate"]) == (1280, 720, "25/1")
    # ffprobe exposes the H.264 codec family, not the libx264 encoder label;
    # the command-contract regression independently asserts -c:v libx264.
    assert v["codec_name"] == "h264"
    assert (a["codec_name"], a["sample_rate"]) == ("aac", "48000")
    assert a["channels"] == 1  # preserve the real natural WAV's mono channel layout
    assert audit["config"]["crf"] == 20 and audit["config"]["preset"] == "medium"
    assert audit["config"]["audio_bitrate"] == "192k"
    assert audit["timeline_owner"] == "compress"
    assert audit["legacy_absent"] == {
        "apad": True, "shortest": True, "source_duration_compare": True, "mov_text": True}
    assert audit["frame_check"]["burn_in_visible"] is True
    assert Path(audit["frame_check"]["check_frame"]).is_file()
    assert evidence["frames"]
    assert any(x["lower_band_changed_ratio"] > 0.0001 for x in evidence["frames"])
    assert all(Path(x["dubbed_frame"]).is_file() for x in evidence["frames"])
    print(json.dumps({"durations": endpoints, "frame_check": audit["frame_check"]}, ensure_ascii=False))
