"""T-004 item 5: monotonic progress, compress events and terminal payloads."""

from __future__ import annotations

import json

from runner_helpers import assert_monotonic, create_job, synthetic_runner


def test_success_events_are_contiguous_monotonic_and_include_compress(tmp_path, wait_until):
    runner, store, _, _, _ = synthetic_runner(tmp_path)
    create_job(store)
    runner.start()
    try:
        runner.submit("job-a")
        wait_until(lambda: store.load("job-a").status == "succeeded")
        events = store.events("job-a")
        assert [event["seq"] for event in events] == list(range(1, len(events) + 1))
        assert all(set(event) == {"seq", "ts", "payload"} for event in events)
        assert_monotonic(events)
        stages = [event["payload"]["stage"] for event in events]
        assert "compress" in stages
        assert stages.index("tts") < stages.index("compress") < stages.index("render")
        final = events[-1]["payload"]
        assert final == store.load("job-a").to_payload()
        assert final["status"] == "succeeded"
        assert final["percent"] == 100
        assert final["error"] is None
        assert [item["kind"] for item in final["artifacts"]] == ["video", "bilingual_srt", "zh_srt", "wav"]
        assert all(set(item) == {"kind", "url"} for item in final["artifacts"])
        assert all(json.loads(line)["seq"] > 0 for line in store.paths("job-a").events_jsonl.read_text(encoding="utf-8").splitlines())
    finally:
        runner.stop()


def test_failed_terminal_event_carries_unified_error(tmp_path, wait_until):
    runner, store, _, _, _ = synthetic_runner(tmp_path, fail_once=("tts",))
    create_job(store)
    runner.start()
    try:
        runner.submit("job-a")
        wait_until(lambda: store.load("job-a").status == "failed")
        events = store.events("job-a")
        assert_monotonic(events)
        assert events[-1]["payload"] == store.load("job-a").to_payload()
        assert events[-1]["payload"]["status"] == "failed"
        assert set(events[-1]["payload"]["error"]) == {"code", "message"}
    finally:
        runner.stop()
