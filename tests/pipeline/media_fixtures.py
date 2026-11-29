"""Small deterministic CPU media fixtures; no model/GPU/download dependency."""
import json
import subprocess
import wave
from pathlib import Path

import numpy as np


def make_inputs(root: Path, ffmpeg: str, *, duration=4.0, audio_duration=2.0,
                sample_rate=24000, natural_duration=2.0):
    root.mkdir(parents=True, exist_ok=True)
    video = root / "source.mp4"
    audio = root / "natural.wav"
    manifest = root / "unit_manifest.json"
    vad = root / "vad_intervals.json"
    subprocess.run([
        ffmpeg, "-y", "-v", "error", "-f", "lavfi", "-i",
        f"color=c=0x203040:s=640x360:r=25:d={duration}",
        "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video),
    ], check=True, capture_output=True)
    t = np.arange(int(audio_duration * sample_rate)) / sample_rate
    pcm = (0.25 * np.sin(2 * np.pi * 440 * t) * 32767).astype("<i2")
    with wave.open(str(audio), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm.tobytes())
    manifest.write_text(json.dumps({
        "schema_version": 1, "natural_duration": natural_duration,
        "units": [{"unit_id": "unit_0001", "unit_index": 1,
                   "source_start": 0, "source_end": duration,
                   "natural_start": 0, "natural_end": natural_duration,
                   "natural_duration": natural_duration,
                   "text_zh": "这是中文字幕", "text_en": "English subtitle"}],
    }, ensure_ascii=False), encoding="utf-8")
    vad.write_text(json.dumps({
        "schema_version": 1,
        "source": {"method": "silero_vad", "duration_seconds": duration,
                   "speech": [{"start": 0, "end": duration}]},
    }), encoding="utf-8")
    return video, manifest, vad, audio
