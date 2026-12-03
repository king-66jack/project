"""T-003 item 1: upload validation, 202 and pre-persistence 507."""

from __future__ import annotations

import json
from collections import namedtuple

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")


def assert_error(response, status):
    assert response.status_code == status
    body = response.json()
    assert set(body) == {"code", "message"}
    assert isinstance(body["code"], str) and body["code"]
    assert isinstance(body["message"], str) and body["message"]


def test_upload_returns_202_and_default_odette(api_client):
    client, runner, root, _ = api_client
    response = client.post("/api/jobs", files={"video": ("lesson.mp4", b"fake mp4", "video/mp4")})
    assert response.status_code == 202
    assert set(response.json()) == {"id", "status"}
    assert response.json()["status"] == "queued"
    job_id = response.json()["id"]
    state = runner.status(job_id)
    assert state.voice_id == "voice_odette"
    assert state.status == "queued"
    paths = runner.store.paths(job_id)
    assert paths.job_json.is_file() and paths.events_jsonl.is_file()
    assert (paths.input / "lesson.mp4").read_bytes() == b"fake mp4"
    assert runner.pending() == 1


def test_explicit_voice_is_persisted(api_client):
    client, runner, _, _ = api_client
    response = client.post(
        "/api/jobs",
        files={"video": ("lesson.mp4", b"fake", "video/mp4")},
        data={"voice_id": "voice_odette"},
    )
    assert response.status_code == 202
    assert runner.status(response.json()["id"]).voice_id == "voice_odette"


@pytest.mark.parametrize("files,data", [
    ({"voice": ("lesson.mp4", b"fake", "video/mp4")}, {}),
    ({"video": ("lesson.txt", b"fake", "text/plain")}, {}),
    ({"video": ("lesson.mp4", b"", "video/mp4")}, {}),
    ({"video": ("lesson.mp4", b"fake", "video/mp4")}, {"voice_id": "not-a-voice"}),
])
def test_invalid_uploads_return_400_without_job(api_client, files, data):
    client, _, root, _ = api_client
    assert_error(client.post("/api/jobs", files=files, data=data), 400)
    assert not root.exists() or not list(root.iterdir())


def test_malformed_multipart_returns_400(api_client):
    client, _, root, _ = api_client
    response = client.post("/api/jobs", content=b"not a multipart body", headers={"content-type": "multipart/form-data"})
    assert_error(response, 400)
    assert not root.exists() or not list(root.iterdir())


def test_disk_precheck_507_creates_no_job_directory(api_client, monkeypatch):
    client, _, root, _ = api_client
    from api import storage

    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(storage.shutil, "disk_usage", lambda path: usage(100, 100, 1))
    response = client.post("/api/jobs", files={"video": ("lesson.mp4", b"fake", "video/mp4")})
    assert_error(response, 507)
    assert response.json()["code"] == "insufficient_disk"
    assert not root.exists()


def test_query_has_exact_seven_fields_and_artifact_urls(api_client):
    client, runner, _, _ = api_client
    from api_helpers import seed_job

    seed_job(runner.store)
    payload = client.get("/api/jobs/job-api").json()
    # DESIGN §7.2 + 2026-12-05 增补：7 字段，``failed_unit_count`` 缺省 0。
    assert set(payload) == {
        "id", "status", "stage", "percent", "failed_unit_count", "error", "artifacts"}
    assert payload["id"] == "job-api"
    assert payload["status"] == "succeeded"
    assert payload["percent"] == 100
    assert payload["failed_unit_count"] == 0
    assert payload["error"] is None
    assert [item["kind"] for item in payload["artifacts"]] == ["video", "bilingual_srt", "zh_srt", "wav"]
    assert all(set(item) == {"kind", "url"} for item in payload["artifacts"])
    assert payload["artifacts"][0]["url"] == "/api/jobs/job-api/artifacts/video"
    assert_error(client.get("/api/jobs/missing"), 404)


def test_unified_405_and_500_error_bodies(api_client):
    client, runner, _, application = api_client
    assert_error(client.put("/api/voices"), 405)
    paths = runner.store.paths("broken").ensure()
    paths.job_json.write_text("{broken json", encoding="utf-8")
    response = client.get("/api/jobs/broken")
    assert_error(response, 500)
    assert response.json()["code"] == "job_state_invalid"

    class BrokenRunner:
        def status(self, job_id):
            raise RuntimeError("injected crash")

    from api.deps import get_runner_service
    application.dependency_overrides[get_runner_service] = lambda: BrokenRunner()
    response = client.get("/api/jobs/anything")
    assert_error(response, 500)
    assert response.json()["code"] == "internal_error"
