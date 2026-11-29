"""Seed isolated real-API fixtures for Chrome acceptance; writes only tests/."""
from __future__ import annotations

import io
import os
import shutil
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "server"
FIXTURE = ROOT / "tests" / "e2e" / ".tmp" / "phase2_browser"
for path in (str(SERVER), str(ROOT / "tests" / "server")):
    if path not in sys.path:
        sys.path.insert(0, path)

os.environ["STUDYHACK_JOBS_ROOT"] = str(FIXTURE / "jobs")
os.environ["STUDYHACK_VOICES_ROOT"] = str(FIXTURE / "voices")
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

from api import voice_store  # noqa: E402
from runner import JobStore  # noqa: E402
from runner.models import JobState  # noqa: E402


def timestamp(seconds):
    millis = int(round(seconds * 1000))
    hours, rem = divmod(millis, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def long_srt():
    blocks = []
    for index in range(1, 5001):
        start = (index - 1) * 0.003
        end = min(15.712, start + 0.002)
        blocks.append(f"{index}\n{timestamp(start)} --> {timestamp(end)}\nEnglish cue {index} needle\n中文字幕 {index} needle\n")
    return "\n".join(blocks)


def copy_artifacts(store, state, srt_text):
    paths = store.paths(state.id)
    output = paths.output
    output.mkdir(parents=True, exist_ok=True)
    sample = ROOT / "web" / "demo" / "public"
    shutil.copy2(sample / "sample.mp4", output / "dubbed.mp4")
    shutil.copy2(sample / "sample.wav", output / "final.wav")
    (output / "bilingual.srt").write_text(srt_text, encoding="utf-8")
    (output / "zh.srt").write_text("\n\n".join(
        block.splitlines()[0] + "\n" + block.splitlines()[1] + "\n" + block.splitlines()[-1]
        for block in srt_text.strip().split("\n\n")
    ), encoding="utf-8")
    state.artifacts = [
        {"kind": "video", "path": str(output / "dubbed.mp4")},
        {"kind": "bilingual_srt", "path": str(output / "bilingual.srt")},
        {"kind": "zh_srt", "path": str(output / "zh.srt")},
        {"kind": "wav", "path": str(output / "final.wav")},
    ]
    store.emit(state)


def main():
    if FIXTURE.exists():
        shutil.rmtree(FIXTURE)
    (FIXTURE / "jobs").mkdir(parents=True)
    (FIXTURE / "voices").mkdir(parents=True)
    store = JobStore(FIXTURE / "jobs")
    sample_srt = (ROOT / "web" / "demo" / "content" / "bilingual.srt").read_text(encoding="utf-8")
    terminal = store.create("20261129120000-terminal", voice_id="voice_odette")
    terminal.status = "succeeded"
    terminal.stage = "render"
    terminal.percent = 100
    copy_artifacts(store, terminal, sample_srt)

    running = store.create("20261129120001-running", voice_id="voice_odette")
    for status, stage, percent in (
        ("running", "asr", 10), ("running", "tts", 62), ("running", "compress", 85),
    ):
        running.status = status
        running.stage = stage
        running.advance_percent(percent)
        store.emit(running)

    long_job = store.create("20261129120002-long", voice_id="voice_odette")
    long_job.status = "succeeded"
    long_job.stage = "render"
    long_job.percent = 100
    copy_artifacts(store, long_job, long_srt())

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(b"\0\0" * 64000)
    wav = FIXTURE / "fresh-reference.wav"
    wav.write_bytes(buffer.getvalue())
    voice_store.materialize_voice("voice_browser_abcd", "浏览器音色", "这是全新的浏览器验收参考音频。", wav, FIXTURE / "voices")
    print(FIXTURE)


if __name__ == "__main__":
    main()
