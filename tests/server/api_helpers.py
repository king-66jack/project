"""Fixture builders for frozen API payloads and artifact files."""

from __future__ import annotations

from pathlib import Path

from runner import ARTIFACT_KINDS, JobState, Status


def seed_job(store, job_id="job-api", *, status="succeeded", stage=None, percent=100,
             error=None, artifacts=True, raw_paths=None, failed_unit_count=0):
    state = store.create(job_id, voice_id="voice_odette")
    state.status = status
    state.stage = stage
    state.percent = percent
    state.failed_unit_count = failed_unit_count
    state.error = error
    paths = store.paths(job_id)
    if artifacts:
        names = {
            "video": "dubbed.mp4",
            "bilingual_srt": "bilingual.srt",
            "zh_srt": "zh.srt",
            "wav": "final.wav",
        }
        state.artifacts = []
        for kind in ARTIFACT_KINDS:
            target = paths.output / names[kind]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(("{0}\n".format(kind)).encode("utf-8"))
            state.artifacts.append({"kind": kind, "path": str(target)})
    if raw_paths:
        state.artifacts = [{"kind": kind, "path": str(path)} for kind, path in raw_paths.items()]
    store.emit(state)
    return state


def parse_sse(text):
    frames = []
    for block in text.strip().split("\n\n"):
        if not block or block.startswith(":"):
            continue
        frame = {}
        for line in block.splitlines():
            key, _, value = line.partition(":")
            frame[key] = value.lstrip()
        frames.append(frame)
    return frames
