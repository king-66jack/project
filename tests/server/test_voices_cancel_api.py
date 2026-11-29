"""T-003 item 4: Odette catalogue and server-owned cancellation."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")


def test_voice_catalogue_contains_default_odette(api_client):
    client, _, _, _ = api_client
    response = client.get("/api/voices")
    assert response.status_code == 200
    payload = response.json()
    assert set(payload) == {"default_voice_id", "voices"}
    assert payload["default_voice_id"] == "voice_odette"
    odette = next(item for item in payload["voices"] if item["id"] == "voice_odette")
    assert odette == {"id": "voice_odette", "name": "Odette", "default": True, "kind": "builtin"}
    assert all(set(item) == {"id", "name", "default", "kind"} for item in payload["voices"])
    assert all(item["kind"] in {"builtin", "uploaded"} for item in payload["voices"])


def test_cancel_queued_returns_status_and_writes_flag(api_client):
    client, runner, _, _ = api_client
    state = runner.store.create("queued", voice_id="voice_odette")
    response = client.post("/api/jobs/queued/cancel")
    assert response.status_code == 200
    assert response.json() == {"status": "cancelled"}
    assert runner.store.paths("queued").cancel_flag.is_file()
    assert runner.status("queued").status == "cancelled"


def test_cancel_unknown_and_terminal_conflict(api_client):
    client, runner, _, _ = api_client
    response = client.post("/api/jobs/missing/cancel")
    assert response.status_code == 404
    assert set(response.json()) == {"code", "message"}
    for status in ("succeeded", "failed", "cancelled"):
        runner.store.create(status, voice_id="voice_odette")
        current = runner.store.load(status)
        current.status = status
        runner.store.save(current)
        response = client.post("/api/jobs/{0}/cancel".format(status))
        assert response.status_code == 409
        assert set(response.json()) == {"code", "message"}


def test_api_process_import_does_not_load_models():
    code = (
        "import sys; sys.path.insert(0, 'server'); import app; "
        "heavy=[m for m in ('torch','transformers','cosyvoice','silero_vad','cv2') if m in sys.modules]; "
        "assert not heavy, heavy"
    )
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=str(__import__("pathlib").Path(__file__).resolve().parents[2]),
        env=env, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
