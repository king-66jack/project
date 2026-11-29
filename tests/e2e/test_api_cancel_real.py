"""Opt-in real API cancellation against an already running isolated backend.

    STUDYHACK_RUN_REAL_CANCEL=1 STUDYHACK_API_BASE_URL=http://127.0.0.1:8000 \
    STUDYHACK_BACKEND_PID=<pid> STUDYHACK_JOBS_ROOT=<tests/.../jobs> \
      server/asr/.venv/Scripts/python.exe -m pytest -q -s \
      tests/e2e/test_api_cancel_real.py

Only the short smoke30 input is used. Evidence stays under tests/.real_t007/.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "workspace" / "smoke30" / "input" / "smoke30.mp4"
TERMINAL = {"succeeded", "failed", "cancelled"}

pytestmark = pytest.mark.skipif(
    os.environ.get("STUDYHACK_RUN_REAL_CANCEL") != "1",
    reason="set STUDYHACK_RUN_REAL_CANCEL=1 for real API process-tree cancellation",
)


def _descendants(pid: int) -> list[int]:
    psutil = pytest.importorskip("psutil")
    try:
        root = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return []
    result = []
    for proc in root.children(recursive=True):
        try:
            if proc.is_running():
                result.append(proc.pid)
        except psutil.NoSuchProcess:
            pass
    return result


def _alive(pid: int) -> bool:
    psutil = pytest.importorskip("psutil")
    try:
        proc = psutil.Process(pid)
        return proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def _wait(client, predicate, timeout: float):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.1)
    raise TimeoutError("condition did not become true within %.1fs" % timeout)


def test_real_api_cancel_kills_inference_tree_and_runner_continues():
    httpx = pytest.importorskip("httpx")
    base_url = os.environ["STUDYHACK_API_BASE_URL"].rstrip("/")
    backend_pid = int(os.environ["STUDYHACK_BACKEND_PID"])
    jobs_root = Path(os.environ["STUDYHACK_JOBS_ROOT"]).resolve()
    assert ROOT / "tests" in jobs_root.parents, jobs_root
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:8]
    evidence_path = ROOT / "tests" / ".real_t007" / ("api_cancel_" + run_id + ".json")
    evidence = {"run_id": run_id, "base_url": base_url, "backend_pid": backend_pid,
                "jobs_root": str(jobs_root), "jobs": []}

    with httpx.Client(trust_env=False, timeout=60.0) as client:
        for attempt in range(2):
            with SOURCE.open("rb") as source:
                created = client.post(base_url + "/api/jobs", files={
                    "video": (SOURCE.name, source, "video/mp4")},
                    data={"voice_id": "voice_odette"})
            assert created.status_code == 202, created.text
            job_id = created.json()["id"]
            row = {"job_id": job_id}

            def running_asr_with_child():
                payload = client.get(base_url + "/api/jobs/" + job_id).json()
                pids = _descendants(backend_pid)
                if payload.get("status") == "running" and payload.get("stage") == "asr" and pids:
                    return payload, pids
                return None

            payload, pids = _wait(client, running_asr_with_child, timeout=120)
            row["stage_before_cancel"] = payload["stage"]
            row["tree_pids_before_cancel"] = pids
            row["commands"] = []
            for pid in pids:
                try:
                    row["commands"].append(psutil_process_cmdline(pid))
                except Exception as exc:
                    row["commands"].append({"pid": pid, "error": str(exc)})
            response = client.post(base_url + f"/api/jobs/{job_id}/cancel")
            assert response.status_code == 200, response.text
            assert response.json()["status"] in {"cancelling", "cancelled"}

            def terminal():
                return client.get(base_url + "/api/jobs/" + job_id).json()

            final = _wait(client, lambda: (lambda p: p if p.get("status") in TERMINAL else None)(terminal()),
                          timeout=60)
            assert final["status"] == "cancelled", final
            _wait(client, lambda: all(not _alive(pid) for pid in pids), timeout=30)
            row["final_payload"] = final
            row["tree_pids_alive_after_cancel"] = [pid for pid in pids if _alive(pid)]
            assert not row["tree_pids_alive_after_cancel"]
            job_dir = jobs_root / job_id
            row["cancel_flag"] = (job_dir / "work" / "cancel.flag").is_file()
            assert row["cancel_flag"]
            events = [json.loads(line) for line in
                      (job_dir / "events.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
            row["last_seq"] = events[-1]["seq"]
            row["terminal_event_equals_get"] = events[-1]["payload"] == final
            assert row["terminal_event_equals_get"]
            evidence["jobs"].append(row)
            # The second submission must reach a real child stage, proving the
            # single Runner worker remains usable after cancellation.
            if attempt == 0:
                continue

    evidence["status"] = "passed"
    evidence_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print("T007_REAL_CANCEL_EVIDENCE=" + json.dumps(evidence, ensure_ascii=False))


def psutil_process_cmdline(pid: int) -> dict:
    psutil = pytest.importorskip("psutil")
    try:
        proc = psutil.Process(pid)
        return {"pid": pid, "name": proc.name(), "cmdline": proc.cmdline()}
    except psutil.NoSuchProcess:
        return {"pid": pid, "already_exited": True}
