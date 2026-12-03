"""T-045/T-047: ``POST /api/jobs/{id}/retry`` route wiring (DESIGN §7.8).

The runner fixture is never ``start()``-ed and has ``plans=()``, so retrying only
queues: no stage (ASR/TTS/...) is executed here.  Stage resumption itself is
Runner-owned (``stage_state`` fingerprints) and covered by
``test_runner_retry.py``/``test_runner_writeback.py``; these tests only assert the
HTTP surface: payload, frozen error codes, single enqueue, append-only events.
"""

from __future__ import annotations

import json
import threading

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from api_helpers import seed_job

PAYLOAD_FIELDS = {"id", "status", "stage", "percent", "failed_unit_count", "error",
                  "artifacts"}
FAILED_ERROR = {"code": "tts_failed", "message": "synthetic peak failure"}


def assert_error(response, status, code):
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"code", "message"}
    assert body["code"] == code
    assert isinstance(body["message"], str) and body["message"]
    return body


def _raw_events(job_id, store):
    return store.paths(job_id).events_jsonl.read_bytes()


# ------------------------------------------------------------ happy paths ---


@pytest.mark.parametrize("status", ["failed", "cancelled", "completed_partial"])
def test_retry_returns_fresh_queued_payload_and_keeps_artifacts(api_client, status):
    client, runner, _, _ = api_client
    job_id = "job-{0}".format(status)
    seed_job(
        runner.store,
        job_id,
        status=status,
        stage="tts",
        percent=42,
        error=FAILED_ERROR if status == "failed" else None,
        failed_unit_count=4 if status == "completed_partial" else 0,
    )
    before = client.get("/api/jobs/{0}".format(job_id)).json()
    assert before["failed_unit_count"] == (4 if status == "completed_partial" else 0)

    response = client.post("/api/jobs/{0}/retry".format(job_id))
    assert response.status_code == 200, response.text
    payload = response.json()

    # DESIGN §7.2 exact payload, §7.8 fresh progress view (T-060: count reset 0).
    assert set(payload) == PAYLOAD_FIELDS
    assert payload["id"] == job_id
    assert payload["status"] == "queued"
    assert payload["stage"] is None
    assert payload["percent"] == 0
    assert payload["failed_unit_count"] == 0
    assert payload["error"] is None
    # Old artifacts survive the retry (still downloadable, §7.6).
    assert payload["artifacts"] == before["artifacts"]
    assert [item["kind"] for item in payload["artifacts"]] == [
        "video",
        "bilingual_srt",
        "zh_srt",
        "wav",
    ]
    assert client.get("/api/jobs/{0}".format(job_id)).json() == payload
    for kind in ("video", "wav"):
        download = client.get("/api/jobs/{0}/artifacts/{1}".format(job_id, kind))
        assert download.status_code == 200, download.text

    # Single enqueue, persisted state mirrors the payload.
    assert runner.pending() == 1
    persisted = json.loads(
        runner.store.paths(job_id).job_json.read_text(encoding="utf-8")
    )
    assert persisted["status"] == "queued"
    assert persisted["stage"] is None
    assert persisted["percent"] == 0
    assert persisted["failed_unit_count"] == 0
    assert persisted["error"] is None


@pytest.mark.parametrize("status", ["queued", "running", "cancelling", "succeeded"])
def test_non_retryable_status_409_without_enqueue_or_side_effects(api_client, status):
    client, runner, _, _ = api_client
    job_id = "job-{0}".format(status)
    seed_job(runner.store, job_id, status=status, stage="tts", percent=55)
    before_state = json.loads(
        runner.store.paths(job_id).job_json.read_text(encoding="utf-8")
    )
    before_events = _raw_events(job_id, runner.store)

    response = client.post("/api/jobs/{0}/retry".format(job_id))

    assert_error(response, 409, "job_not_retryable")
    assert runner.pending() == 0
    after_state = json.loads(
        runner.store.paths(job_id).job_json.read_text(encoding="utf-8")
    )
    assert after_state == before_state
    assert _raw_events(job_id, runner.store) == before_events


def test_missing_job_is_404_job_not_found(api_client):
    client, runner, _, _ = api_client
    assert_error(client.post("/api/jobs/no-such-job/retry"), 404, "job_not_found")
    assert runner.pending() == 0


def test_invalid_job_id_keeps_existing_400(api_client):
    client, runner, _, _ = api_client
    assert_error(client.post("/api/jobs/a%5Cb/retry"), 400, "invalid_job_id")
    assert runner.pending() == 0


# ------------------------------------------------------- idempotence/race ---


def test_double_click_second_call_is_409_and_queues_once(api_client):
    client, runner, _, _ = api_client
    seed_job(runner.store, "job-double", status="failed", stage="tts", percent=30)

    first = client.post("/api/jobs/job-double/retry")
    assert first.status_code == 200, first.text
    second = client.post("/api/jobs/job-double/retry")

    assert_error(second, 409, "job_not_retryable")
    assert runner.pending() == 1, "a second click must never double-queue"
    assert first.json()["status"] == "queued"


def test_concurrent_retry_allows_exactly_one_200_and_one_enqueue(api_client):
    client, runner, _, _ = api_client
    seed_job(runner.store, "job-race", status="failed", stage="tts", percent=30)
    barrier = threading.Barrier(2)
    results = []
    errors = []

    def fire():
        try:
            barrier.wait(timeout=10)
            results.append(client.post("/api/jobs/job-race/retry").status_code)
        except BaseException as exc:  # noqa: BLE001 - surfaced as a test failure
            errors.append(repr(exc))

    threads = [threading.Thread(target=fire) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not errors, errors
    assert sorted(results) == [200, 409]
    assert runner.pending() == 1


# --------------------------------------------------- work/stage_state keep ---


def test_retry_clears_cancel_flag_but_keeps_work_and_stage_state(api_client):
    client, runner, _, _ = api_client
    job_id = "job-resume"
    seed_job(runner.store, job_id, status="failed", stage="stage1", percent=50,
             error={"code": "stage1_failed", "message": "synthetic"})
    paths = runner.store.paths(job_id)
    (paths.work / "cancel.flag").write_text("cancel requested\n", encoding="utf-8")
    stage_state = {"stages": {"asr": {"size": 10, "sha256": "a" * 64}}}
    runner.store.save_stage_state(job_id, stage_state)
    manifest = paths.work / "tts" / "clips" / "manifest.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text('{"units": []}\n', encoding="utf-8")
    transcript = paths.work / "asr" / "transcript.json"
    transcript.parent.mkdir(parents=True, exist_ok=True)
    transcript.write_text("{}\n", encoding="utf-8")

    response = client.post("/api/jobs/{0}/retry".format(job_id))

    assert response.status_code == 200, response.text
    assert not (paths.work / "cancel.flag").exists(), "retry must clear cancel.flag"
    assert runner.store.load_stage_state(job_id)["stages"] == stage_state["stages"]
    assert manifest.read_text(encoding="utf-8") == '{"units": []}\n'
    assert transcript.read_text(encoding="utf-8") == "{}\n"


# ----------------------------------------------------------- events/sse ---


def test_retry_appends_events_only_and_replay_keeps_old_events(api_client):
    client, runner, _, _ = api_client
    job_id = "job-events"
    seed_job(runner.store, job_id, status="failed", stage="tts", percent=99,
             error=FAILED_ERROR)
    before_bytes = _raw_events(job_id, runner.store)
    before_events = runner.store.events(job_id)
    assert before_events and before_events[-1]["payload"]["status"] == "failed"

    response = client.post("/api/jobs/{0}/retry".format(job_id))
    assert response.status_code == 200, response.text

    after_bytes = _raw_events(job_id, runner.store)
    assert after_bytes.startswith(before_bytes), "events.jsonl must only be appended"
    assert after_bytes.count(b"\n") == before_bytes.count(b"\n") + 1

    events = runner.store.events(job_id)
    assert events[: len(before_events)] == before_events, "old events are byte-stable"
    seqs = [event["seq"] for event in events]
    assert seqs == sorted(set(seqs)), "seq strictly increases, no reuse"
    newest = events[-1]
    assert set(newest["payload"]) == PAYLOAD_FIELDS
    assert newest["payload"]["status"] == "queued"
    assert newest["payload"]["stage"] is None
    assert newest["payload"]["percent"] == 0
    assert newest["payload"]["failed_unit_count"] == 0
    assert newest["payload"]["error"] is None
    # Trigger time lives in the appended event (§7.5 replay source), not the payload.
    assert isinstance(newest.get("ts"), str) and newest["ts"]
    # §7.5 full replay (no Last-Event-ID) sees the old terminal event *and* the
    # new queued event; SSE payload shape stays exactly §7.2.
    replayed_statuses = [event["payload"]["status"] for event in events]
    assert "queued" in replayed_statuses
    assert "failed" in replayed_statuses and replayed_statuses[-1] == "queued"
