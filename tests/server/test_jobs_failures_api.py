"""T-061/T-063: ``GET /api/jobs/{id}/failures`` (DESIGN §7.10, three shapes).

The route is read-only: it never appends an event, never rewrites ``job.json``
and never exposes ``failures.json`` as a downloadable artifact.  A missing or
corrupt list is a normal 200 ``status="none"``; only a missing *job* is 404.
"""

from __future__ import annotations

import json

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from api_helpers import seed_job

FAILURES_FIELDS = {"schema_version", "status", "failed_unit_count", "units",
                   "video", "generated_at"}
UNIT_KEYS = {"unit_id", "status", "violations", "retries", "fallback_text"}

UNITS = [
    {"unit_id": "unit_0156", "status": "failed",
     "violations": [{"check": "number_coverage", "level": "error"}],
     "retries": 2, "fallback_text": "A client sends a request"},
    {"unit_id": "unit_0157", "status": "failed",
     "violations": [{"check": "term_coverage", "level": "error"}],
     "retries": 1, "fallback_text": "to the server"},
]


def failures_path(store, job_id, stage="asr", stem="source"):
    return store.paths(job_id).stage_dir(stage) / "refine" / stem / "translate" / "failures.json"


def write_failures(store, job_id, payload, *, stage="asr", stem="source"):
    path = failures_path(store, job_id, stage, stem)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


# ------------------------------------------------------------- the shapes ---


def test_completed_partial_shape_is_field_exact_and_verbatim(api_client):
    client, runner, _, _ = api_client
    seed_job(runner.store, "job-partial", status="completed_partial", percent=100,
             failed_unit_count=2)
    write_failures(runner.store, "job-partial", {
        "schema_version": 1,
        "status": "completed_partial",
        "video": "lesson.mp4",
        "failed_unit_count": 2,
        "units": UNITS,
        "generated_at": "2026-12-06T10:00:00.000000Z",
    })

    response = client.get("/api/jobs/job-partial/failures")

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == FAILURES_FIELDS
    assert body["schema_version"] == 1
    assert body["status"] == "completed_partial"
    assert body["failed_unit_count"] == 2
    assert body["video"] == "lesson.mp4"
    assert body["generated_at"] == "2026-12-06T10:00:00.000000Z"
    assert body["units"] == UNITS, "units 逐条透传，不得增删字段"
    assert all(UNIT_KEYS <= set(unit) for unit in body["units"])


def test_systemic_job_returns_the_systemic_shape(api_client):
    client, runner, _, _ = api_client
    seed_job(runner.store, "job-systemic", status="failed", stage="stage1", percent=40,
             error={"code": "translation_systemic", "message": "5 consecutive unit failures"})
    write_failures(runner.store, "job-systemic", {
        "schema_version": 1,
        "status": "systemic",
        "video": "lesson.mp4",
        "failed_unit_count": len(UNITS),
        "units": UNITS,
        "generated_at": "2026-12-06T10:00:00Z",
    })

    body = client.get("/api/jobs/job-systemic/failures").json()

    assert set(body) == FAILURES_FIELDS
    assert body["status"] == "systemic"
    assert body["failed_unit_count"] == len(UNITS)
    assert body["units"] == UNITS
    # §7.10 is read-only: the failed job's payload keeps its systemic code.
    job = client.get("/api/jobs/job-systemic").json()
    assert job["error"]["code"] == "translation_systemic"
    assert "units" not in job, "失败明细不得混入 §7.2 payload"


def test_missing_failures_json_is_the_none_shape_not_an_error(api_client):
    client, runner, _, _ = api_client
    seed_job(runner.store, "job-succeeded")

    response = client.get("/api/jobs/job-succeeded/failures")

    assert response.status_code == 200, response.text
    assert response.json() == {
        "schema_version": 1,
        "status": "none",
        "failed_unit_count": 0,
        "units": [],
        "video": None,
        "generated_at": None,
    }


def test_corrupt_failures_json_is_the_none_shape(api_client):
    client, runner, _, _ = api_client
    for index, blob in enumerate(("{broken json", "[1, 2, 3]", "\ufeff", "")):
        job_id = "job-corrupt-{0}".format(index)
        seed_job(runner.store, job_id, status="completed_partial", failed_unit_count=1)
        path = failures_path(runner.store, job_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(blob, encoding="utf-8")
        response = client.get("/api/jobs/{0}/failures".format(job_id))
        assert response.status_code == 200, (blob, response.text)
        body = response.json()
        assert set(body) == FAILURES_FIELDS
        assert body["status"] == "none", (blob, body)
        assert body["failed_unit_count"] == 0
        assert body["units"] == []


def test_cancelled_job_reports_the_neutral_shape_not_completed_partial(api_client):
    """T-061/T-067：中途落盘的 failures.json 不得把 cancelled 作业报成部分完成。

    ``translate.py`` 每失败一个单元就重写 ``failures.json``（``status`` 已写
    ``completed_partial``）。用户在翻译中途取消时，清单里的 status 描述的是
    *清单*，不是作业终态——端点必须以 ``job.json`` 的当前状态为准。
    """
    client, runner, _, _ = api_client
    for index, status in enumerate(("cancelled", "cancelling", "queued", "running")):
        job_id = "job-midflight-{0}".format(index)
        seed_job(runner.store, job_id, status=status, stage="asr", percent=12,
                 failed_unit_count=len(UNITS))
        write_failures(runner.store, job_id, {
            "schema_version": 1, "status": "completed_partial",
            "video": "lesson.mp4", "failed_unit_count": len(UNITS),
            "units": UNITS, "generated_at": "2026-12-06T10:00:00.000000Z"})

        response = client.get("/api/jobs/{0}/failures".format(job_id))

        assert response.status_code == 200, response.text
        body = response.json()
        assert set(body) == FAILURES_FIELDS
        assert body["status"] == "none", (status, body)
        assert body["failed_unit_count"] == 0
        assert body["units"] == []
        assert body["video"] is None and body["generated_at"] is None


def test_failed_job_still_passes_the_list_status_through(api_client):
    """``failed``（systemic）与 ``completed_partial`` 是清单的两个归属状态。"""
    client, runner, _, _ = api_client
    seed_job(runner.store, "job-failed-partial", status="failed", stage="stage1",
             percent=40, failed_unit_count=1,
             error={"code": "translation_failed", "message": "unit level"})
    write_failures(runner.store, "job-failed-partial", {
        "schema_version": 1, "status": "completed_partial", "units": UNITS[:1],
        "failed_unit_count": 1, "video": "lesson.mp4"})

    body = client.get("/api/jobs/job-failed-partial/failures").json()

    assert body["status"] == "completed_partial"
    assert body["failed_unit_count"] == 1
    assert body["units"] == UNITS[:1]


def test_unknown_status_is_normalised_to_a_frozen_value(api_client):
    client, runner, _, _ = api_client
    seed_job(runner.store, "job-unknown-status", status="completed_partial",
             failed_unit_count=1)
    # A list with units and a non-frozen status must not 500 or leak the value.
    write_failures(runner.store, "job-unknown-status", {
        "schema_version": 1, "status": "weird", "units": UNITS})
    body = client.get("/api/jobs/job-unknown-status/failures").json()
    assert body["status"] == "completed_partial"
    assert body["failed_unit_count"] == len(UNITS)
    assert body["video"] is None and body["generated_at"] is None

    seed_job(runner.store, "job-empty-weird", status="failed", failed_unit_count=0)
    write_failures(runner.store, "job-empty-weird", {
        "schema_version": 1, "status": "weird", "units": []})
    body = client.get("/api/jobs/job-empty-weird/failures").json()
    assert body["status"] == "none"
    assert body["failed_unit_count"] == 0
    assert body["units"] == []


def test_newest_failures_json_wins(api_client):
    client, runner, _, _ = api_client
    seed_job(runner.store, "job-two-refines", status="completed_partial",
             failed_unit_count=2)
    old = write_failures(runner.store, "job-two-refines", {
        "schema_version": 1, "status": "completed_partial", "units": UNITS[:1],
        "video": "old.mp4"}, stage="asr", stem="source")
    new = write_failures(runner.store, "job-two-refines", {
        "schema_version": 1, "status": "completed_partial", "units": UNITS,
        "video": "new.mp4"}, stage="stage1", stem="source")
    import os

    os.utime(old, (1_000_000, 1_000_000))
    os.utime(new, (2_000_000, 2_000_000))

    body = client.get("/api/jobs/job-two-refines/failures").json()

    assert body["video"] == "new.mp4"
    assert body["failed_unit_count"] == 2
    assert body["units"] == UNITS


# ------------------------------------------------------------------ errors ---


def test_missing_job_is_404_job_not_found(api_client):
    client, _, _, _ = api_client
    response = client.get("/api/jobs/no-such-job/failures")
    assert response.status_code == 404, response.text
    assert set(response.json()) == {"code", "message"}
    assert response.json()["code"] == "job_not_found"


def test_invalid_job_id_keeps_the_frozen_400(api_client):
    client, _, _, _ = api_client
    response = client.get("/api/jobs/a%5Cb/failures")
    assert response.status_code == 400, response.text
    assert response.json()["code"] == "invalid_job_id"


# --------------------------------------------------------------- read-only ---


def test_endpoint_is_read_only_for_job_json_and_events(api_client):
    client, runner, _, _ = api_client
    seed_job(runner.store, "job-readonly", status="completed_partial", percent=100,
             failed_unit_count=2)
    write_failures(runner.store, "job-readonly", {
        "schema_version": 1, "status": "completed_partial", "units": UNITS})
    paths = runner.store.paths("job-readonly")
    before_job = paths.job_json.read_bytes()
    before_events = paths.events_jsonl.read_bytes()
    before_failures = failures_path(runner.store, "job-readonly").read_bytes()

    for _ in range(3):
        assert client.get("/api/jobs/job-readonly/failures").status_code == 200

    assert paths.job_json.read_bytes() == before_job
    assert paths.events_jsonl.read_bytes() == before_events
    assert failures_path(runner.store, "job-readonly").read_bytes() == before_failures
    # Still not a downloadable artifact kind (§7.6 unchanged).
    kinds = [item["kind"] for item in client.get("/api/jobs/job-readonly").json()["artifacts"]]
    assert "failures" not in kinds
    assert client.get("/api/jobs/job-readonly/artifacts/failures").status_code in (404, 400)
