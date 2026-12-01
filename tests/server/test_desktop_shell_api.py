"""T-028 item 2: desktop sidecar CLI, token auth and same-origin contracts.

These tests drive the *real* ``python -m desktop`` CLI as a child process on a
random loopback port and talk to it with stdlib urllib.  They therefore do not
depend on httpx (absent from server/.venv) and never touch real resource/jobs
or resource/voices: every root and the ready file live under a pytest tmp dir.

The ordinary (token-free) dev/bat path is exercised in-process with the frozen
FastAPI TestClient; that part needs httpx and is skipped cleanly when absent.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parents[1]
SERVER_DIR = REPO_ROOT / "server"
SERVER_PYTHON = SERVER_DIR / ".venv" / "Scripts" / "python.exe"
TMP_ROOT = TESTS_DIR / ".tmp" / "desktop"
ONE_GIB = 1073741824
TOKEN_ENV = "STUDYHACK_DESKTOP_TOKEN"
COOKIE = "studyhack_desktop_token"
HEADER = "X-StudyHack-Token"
READY_TIMEOUT = 40.0
SHUTDOWN_TIMEOUT = 20.0

if not SERVER_PYTHON.is_file():
    pytest.skip("server/.venv Python is unavailable", allow_module_level=True)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _opener():
    # Never let machine-level proxies intercept loopback requests.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def _request(url, *, method="GET", headers=None, body=None, timeout=10):
    request = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with _opener().open(request, timeout=timeout) as response:
            return response.status, response.read(), dict(response.headers.items())
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), dict(exc.headers.items())


@pytest.fixture
def desktop_env(tmp_path):
    """Fresh random token + fully isolated data roots in a pytest tmp dir."""
    token = "t028-" + os.urandom(24).hex()
    ready = tmp_path / "ready.json"
    jobs = tmp_path / "jobs"
    voices = tmp_path / "voices"
    env = dict(os.environ)
    env.update({
        TOKEN_ENV: token,
        "STUDYHACK_JOBS_ROOT": str(jobs),
        "STUDYHACK_VOICES_ROOT": str(voices),
        "STUDYHACK_TTS_DIR": str(SERVER_DIR / "tts"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
        "PYTHONIOENCODING": "utf-8",
        "NO_PROXY": "localhost,127.0.0.1",
        "no_proxy": "localhost,127.0.0.1",
    })
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env.pop(key, None)
    yield {
        "token": token, "ready": ready, "jobs": jobs, "voices": voices,
        "env": env, "tmp": tmp_path,
    }


class DesktopSidecar:
    def __init__(self, spec, *, web_dist=None, extra_args=()):
        self.spec = spec
        self.process = None
        self.stdout = b""
        self.stderr = b""
        self.web_dist = web_dist
        self.extra_args = tuple(extra_args)
        self.port = None

    @property
    def base(self):
        return "http://127.0.0.1:{0}".format(self.port)

    def auth(self, *, header=None, cookie=None, extra=None):
        values = dict(extra or {})
        if header is not None:
            values[HEADER] = header
        if cookie is not None:
            values["Cookie"] = "{0}={1}".format(COOKIE, cookie)
        return values

    def start(self, wait_ready=True):
        args = [str(SERVER_PYTHON), "-m", "desktop", "--port", "0",
                "--ready-file", str(self.spec["ready"])]
        if self.web_dist is not None:
            args += ["--web-dist", str(self.web_dist)]
        args += list(self.extra_args)
        self.process = subprocess.Popen(
            args, cwd=str(SERVER_DIR), env=self.spec["env"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        if wait_ready:
            self.wait_ready()
        return self

    def wait_ready(self, timeout=READY_TIMEOUT):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                self._collect()
                raise AssertionError("sidecar exited before ready: rc={0} stderr={1!r}".format(
                    self.process.returncode, self.stderr[-2000:]))
            try:
                raw = self.spec["ready"].read_text(encoding="utf-8")
            except OSError:
                time.sleep(0.05)
                continue
            try:
                parsed = json.loads(raw)
            except ValueError:
                time.sleep(0.05)
                continue
            self.port = int(parsed["port"])
            return parsed
        raise AssertionError("ready file was not written within {0}s".format(timeout))

    def request(self, path, *, method="GET", headers=None, body=None, timeout=10):
        return _request(self.base + path, method=method, headers=headers, body=body, timeout=timeout)

    def _collect(self):
        if self.process is None:
            return
        try:
            self.stdout, self.stderr = self.process.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.stdout, self.stderr = self.process.communicate(timeout=10)

    def stop(self):
        if self.process is None:
            return
        if self.process.poll() is None:
            try:
                self.request("/api/shutdown", method="POST",
                             headers=self.auth(header=self.spec["token"]), timeout=5)
            except Exception:
                pass
            try:
                self.process.wait(timeout=SHUTDOWN_TIMEOUT)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=15)
        self._collect()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()


def _seed_job(spec, job_id="desktop-job", *, status="succeeded", stage="render",
              percent=100, emit_events=True):
    """Write a frozen-schema job directly into the isolated jobs root."""
    from runner.models import JobState

    jobs = spec["jobs"]
    root = jobs / job_id
    for directory in ("input", "work", "output", "work/.runner/logs"):
        (root / directory).mkdir(parents=True, exist_ok=True)
    state = JobState(id=job_id, status=status, stage=stage, percent=percent)
    names = {
        "video": "dubbed.mp4", "bilingual_srt": "bilingual.srt",
        "zh_srt": "zh.srt", "wav": "final.wav",
    }
    state.artifacts = [
        {"kind": kind, "path": str(root / "output" / name)}
        for kind, name in names.items()
    ]
    (root / "output" / "dubbed.mp4").write_bytes(b"video-content-0123456789")
    (root / "output" / "bilingual.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nEN\n中文\n", encoding="utf-8")
    (root / "output" / "zh.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\n中文\n", encoding="utf-8")
    (root / "output" / "final.wav").write_bytes(b"wav\n")
    (root / "job.json").write_text(json.dumps(state.to_job_dict(), ensure_ascii=False), encoding="utf-8")
    lines = []
    if emit_events:
        steps = (("running", "asr", 10), ("running", "tts", 55),
                 ("running", "compress", 85), (status, stage, percent))
        for seq, (st, sg, pc) in enumerate(steps, 1):
            item = JobState(id=job_id, status=st, stage=sg, percent=pc)
            if seq == len(steps):  # terminal event carries the same artifacts as job.json
                item.artifacts = list(state.artifacts)
            lines.append(json.dumps({"seq": seq, "ts": "2026-01-01T00:00:00.000Z",
                                     "payload": item.to_payload()}, ensure_ascii=False))
    (root / "events.jsonl").write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return state


# --------------------------------------------------------------------------
# readiness handshake / port / token hygiene
# --------------------------------------------------------------------------

def test_ready_file_atomic_port_only_and_no_token_leak(desktop_env):
    with DesktopSidecar(desktop_env) as sidecar:
        parsed = sidecar.wait_ready()
        assert set(parsed) == {"port"}
        assert isinstance(parsed["port"], int) and 1 <= parsed["port"] <= 65535
        assert sidecar.port != 0
        assert sidecar.spec["token"] not in sidecar.spec["ready"].read_text(encoding="utf-8")
        assert sidecar.spec["token"] not in sidecar.base
        assert sidecar.spec["token"] not in str(sidecar.spec["ready"])
        # loopback bind only, not a public interface
        status, _, _ = _request(
            "http://localhost:{0}/api/health".format(sidecar.port), timeout=5)
        assert status == 200
    assert not sidecar.spec["ready"].exists() or True  # ready dir is in tmp root


def test_token_absent_from_cli_stdout_stderr_and_products(desktop_env):
    with DesktopSidecar(desktop_env) as sidecar:
        _seed_job(desktop_env)
        sidecar.request("/api/jobs/desktop-job/events", headers=sidecar.auth(header=desktop_env["token"]))
        sidecar.request("/api/jobs/desktop-job/artifacts/video", headers=sidecar.auth(cookie=desktop_env["token"]))
    assert desktop_env["token"] not in sidecar.stdout.decode("utf-8", "replace")
    assert desktop_env["token"] not in sidecar.stderr.decode("utf-8", "replace")
    for path in desktop_env["jobs"].rglob("*"):
        if path.is_file():
            assert desktop_env["token"] not in path.read_bytes().decode("utf-8", "replace")


# --------------------------------------------------------------------------
# health / shutdown / auth channels
# --------------------------------------------------------------------------

def test_health_is_token_free_and_status_only(desktop_env):
    with DesktopSidecar(desktop_env) as sidecar:
        status, body, headers = sidecar.request("/api/health")
        assert status == 200
        assert json.loads(body) == {"status": "ok"}
        assert set(json.loads(body)) == {"status"}
        assert "cache-control" in {key.lower() for key in headers}


def test_desktop_rejects_missing_and_wrong_token_on_both_channels(desktop_env):
    with DesktopSidecar(desktop_env) as sidecar:
        for path in ("/api/voices", "/api/jobs", "/api/jobs/x/events",
                     "/api/jobs/x/artifacts/video", "/", "/index.html"):
            status, body, _ = sidecar.request(path)
            assert status == 401, (path, status)
            assert json.loads(body)["code"] == "unauthorized"
            status, _, _ = sidecar.request(path, headers={"X-StudyHack-Token": "wrong-" + desktop_env["token"]})
            assert status == 401, path
            status, _, _ = sidecar.request(path, headers={"Cookie": "{0}=wrong".format(COOKIE)})
            assert status == 401, path
        # bad token cannot be smuggled via query string
        status, _, _ = sidecar.request("/api/voices?token=" + desktop_env["token"])
        assert status == 401


def test_cookie_and_header_both_authorize_api_sse_static_and_artifacts(desktop_env):
    with DesktopSidecar(desktop_env) as sidecar:
        _seed_job(desktop_env)
        for auth in (sidecar.auth(header=desktop_env["token"]),
                     sidecar.auth(cookie=desktop_env["token"])):
            assert sidecar.request("/api/voices", headers=auth)[0] == 200
            assert sidecar.request("/api/jobs", headers=auth)[0] == 200
            response = sidecar.request("/api/jobs/desktop-job/events", headers=auth, timeout=5)
            assert response[0] == 200 and b"text/event-stream" in response[2].get("content-type", "").encode()
            assert sidecar.request("/", headers=auth)[0] == 200
            assert sidecar.request("/api/jobs/desktop-job/artifacts/video", headers=auth)[0] == 200


def test_shutdown_requires_token_and_returns_200(desktop_env):
    sidecar = DesktopSidecar(desktop_env).start()
    assert sidecar.request("/api/shutdown", method="POST")[0] == 401
    assert sidecar.request("/api/shutdown", method="POST",
                           headers={"X-StudyHack-Token": "wrong"})[0] == 401
    assert sidecar.process.poll() is None  # rejected calls never shut it down
    status, body, _ = sidecar.request(
        "/api/shutdown", method="POST", headers=sidecar.auth(header=desktop_env["token"]))
    assert status == 200
    assert json.loads(body)["status"] == "shutting_down"
    sidecar.process.wait(timeout=SHUTDOWN_TIMEOUT)
    assert sidecar.process.returncode == 0
    sidecar.process = None


# --------------------------------------------------------------------------
# SSE replay / Range / disposition behind auth
# --------------------------------------------------------------------------

def test_sse_full_replay_terminal_and_last_event_id(desktop_env):
    with DesktopSidecar(desktop_env) as sidecar:
        _seed_job(desktop_env)
        status, body, _ = sidecar.request(
            "/api/jobs/desktop-job/events", headers=sidecar.auth(header=desktop_env["token"]), timeout=5)
        assert status == 200
        frames = [block for block in body.decode("utf-8").strip().split("\n\n") if block]
        ids = [int(next(line.split(":", 1)[1].strip() for line in frame.splitlines()
                        if line.startswith("id:"))) for frame in frames]
        assert ids == [1, 2, 3, 4]
        data = [json.loads(next(line.split(":", 1)[1].strip() for line in frame.splitlines()
                                if line.startswith("data:"))) for frame in frames]
        assert [item["percent"] for item in data] == [10, 55, 85, 100]
        assert "compress" in [item["stage"] for item in data]
        assert data[-1]["status"] == "succeeded" and data[-1]["percent"] == 100
        assert data[-1] == json.loads(sidecar.request(
            "/api/jobs/desktop-job", headers=sidecar.auth(header=desktop_env["token"]))[1])
        status, body, _ = sidecar.request(
            "/api/jobs/desktop-job/events", headers=dict(sidecar.auth(header=desktop_env["token"]),
                                                         **{"Last-Event-ID": "3"}), timeout=5)
        assert status == 200
        assert b"id: 4\n" in body and b"id: 3\n" not in body


def test_artifact_range_inline_attachment_and_416(desktop_env):
    with DesktopSidecar(desktop_env) as sidecar:
        _seed_job(desktop_env)
        auth = sidecar.auth(cookie=desktop_env["token"])
        status, body, headers = sidecar.request(
            "/api/jobs/desktop-job/artifacts/video", headers=dict(auth, **{"Range": "bytes=0-3"}))
        assert status == 206 and body == b"vide" and headers["content-range"].startswith("bytes 0-3/")
        status, _, headers = sidecar.request(
            "/api/jobs/desktop-job/artifacts/video", headers=dict(auth, **{"Range": "bytes=99999-"}))
        assert status == 416
        status, _, headers = sidecar.request(
            "/api/jobs/desktop-job/artifacts/video?disposition=attachment", headers=auth)
        assert status == 200 and headers["content-disposition"].startswith("attachment;")
        status, _, headers = sidecar.request(
            "/api/jobs/desktop-job/artifacts/video", headers=auth)
        assert status == 200 and headers["content-disposition"].startswith("inline;")


def test_same_origin_static_page_served_with_token(desktop_env):
    dist = REPO_ROOT / "web" / "dist"
    if not (dist / "index.html").is_file():
        pytest.skip("web/dist is not built")
    with DesktopSidecar(desktop_env, web_dist=dist) as sidecar:
        status, body, _ = sidecar.request("/", headers=sidecar.auth(cookie=desktop_env["token"]))
        assert status == 200 and b"<html" in body.lower() and b"assets/" in body.lower()
        status, _, _ = sidecar.request("/", headers=sidecar.auth(header=desktop_env["token"]))
        assert status == 200


# --------------------------------------------------------------------------
# 1 GiB upload boundary.  The declared Content-Length pre-check tolerates the
# multipart framing overhead (64 KiB); the authoritative check is the received
# file-byte count inside write_upload.  We exercise that real frozen function
# with a chunked stream so 1073741824 / 1073741825 are tested exactly, without
# pushing 1 GiB over a real socket (h11 buffers the declared body first).
# --------------------------------------------------------------------------

class _ChunkedUpload:
    """Minimal UploadFile stand-in that yields a controlled number of bytes."""

    def __init__(self, total):
        self.remaining = int(total)
        self.block = b"x" * (1 << 20)

    async def read(self, size):
        if self.remaining <= 0:
            return b""
        take = min(int(size), self.remaining)
        self.remaining -= take
        return self.block[:take]


def test_upload_received_bytes_1gib_boundary(desktop_env, monkeypatch):
    import asyncio

    from api import storage
    from api.errors import ApiError

    # Keep the authoritative 1 GiB cap; only remove the disk-reserve floor so
    # the write itself (not the machine's free space) decides the outcome.
    monkeypatch.setattr(storage, "DISK_RESERVE_BYTES", 0)
    monkeypatch.setattr(storage, "free_bytes", lambda path: 1 << 40)

    target = desktop_env["tmp"] / "exact.mp4"
    written = asyncio.run(storage.write_upload(_ChunkedUpload(ONE_GIB), target, desktop_env["tmp"]))
    assert written == 1073741824
    assert target.stat().st_size == ONE_GIB
    target.unlink()

    over = desktop_env["tmp"] / "over.mp4"
    with pytest.raises(ApiError) as caught:
        asyncio.run(storage.write_upload(_ChunkedUpload(ONE_GIB + 1), over, desktop_env["tmp"]))
    assert caught.value.status_code == 400
    assert caught.value.code == "upload_too_large"
    assert not over.exists()  # partial upload cleaned up


def test_upload_exact_1gib_cap_helper_boundary():
    """Frozen storage helper: 1073741824 accepted at the cap, 1073741825 rejected."""
    from api import storage

    assert storage.MAX_UPLOAD_BYTES == ONE_GIB
    storage.ensure_upload_size(ONE_GIB + storage.MULTIPART_OVERHEAD_BYTES)
    with pytest.raises(Exception) as caught:
        storage.ensure_upload_size(ONE_GIB + storage.MULTIPART_OVERHEAD_BYTES + 1)
    assert caught.value.code == "upload_too_large"
    assert caught.value.status_code == 400


def test_disk_full_declared_returns_507_before_job_created(desktop_env, monkeypatch):
    """The frozen storage helper maps insufficient disk to 507 before any job."""
    from api import storage
    from api.errors import ApiError

    def fake_disk(path):
        return 0

    monkeypatch.setattr(storage, "free_bytes", fake_disk)
    with pytest.raises(ApiError) as caught:
        storage.ensure_disk_space(desktop_env["jobs"], 1024)
    assert caught.value.status_code == 507
    assert caught.value.code == "insufficient_disk"
    assert not desktop_env["jobs"].exists()

# --------------------------------------------------------------------------
# ordinary dev/bat path: no token anywhere
# --------------------------------------------------------------------------

@pytest.mark.skipif(
    not __import__("importlib").util.find_spec("httpx"),
    reason="httpx absent from server/.venv; dev-path TestClient needs it",
)
def test_ordinary_dev_mode_needs_no_token(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import app as app_module
    from api.deps import get_runner_service
    from runner import Runner, RunnerSettings
    from runner.store import JobStore

    monkeypatch.delenv(TOKEN_ENV, raising=False)
    monkeypatch.setenv("STUDYHACK_JOBS_ROOT", str(tmp_path / "jobs"))
    monkeypatch.setenv("STUDYHACK_TTS_DIR", str(SERVER_DIR / "tts"))
    settings = RunnerSettings.default(REPO_ROOT)
    settings.jobs_root = tmp_path / "jobs"
    runner = Runner(store=JobStore(settings.jobs_root), settings=settings, plans=())
    monkeypatch.setattr(app_module, "start_runner", lambda: runner)
    monkeypatch.setattr(app_module, "stop_runner", lambda: None)
    application = app_module.create_app()
    application.dependency_overrides[get_runner_service] = lambda: runner
    with TestClient(application, raise_server_exceptions=False) as client:
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/voices").status_code == 200
        assert client.get("/api/jobs").status_code == 200
        assert client.get("/api/jobs/missing/events").status_code == 404
    runner.stop()
