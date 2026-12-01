"""T-035 runtime bootstrap verification -- dry-run / injected fakes only.

Nothing here installs 26 GB, creates a venv or downloads a model: every
subprocess / network / disk primitive is replaced with an in-test fake.  The
tests read the real executor contract (plan, consent, progress, disk pre-flight,
torch probe, sha256, resumability) so a product regression is still caught.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

import runtime_bootstrap as rb


def _plan(tmp_path, steps=("runtime_server",)):
    return rb.build_plan(
        project_root=tmp_path / "project",
        data_directory=tmp_path / "data",
        runtime_root=tmp_path / "runtime",
        python_exe=Path(sys.executable),
        steps=steps,
    )


def _bootstrap(tmp_path, events, *, free=lambda p: 100 * rb.GIB, prober=None):
    return rb.RuntimeBootstrap(
        Path(sys.executable),
        tmp_path / "data",
        runtime_root=tmp_path / "runtime",
        project_root=tmp_path / "project",
        emit=events.append,
        run_id="verify-run",
        log_path=tmp_path / "trace.jsonl",
        pip_retries=1,
        free_bytes_getter=free,
        prober=prober or (lambda url: {"url": url, "command": "HTTP HEAD " + url,
                                      "reachable": True, "detail": "HTTP 200", "elapsed_ms": 1}),
    )


def test_plan_is_read_only_and_pins_mirrors(tmp_path):
    plan = _plan(tmp_path, ("runtime_server", "runtime_asr", "model_asr"))
    assert plan["read_only"] is True
    assert plan["requires_consent"] is True
    assert plan["executable"] is True
    assert plan["index_url"] == "https://pypi.tuna.tsinghua.edu.cn/simple"
    assert plan["hf_endpoint"] == "https://hf-mirror.com"
    commands = "\n".join(c for entry in plan["steps"] for c in entry["commands"])
    assert "--index-url https://pypi.tuna.tsinghua.edu.cn/simple" in commands
    assert "HF_ENDPOINT=https://hf-mirror.com" in commands
    assert "download-then-compute" in json.dumps(plan, ensure_ascii=False)


def test_consent_gate_blocks_without_accepted(tmp_path, monkeypatch, capsys):
    plan = _plan(tmp_path)
    with pytest.raises(rb.ConsentError) as exc:
        rb.check_consent(plan["plan_id"], False, plan["plan_id"])
    assert exc.value.code == "consent_not_accepted"

    def forbidden(*args, **kwargs):  # no subprocess may start before consent
        raise AssertionError("subprocess started before consent")

    monkeypatch.setattr(rb.subprocess, "run", forbidden)
    code = rb.main([
        "--install", "--plan-id", plan["plan_id"],
        "--data-dir", str(tmp_path / "data"),
        "--runtime-root", str(tmp_path / "runtime"),
        "--project-root", str(tmp_path / "project"),
        "--python", str(Path(sys.executable)),
        "--steps", "runtime_server",
    ])
    last = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert code == 2
    assert last == {"event": "error", "payload": {
        "code": "consent_not_accepted",
        "message": rb.ConsentError("x", "y").as_dict()["message"],
    }} or (last["event"] == "error" and last["payload"]["code"] == "consent_not_accepted")
    assert not (tmp_path / "runtime").exists()


def test_consent_rejects_mismatched_plan(tmp_path):
    plan = _plan(tmp_path)
    for supplied, code in (("", "plan_id_missing"), ("plan-deadbeef", "plan_id_mismatch")):
        with pytest.raises(rb.ConsentError) as exc:
            rb.check_consent(supplied, True, plan["plan_id"])
        assert exc.value.code == code


def test_progress_events_are_monotonic_and_frozen_shape(tmp_path, monkeypatch):
    events = []
    bs = _bootstrap(tmp_path, events)
    steps = ("runtime_server", "runtime_asr")

    def fake_install(self, step_id, tracker=None):
        tracker.step_start(step_id, "start")
        tracker.step_progress(step_id, 0.25, "25%")
        tracker.step_progress(step_id, 0.5, "50%")
        tracker.step_done(step_id, "done")
        return {"step_id": step_id, "status": "ok"}

    monkeypatch.setattr(rb.RuntimeBootstrap, "install_venv", fake_install)
    result = rb.InstallRun(bs, _plan(tmp_path, steps)).execute(steps)
    assert result["status"] == "succeeded"
    payloads = [e["payload"] for e in events if e["event"] == "progress"]
    assert len(payloads) >= 8
    keys = {"run_id", "step_id", "step_index", "step_total", "phase", "percent", "message"}
    assert all(set(p) == keys for p in payloads)
    assert all(p["phase"] in ("start", "progress", "done", "error") for p in payloads)
    assert [p["percent"] for p in payloads] == sorted(p["percent"] for p in payloads)
    assert [p["step_index"] for p in payloads] == sorted(p["step_index"] for p in payloads)
    assert {p["step_total"] for p in payloads} == {len(steps)}
    assert all(1 <= p["step_index"] <= p["step_total"] for p in payloads)
    log_lines = [json.loads(line) for line in (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
    assert all(e["event"] == "progress" for e in log_lines if e["event"] == "progress")


def test_disk_insufficient_fails_before_any_subprocess(tmp_path, monkeypatch):
    events = []
    bs = _bootstrap(tmp_path, events, free=lambda p: 0)
    plan = _plan(tmp_path)

    def forbidden(*args, **kwargs):
        raise AssertionError("subprocess started despite insufficient disk")

    monkeypatch.setattr(rb.subprocess, "run", forbidden)
    result = rb.InstallRun(bs, plan).execute(("runtime_server",))
    assert result["status"] == "failed"
    assert result["code"] == "disk_insufficient"
    assert result["executed"] is False
    assert result["retryable"] is True
    assert not (tmp_path / "runtime" / "server").exists()
    errors = [e["payload"] for e in events if e["event"] == "progress" and e["payload"]["phase"] == "error"]
    assert errors and "磁盘空间不足" in errors[0]["message"]


def test_disk_checks_separate_volumes_independently():
    paths = {"runtime_server": Path("C:/studyhack/runtime/server"),
             "model_asr": Path("D:/studyhack/models")}
    free_map = {Path("C:\\"): 100 * rb.GIB, Path("D:\\"): 1}
    result = rb.check_disk_for(paths, tuple(paths), lambda p: free_map.get(p, 100 * rb.GIB))
    assert result["ok"] is False
    assert len(result["volumes"]) == 2
    assert [f["steps"] for f in result["failures"]] == [["model_asr"]]
    assert "D:" in rb.describe_disk_failure(result)


def test_torch_probe_falls_back_only_after_all_candidates_fail(tmp_path):
    seen = []

    def unreachable(url):
        seen.append(url)
        return {"url": url, "command": "HTTP HEAD " + url + " (timeout=8s)",
                "reachable": False, "detail": "URLError", "elapsed_ms": 1}

    fallback = rb.probe_torch_index(("https://mirror-a", "https://mirror-b"), prober=unreachable)
    assert seen == ["https://mirror-a", "https://mirror-b"]
    assert fallback["fallback"] is True
    assert fallback["index_url"] == rb.DEFAULT_PYPI_INDEX
    assert fallback["extra_index_url"] == "https://pypi.tuna.tsinghua.edu.cn/simple"
    assert all(set(p) == {"url", "command", "reachable", "detail", "elapsed_ms"}
               for p in fallback["probes"])

    reachable = rb.probe_torch_index(
        ("https://mirror-a", "https://mirror-b"),
        prober=lambda url: {"url": url, "command": "HTTP HEAD " + url,
                           "reachable": True, "detail": "HTTP 200", "elapsed_ms": 1},
    )
    assert reachable["fallback"] is False
    assert reachable["index_url"] == "https://mirror-a"
    assert len(reachable["probes"]) == 1

    events = []
    bs = _bootstrap(tmp_path, events, prober=unreachable)
    resolved = bs.torch_index("runtime_asr")
    assert resolved["index_url"] == rb.DEFAULT_PYPI_INDEX
    assert resolved["fallback"] is True
    assert len(resolved["probes"]) == len(rb.TORCH_INDEX_CANDIDATES)
    audit = (tmp_path / "trace.jsonl").read_text(encoding="utf-8")
    assert "torch_index_probe" in audit and "download.pytorch.org/whl/cu124" in audit


def test_manifest_sha256_is_computed_from_local_bytes(tmp_path):
    sample = tmp_path / "blob.bin"
    sample.write_bytes(b"abc" * 100)
    digest, size = rb.sha256_file(sample)
    assert digest == hashlib.sha256(b"abc" * 100).hexdigest()
    assert size == 300
    files = [{"path": "blob.bin", "size": size, "sha256": digest, "purpose": "weights"}]
    manifest = rb.build_model_manifest(tmp_path, "org/repo", "https://hf-mirror.com", files)
    assert manifest["files"][0]["sha256"] == digest
    assert "实算" in manifest["verification"]
    assert all(f["sha256"] != "TODO" for f in manifest["files"])


def test_pip_failure_is_retryable_and_completed_step_is_skipped(tmp_path, monkeypatch):
    events = []
    bs = _bootstrap(tmp_path, events)
    bs.pip_retries = 0
    calls = []

    def fake_run(args, **kwargs):
        calls.append([str(a) for a in args])
        if "-m" in args and "pip" in args:
            return subprocess.CompletedProcess(args, 1, "", "simulated pip failure")
        return subprocess.CompletedProcess(args, 0, "{}", "")

    def fake_create_venv(self, step_id):
        path = self._venv_python(step_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
        return path

    monkeypatch.setattr(rb, "_run", fake_run)
    monkeypatch.setattr(rb.RuntimeBootstrap, "create_venv", fake_create_venv)
    steps = ("runtime_server", "runtime_asr")
    plan = _plan(tmp_path, steps)
    failed = rb.InstallRun(bs, plan).execute(steps)
    assert failed["status"] == "failed"
    assert failed["code"] == "pip_install_failed"
    assert failed["retryable"] is True
    assert any("https://pypi.tuna.tsinghua.edu.cn/simple" in " ".join(c) for c in calls)
    assert any(e["payload"]["phase"] == "error" for e in events if e["event"] == "progress")

    # A completed step carries a fingerprint + working import probe and is skipped.
    bs2 = _bootstrap(tmp_path, events)
    monkeypatch.setattr(rb.RuntimeBootstrap, "create_venv", fake_create_venv)
    server_python = bs2._venv_python("runtime_server")
    server_python.parent.mkdir(parents=True, exist_ok=True)
    server_python.write_bytes(b"")
    bs2._marker_path("runtime_server").write_text(
        json.dumps({"fingerprint": rb.requirements_fingerprint(rb.VENV_SPECS["runtime_server"])}),
        encoding="utf-8",
    )
    before = len(calls)
    assert bs2.venv_installed("runtime_server")[0] is True
    outcome = bs2.install_venv("runtime_server")
    assert outcome["status"] == "skipped"
    assert not any("-m" in c and "pip" in c for c in calls[before:])


# --- 干净装机回归：TTS 环境依赖清单（曾漏 inflect/matplotlib/pyarrow/...） -------------

def _req_name_and_spec(requirement: str):
    """把 'numpy==1.26.4' 拆成 ('numpy', '==1.26.4')，忽略大小写与前后空白。"""
    match = re.match(r"^\s*([A-Za-z0-9_.\-]+)\s*(.*)$", requirement)
    assert match, requirement
    return match.group(1).lower(), match.group(2).strip()


def test_tts_requirements_pin_clean_install_dependencies():
    """干净装机 import 链所需的 8 个包 + numpy 必须全部精确 pin。"""
    by_name = {}
    for requirement in rb.TTS_REQUIREMENTS:
        name, spec = _req_name_and_spec(requirement)
        by_name.setdefault(name, []).append(spec)

    expected = {
        "inflect": "==7.3.1",
        "contourpy": "==1.3.3",
        "matplotlib": "==3.8.4",
        "omegaconf": "==2.3.0",
        "pyarrow": "==18.1.0",
        "rich": "==13.7.1",
        "rootutils": "==1.0.7",
        "wget": "==3.2",
        "numpy": "==1.26.4",
    }
    for name, pin in expected.items():
        assert name in by_name, "缺少依赖 {0}: {1}".format(name, rb.TTS_REQUIREMENTS)
        assert pin in by_name[name], "{0} 的 pin 应为 {1}，实际 {2}".format(name, pin, by_name[name])


def test_tts_requirements_have_no_numpy_2_pin():
    """TTS 环境必须锁在 numpy 1.26.4；不得出现任何 numpy 2.x 的 pin。"""
    numpy_specs = [spec for requirement in rb.TTS_REQUIREMENTS
                   for name, spec in [_req_name_and_spec(requirement)] if name == "numpy"]
    assert numpy_specs, "TTS_REQUIREMENTS 中找不到 numpy 条目"
    assert "==1.26.4" in numpy_specs, numpy_specs
    # 任何强制/允许 2.x 的运算符（==/>/>=/~=）都视为回归。
    numpy2 = re.compile(r"(?:==|>=|~=|>|!=)\s*2(?:\.|\b)")
    offenders = [spec for spec in numpy_specs if numpy2.search(spec)]
    assert not offenders, "禁止 numpy 2.x pin: {0}".format(offenders)
