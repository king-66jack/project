"""Upload cap acceptance: declared and streamed bodies, cleanup and ordering."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVER_DIR = REPO_ROOT / "server"
DEFAULT_CAP = 1 << 30
DEFAULT_OVERHEAD = 64 * 1024


def assert_upload_too_large(response):
    assert response.status_code == 400
    body = response.json()
    assert set(body) == {"code", "message"}
    assert body["code"] == "upload_too_large"
    assert isinstance(body["message"], str) and body["message"]


def assert_no_jobs(root):
    assert not root.exists() or list(root.iterdir()) == []
    assert list(root.rglob("*.upload.tmp")) == []


def configure_small_cap(monkeypatch, cap=4096):
    from api import storage

    monkeypatch.setattr(storage, "MAX_UPLOAD_BYTES", cap)
    monkeypatch.setattr(storage, "MULTIPART_OVERHEAD_BYTES", DEFAULT_OVERHEAD)
    monkeypatch.setattr(storage, "DISK_RESERVE_BYTES", 0)
    monkeypatch.setattr(storage, "free_bytes", lambda path: 1 << 40)
    return storage


def test_default_cap_and_declared_body_boundary():
    from api import storage
    from api.errors import ApiError

    assert storage.MAX_UPLOAD_BYTES == DEFAULT_CAP
    assert storage.MULTIPART_OVERHEAD_BYTES == DEFAULT_OVERHEAD
    boundary = DEFAULT_CAP + DEFAULT_OVERHEAD
    storage.ensure_upload_size(boundary)
    with pytest.raises(ApiError) as caught:
        storage.ensure_upload_size(boundary + 1)
    assert caught.value.status_code == 400
    assert caught.value.code == "upload_too_large"


def test_content_length_over_cap_returns_400_before_jobs_root_exists(api_client, monkeypatch):
    client, _, root, _ = api_client
    storage = configure_small_cap(monkeypatch)
    body = b"x" * (storage.max_request_bytes() + 1)
    response = client.post(
        "/api/jobs",
        content=body,
        headers={
            "content-length": str(len(body)),
            "content-type": "multipart/form-data; boundary=declared-over-cap",
        },
    )
    assert_upload_too_large(response)
    assert not root.exists()


def test_streamed_file_over_cap_cleans_job_and_upload_tmp(api_client, monkeypatch):
    client, runner, root, _ = api_client
    configure_small_cap(monkeypatch)
    response = client.post(
        "/api/jobs",
        files={"video": ("lesson.mp4", b"x" * 4097, "video/mp4")},
    )
    assert_upload_too_large(response)
    assert_no_jobs(root)
    assert runner.pending() == 0


def test_underreported_content_length_is_rechecked_while_streaming(api_client, monkeypatch):
    client, runner, root, _ = api_client
    configure_small_cap(monkeypatch)
    boundary = "underreported-length"
    body = (
        (
            '--{0}\r\nContent-Disposition: form-data; name="video"; '
            'filename="lesson.mp4"\r\nContent-Type: video/mp4\r\n\r\n'
        ).format(boundary).encode("ascii")
        + b"x" * 4097
        + ("\r\n--{0}--\r\n".format(boundary)).encode("ascii")
    )
    response = client.post(
        "/api/jobs",
        content=iter([body]),
        headers={
            "content-length": "1",
            "content-type": "multipart/form-data; boundary={0}".format(boundary),
        },
    )
    assert_upload_too_large(response)
    assert_no_jobs(root)
    assert runner.pending() == 0


@pytest.mark.parametrize("size", [4095, 4096], ids=["below-cap", "exact-cap"])
def test_file_at_or_below_cap_returns_202_with_identical_bytes(api_client, monkeypatch, size):
    client, runner, root, _ = api_client
    configure_small_cap(monkeypatch)
    payload = (b"0123456789abcdef" * 256)[:size]
    response = client.post(
        "/api/jobs",
        files={"video": ("lesson.mp4", payload, "video/mp4")},
    )
    assert response.status_code == 202
    assert set(response.json()) == {"id", "status"}
    assert response.json()["status"] == "queued"
    job_id = response.json()["id"]
    paths = runner.store.paths(job_id)
    assert (paths.input / "lesson.mp4").read_bytes() == payload
    assert (paths.input / "lesson.mp4").stat().st_size == size
    assert list(root.rglob("*.upload.tmp")) == []
    assert runner.pending() == 1


def test_oversize_precedes_disk_full_check(api_client, monkeypatch):
    client, _, root, _ = api_client
    storage = configure_small_cap(monkeypatch)
    disk_checks = []

    def disk_full(path):
        disk_checks.append(path)
        return 0

    monkeypatch.setattr(storage, "free_bytes", disk_full)
    body = b"x" * (storage.max_request_bytes() + 1)
    response = client.post(
        "/api/jobs",
        content=body,
        headers={
            "content-length": str(len(body)),
            "content-type": "multipart/form-data; boundary=oversize-before-disk",
        },
    )
    assert_upload_too_large(response)
    assert not root.exists()
    assert disk_checks == []


@pytest.mark.parametrize(
    "configured,expected",
    [(None, DEFAULT_CAP), ("8192", 8192)],
    ids=["default-1GiB", "env-override"],
)
def test_upload_cap_environment_configuration(configured, expected):
    env = dict(os.environ)
    env.pop("STUDYHACK_MAX_UPLOAD_BYTES", None)
    env.pop("STUDYHACK_UPLOAD_OVERHEAD_BYTES", None)
    if configured is not None:
        env["STUDYHACK_MAX_UPLOAD_BYTES"] = configured
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(SERVER_DIR), env.get("PYTHONPATH")) if part
    )
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from api import storage; "
            "print(storage.MAX_UPLOAD_BYTES); print(storage.max_request_bytes())",
        ],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert [int(value) for value in result.stdout.split()] == [
        expected,
        expected + DEFAULT_OVERHEAD,
    ]
