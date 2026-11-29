"""T-003 item 3: four-kind file service, Range, disposition and path jail."""

from __future__ import annotations

import urllib.parse

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")


def test_four_kinds_range_and_disposition(api_client):
    client, runner, _, _ = api_client
    from api_helpers import seed_job

    seed_job(runner.store)
    for kind in ("video", "bilingual_srt", "zh_srt", "wav"):
        response = client.get("/api/jobs/job-api/artifacts/{0}".format(kind))
        assert response.status_code == 200
        assert response.headers["content-disposition"].startswith("inline;")
        assert response.content
    response = client.get("/api/jobs/job-api/artifacts/wav", headers={"Range": "bytes=0-3"})
    assert response.status_code == 206
    assert response.content == b"wav\n"
    assert response.headers["content-range"].startswith("bytes 0-3/")
    response = client.get("/api/jobs/job-api/artifacts/video?disposition=attachment")
    assert response.status_code == 200
    assert response.headers["content-disposition"].startswith("attachment;")


def test_rfc5987_unicode_filename(api_client):
    client, runner, _, _ = api_client
    from api_helpers import seed_job

    seed_job(runner.store, artifacts=False)
    target = runner.store.paths("job-api").output / "双语 长文件名.srt"
    target.write_text("1\n00:00:00,000 --> 00:00:01,000\nEnglish\n中文\n", encoding="utf-8")
    state = runner.store.load("job-api")
    state.artifacts = [{"kind": "bilingual_srt", "path": str(target)}]
    runner.store.save(state)
    header = client.get("/api/jobs/job-api/artifacts/bilingual_srt").headers["content-disposition"]
    assert "filename*=UTF-8''" in header
    encoded = header.split("filename*=UTF-8''", 1)[1]
    assert urllib.parse.unquote(encoded) == target.name


def test_invalid_kind_disposition_and_unready_conflict(api_client):
    client, runner, _, _ = api_client
    from api_helpers import seed_job

    seed_job(runner.store, "queued", status="queued", stage=None, percent=0, artifacts=False)
    for url in (
        "/api/jobs/queued/artifacts/private",
        "/api/jobs/queued/artifacts/video?disposition=sideways",
    ):
        response = client.get(url)
        assert response.status_code == 400
        assert set(response.json()) == {"code", "message"}
    response = client.get("/api/jobs/queued/artifacts/video")
    assert response.status_code == 409
    assert set(response.json()) == {"code", "message"}


def test_terminal_unregistered_missing_and_traversal_are_404(api_client, tmp_path):
    client, runner, _, _ = api_client
    from api_helpers import seed_job

    seed_job(runner.store, "terminal", artifacts=False)
    assert client.get("/api/jobs/terminal/artifacts/video").status_code == 404
    missing = runner.store.paths("terminal").output / "missing.mp4"
    state = runner.store.load("terminal")
    state.artifacts = [{"kind": "video", "path": str(missing)}]
    runner.store.save(state)
    assert client.get("/api/jobs/terminal/artifacts/video").status_code == 404

    outside = tmp_path / "outside-secret.txt"
    outside.write_text("secret", encoding="utf-8")
    state.artifacts = [{"kind": "video", "path": str(outside)}]
    runner.store.save(state)
    response = client.get("/api/jobs/terminal/artifacts/video")
    assert response.status_code == 404
    assert response.content != b"secret"
    escaped = "/api/jobs/terminal/artifacts/%2e%2e%2f%2e%2e%2foutside-secret.txt"
    assert client.get(escaped).status_code == 404
    assert client.get("/api/jobs/missing/artifacts/video").status_code == 404
