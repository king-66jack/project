"""Explicit T-019 uploaded-voice real smoke; no mock or old output reuse."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SERVER_PYTHON = ROOT / "server" / ".venv" / "Scripts" / "python.exe"

pytestmark = pytest.mark.skipif(
    os.environ.get("STUDYHACK_RUN_UPLOADED_VOICE_SMOKE") != "1",
    reason="set STUDYHACK_RUN_UPLOADED_VOICE_SMOKE=1 for the real uploaded-voice model chain",
)


def test_uploaded_voice_real_runner_smoke():
    result = subprocess.run([
        str(SERVER_PYTHON), str(ROOT / "tests" / "e2e" / "uploaded_voice_real_smoke.py"),
    ], cwd=str(ROOT), env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1500)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "T019_REAL_EVIDENCE=" in result.stdout
