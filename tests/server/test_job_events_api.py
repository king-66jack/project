"""T-003 item 2: SSE sequence, compress, terminal equality and resume."""

from __future__ import annotations

import json

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")


def terminal_events(runner):
    store = runner.store
    state = store.create("job-sse", voice_id="voice_odette")
    for status, stage, percent in (
        ("running", "asr", 10),
        ("running", "tts", 55),
        ("running", "compress", 85),
        ("succeeded", "render", 100),
    ):
        state.status = status
        state.stage = stage
        state.advance_percent(percent)
        if status == "succeeded":
            state.artifacts = [{"kind": "video", "path": str(store.paths(state.id).output / "dubbed.mp4")}]
        store.emit(state)
    return state


def test_sse_content_type_sequence_compress_and_terminal_equals_get(api_client):
    client, runner, _, _ = api_client
    terminal_events(runner)
    response = client.get("/api/jobs/job-sse/events")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    from api_helpers import parse_sse

    frames = parse_sse(response.text)
    assert [int(frame["id"]) for frame in frames] == [1, 2, 3, 4, 5]
    payloads = [json.loads(frame["data"]) for frame in frames]
    assert [item["percent"] for item in payloads] == sorted(item["percent"] for item in payloads)
    assert "compress" in [item["stage"] for item in payloads]
    assert payloads[-1] == client.get("/api/jobs/job-sse").json()
    assert payloads[-1]["status"] == "succeeded"
    assert payloads[-1]["percent"] == 100


def test_last_event_id_resumes_after_previous_seq(api_client):
    client, runner, _, _ = api_client
    terminal_events(runner)
    from api_helpers import parse_sse

    response = client.get("/api/jobs/job-sse/events", headers={"Last-Event-ID": "3"})
    frames = parse_sse(response.text)
    assert [int(frame["id"]) for frame in frames] == [4, 5]
    assert json.loads(frames[-1]["data"])["status"] == "succeeded"


def test_failed_last_sse_frame_has_error(api_client):
    client, runner, _, _ = api_client
    from api_helpers import seed_job, parse_sse

    error = {"code": "tts_failed", "message": "synthetic failure"}
    seed_job(runner.store, "job-failed", status="failed", stage="tts", percent=70, error=error, artifacts=False)
    response = client.get("/api/jobs/job-failed/events")
    frames = parse_sse(response.text)
    assert json.loads(frames[-1]["data"])["error"] == error
    assert json.loads(frames[-1]["data"]) == client.get("/api/jobs/job-failed").json()


def test_unknown_job_sse_is_json_404(api_client):
    client, _, _, _ = api_client
    response = client.get("/api/jobs/missing/events")
    assert response.status_code == 404
    assert set(response.json()) == {"code", "message"}


# ------------------------------------------------ T-067 replay to newest ---


def _retried_job(runner):
    """A retried job: stale ``failed`` run first, then the new ``completed_partial``."""
    store = runner.store
    state = store.create("job-replay", voice_id="voice_odette")  # seq 1 = queued
    for status, stage, percent, extra in (
        ("running", "asr", 8, {}),
        ("failed", "tts", 55, {"error": {"code": "tts_failed", "message": "old run"}}),
        ("queued", None, 0, {"error": None}),
        ("running", "asr", 8, {"error": None}),
        ("completed_partial", "render", 100, {"failed_unit_count": 2}),
    ):
        state.status = status
        state.stage = stage
        state.advance_percent(percent)
        if "error" in extra:
            state.error = extra["error"]
        if "failed_unit_count" in extra:
            state.failed_unit_count = extra["failed_unit_count"]
        if status == "completed_partial":
            state.artifacts = [{"kind": "video",
                                "path": str(store.paths(state.id).output / "dubbed.mp4")}]
        store.emit(state)
    return state


def test_replay_runs_to_newest_event_not_the_stale_terminal(api_client):
    """T-067：重跑过的任务 SSE 必须回放到最新事件，而不是停在旧的 ``failed``。"""
    client, runner, _, _ = api_client
    from api_helpers import parse_sse

    state = _retried_job(runner)
    recorded = runner.store.events("job-replay")

    frames = parse_sse(client.get("/api/jobs/job-replay/events").text)
    payloads = [json.loads(frame["data"]) for frame in frames]

    assert [int(frame["id"]) for frame in frames] == [event["seq"] for event in recorded]
    assert len(frames) == len(recorded), "回放不会被旧的终态提前截断"
    assert [item["status"] for item in payloads] == [
        "queued", "running", "failed", "queued", "running", "completed_partial"]
    assert payloads[-1] == state.to_payload()
    assert payloads[-1] == client.get("/api/jobs/job-replay").json()
    assert payloads[-1]["failed_unit_count"] == 2
    assert payloads[-1]["error"] is None, "旧的 failed 错误不得残留在最新帧"


def test_resume_after_the_stale_terminal_event_continues_to_the_newest(api_client):
    client, runner, _, _ = api_client
    from api_helpers import parse_sse

    _retried_job(runner)
    frames = parse_sse(client.get(
        "/api/jobs/job-replay/events", headers={"Last-Event-ID": "3"}).text)

    assert [int(frame["id"]) for frame in frames] == [4, 5, 6]
    assert json.loads(frames[-1]["data"])["status"] == "completed_partial"
