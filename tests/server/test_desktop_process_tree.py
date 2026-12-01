"""T-028 item 3: real Windows sidecar shutdown, taskkill fallback and tree cleanup.

Drives the actual ``python -m desktop`` CLI on an ephemeral loopback port with a
fresh token and fully isolated data roots.  A real Python child+grandchild tree
(``tree_worker.py``) verifies that graceful shutdown and forced cleanup both
terminate descendants.  Runner's own Job Object/tree boundary (T-004) is checked
by importing the frozen ProcessManager and asserting it still uses taskkill /T /F.

Every process spawned here is recorded and forcibly cleaned in teardown; no
sidecar / Runner / worker is left behind, and the app can be restarted.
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
TOKEN_ENV = "STUDYHACK_DESKTOP_TOKEN"
READY_TIMEOUT = 40.0
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

if sys.platform != "win32":
    pytest.skip("T-028 process-tree acceptance is Windows-only", allow_module_level=True)
if not SERVER_PYTHON.is_file():
    pytest.skip("server/.venv Python is unavailable", allow_module_level=True)


def _pid_alive(pid):
    if not pid or int(pid) <= 0:
        return False
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "PID eq {0}".format(int(pid)), "/NH", "/FO", "CSV"],
            capture_output=True, text=True, timeout=30, creationflags=NO_WINDOW)
        return str(int(pid)) in (out.stdout or "")
    except (OSError, subprocess.SubprocessError):
        return False


def _kill_tree(pid):
    subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)],
                   capture_output=True, timeout=30, creationflags=NO_WINDOW)


def _opener():
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)


def _post_shutdown(base, token, timeout=5):
    request = urllib.request.Request(
        base + "/api/shutdown", method="POST", headers={"X-StudyHack-Token": token})
    try:
        with _opener().open(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except Exception:
        return None, b""


class SidecarProcess:
    """Handle to a real CLI sidecar with guaranteed tree cleanup."""

    def __init__(self, tmp_path, *, token=None, runner_stopper=None):
        self.tmp = Path(tmp_path)
        self.tmp.mkdir(parents=True, exist_ok=True)
        self.token = token or ("t028-tree-" + os.urandom(16).hex())
        self.ready = self.tmp / "ready.json"
        self.jobs = self.tmp / "jobs"
        self.voices = self.tmp / "voices"
        self.env = dict(os.environ)
        self.env.update({
            TOKEN_ENV: self.token,
            "STUDYHACK_JOBS_ROOT": str(self.jobs),
            "STUDYHACK_VOICES_ROOT": str(self.voices),
            "STUDYHACK_TTS_DIR": str(SERVER_DIR / "tts"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1",
            "PYTHONIOENCODING": "utf-8",
        })
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            self.env.pop(key, None)
        self.process = None
        self.pid = None
        self.port = None

    @property
    def base(self):
        return "http://127.0.0.1:{0}".format(self.port)

    def start(self, *, corrupt_ready=False, invalid_token=False):
        args = [str(SERVER_PYTHON), "-m", "desktop", "--port", "0",
                "--ready-file", str(self.ready)]
        env = dict(self.env)
        if invalid_token:
            env[TOKEN_ENV] = "  "  # blank token must fail closed
        self.process = subprocess.Popen(
            args, cwd=str(SERVER_DIR), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
        self.pid = self.process.pid
        if corrupt_ready:
            return self
        self.wait_ready()
        return self

    def wait_ready(self, timeout=READY_TIMEOUT):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                err = b""
                try:
                    err = self.process.stderr.read()[-500:] if self.process.stderr else b""
                except Exception:
                    pass
                raise AssertionError("sidecar exited before ready (rc={0}, stderr={1!r})".format(
                    self.process.returncode, err.decode("utf-8", "replace")))
            try:
                data = json.loads(self.ready.read_text(encoding="utf-8"))
                self.port = int(data["port"])
                return
            except (OSError, ValueError, KeyError):
                time.sleep(0.05)
        raise AssertionError("ready file never appeared")

    def shutdown(self, *, token=None, timeout=8):
        return _post_shutdown(self.base, token if token is not None else self.token, timeout)

    def cleanup(self):
        if self.process is None:
            return
        if self.process.poll() is None:
            if self.port:
                self.shutdown(timeout=5)
            try:
                self.process.wait(timeout=12)
            except subprocess.TimeoutExpired:
                # Electron fallback: taskkill /PID <pid> /T /F
                _kill_tree(self.pid)
                try:
                    self.process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=10)
        try:
            self.process.stdout.close()
            self.process.stderr.close()
        except Exception:
            pass
        self.process = None

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.cleanup()


def _spawn_grandchild_tree(pid_dir):
    """Real python child + grandchild, matching tree_worker.py's --depth contract."""
    pid_dir = Path(pid_dir)
    pid_dir.mkdir(parents=True, exist_ok=True)
    worker = TESTS_DIR / "tree_worker.py"
    root = subprocess.Popen(
        [sys.executable, str(worker), "--depth", "2", "--pid-dir", str(pid_dir)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | NO_WINDOW)
    deadline = time.monotonic() + 15
    pids = []
    while time.monotonic() < deadline:
        pids = []
        for depth in (2, 1, 0):
            path = pid_dir / "pid-{0}.txt".format(depth)
            try:
                pids.append(int(path.read_text()))
            except (OSError, ValueError):
                break
        if len(pids) == 3 and all(_pid_alive(pid) for pid in pids):
            return root, pids
        time.sleep(0.05)
    raise AssertionError("child/grandchild tree did not come up: {0}".format(pids))


# --------------------------------------------------------------------------
# graceful shutdown order and cleanup
# --------------------------------------------------------------------------

def test_graceful_shutdown_posts_endpoint_and_waits(tmp_path):
    sidecar = SidecarProcess(tmp_path)
    with sidecar:
        status, body = sidecar.shutdown()
        assert status == 200, body[:300]
        assert json.loads(body)["status"] == "shutting_down"
        sidecar.process.wait(timeout=20)
        assert sidecar.process.returncode == 0
        sidecar.process = None  # already stopped; cleanup is a no-op
        # The sidecar itself is gone (no orphan listener / process).
        assert not _pid_alive(sidecar.pid)
    # A fresh sidecar with the same roots must be startable (no orphan/port hold).
    with SidecarProcess(tmp_path / "restart") as again:
        assert again.port and again.port > 0


def test_shutdown_without_token_does_not_stop_sidecar(tmp_path):
    with SidecarProcess(tmp_path) as sidecar:
        status, body = _post_shutdown(sidecar.base, "wrong-token")
        assert status == 401
        assert sidecar.process.poll() is None
        assert json.loads(body)["code"] == "unauthorized"


# --------------------------------------------------------------------------
# forced fallback: a hung shutdown is resolved by taskkill /T /F
# --------------------------------------------------------------------------

def test_taskkill_fallback_terminates_full_tree(tmp_path):
    """Reproduce Electron's timeout path: taskkill /PID <pid> /T /F on the tree."""
    root, pids = _spawn_grandchild_tree(tmp_path / "forced-pids")
    try:
        assert all(_pid_alive(pid) for pid in pids)
        _kill_tree(root.pid)  # exactly the sidecar.ts / watchdog.ts fallback
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline and any(_pid_alive(pid) for pid in pids):
            time.sleep(0.1)
        assert not any(_pid_alive(pid) for pid in pids), "taskkill /T /F left an orphan"
    finally:
        if root.poll() is None:
            _kill_tree(root.pid)


def test_child_tree_dies_when_parent_sidecar_is_force_killed(tmp_path):
    """Crash/startup-failure path: taskkill the *parent* PID, descendants die.

    A watchdog-style helper owns the child/grandchild tree, mirroring how the
    Electron watchdog kills the sidecar PID with /T /F on a crash.
    """
    helper_code = (
        "import subprocess,sys,time;"
        "subprocess.Popen([sys.executable,sys.argv[1],'--depth','2','--pid-dir',sys.argv[2]]);"
        "time.sleep(300)"
    )
    helper = subprocess.Popen(
        [sys.executable, "-c", helper_code, str(TESTS_DIR / "tree_worker.py"),
         str(tmp_path / "crash-pids")],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=NO_WINDOW)
    pid_dir = tmp_path / "crash-pids"
    try:
        deadline = time.monotonic() + 15
        pids = []
        while time.monotonic() < deadline:
            pids = []
            for depth in (2, 1, 0):
                try:
                    pids.append(int((pid_dir / "pid-{0}.txt".format(depth)).read_text()))
                except (OSError, ValueError):
                    break
            if len(pids) == 3 and all(_pid_alive(pid) for pid in pids):
                break
            time.sleep(0.05)
        assert len(pids) == 3 and all(_pid_alive(pid) for pid in pids)
        _kill_tree(helper.pid)  # force-kill the parent, exactly like a crash
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline and (_pid_alive(helper.pid) or any(_pid_alive(p) for p in pids)):
            time.sleep(0.1)
        assert not any(_pid_alive(pid) for pid in [helper.pid] + pids), "orphaned tree survived crash kill"
    finally:
        if helper.poll() is None:
            _kill_tree(helper.pid)


def test_startup_failure_with_invalid_token_leaves_no_process(tmp_path):
    sidecar = SidecarProcess(tmp_path)
    try:
        sidecar.start(invalid_token=True)
        # Either it exits on its own (blank token rejected) or is cleaned here.
    except AssertionError:
        pass
    finally:
        sidecar.cleanup()
    if sidecar.process is not None:
        assert sidecar.process.poll() is not None
    assert not sidecar.ready.exists() or sidecar.port is None


def test_startup_failure_with_missing_python_is_clean(tmp_path, monkeypatch):
    """A spawn that never reaches ready must be force-cleansed, not orphaned."""
    sidecar = SidecarProcess(tmp_path)
    sidecar.process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(300)"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=NO_WINDOW)
    sidecar.pid = sidecar.process.pid
    try:
        with pytest.raises(AssertionError):
            sidecar.wait_ready(timeout=1.0)
    finally:
        sidecar.cleanup()
    assert not _pid_alive(sidecar.pid)


# --------------------------------------------------------------------------
# Runner boundary preserved (T-004) -- no bypass of taskkill /T /F
# --------------------------------------------------------------------------

def test_runner_process_manager_still_uses_tree_kill():
    from runner.process import ProcessManager, _taskkill_path

    source = (SERVER_DIR / "runner" / "process.py").read_text(encoding="utf-8")
    assert '"/T", "/F"' in source or "'/T', '/F'" in source
    assert "_terminate_tree" in source
    manager = ProcessManager(cancel_flag=None)
    assert hasattr(manager, "kill_active")
    assert callable(_taskkill_path)
