"""T-019 formal real-Chrome dual-viewport regression under pytest."""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SERVER_PYTHON = ROOT / "server" / ".venv" / "Scripts" / "python.exe"

pytestmark = pytest.mark.skipif(
    os.environ.get("STUDYHACK_RUN_CHROME") != "1",
    reason="set STUDYHACK_RUN_CHROME=1 for the real Chrome regression",
)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_http(url, process, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise AssertionError(f"server exited {process.returncode}: {url}")
        try:
            with urllib.request.urlopen(url, timeout=1) as response:
                if response.status == 200:
                    return
        except Exception:
            pass
        time.sleep(0.1)
    raise AssertionError(f"server did not become ready: {url}")


def test_real_chrome_three_views_long_subtitles_demo_and_delete(frontend_build):
    subprocess.run([str(SERVER_PYTHON), str(ROOT / "tests" / "e2e" / "seed_phase2_browser.py")],
                   cwd=str(ROOT), check=True, capture_output=True, text=True, timeout=60)
    api_port, web_port = free_port(), free_port()
    fixture = ROOT / "tests" / "e2e" / ".tmp" / "phase2_browser"
    dist = ROOT / "tests" / "web" / ".tmp" / "build_workspace" / "web" / "dist"
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1",
               STUDYHACK_JOBS_ROOT=str(fixture / "jobs"),
               STUDYHACK_VOICES_ROOT=str(fixture / "voices"))
    api = subprocess.Popen([
        str(SERVER_PYTHON), "-m", "uvicorn", "app:app", "--app-dir", str(ROOT / "server"),
        "--host", "127.0.0.1", "--port", str(api_port), "--log-level", "warning",
    ], cwd=str(ROOT / "server"), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    web = subprocess.Popen([
        str(SERVER_PYTHON), str(ROOT / "tests" / "e2e" / "browser_proxy.py"),
        "--backend-port", str(api_port), "--port", str(web_port), "--root", str(dist),
    ], cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait_http(f"http://127.0.0.1:{api_port}/api/voices", api)
        wait_http(f"http://127.0.0.1:{web_port}/", web)
        result = subprocess.run([
            "node", str(ROOT / "tests" / "e2e" / "chrome_phase2.mjs"),
        ], cwd=str(ROOT), env=dict(env, PHASE2_BASE_URL=f"http://127.0.0.1:{web_port}"),
           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240)
        assert result.returncode == 0, result.stdout + result.stderr
        assert '"status": "PASS"' in result.stdout
    finally:
        for process in (web, api):
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
