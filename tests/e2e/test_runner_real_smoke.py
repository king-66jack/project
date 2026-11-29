"""T-007 real API -> new Runner -> real models -> media acceptance.

Run explicitly (never reuse workspace/smoke30 hand-made outputs):
    STUDYHACK_RUN_REAL_SMOKE=1 server/asr/.venv/Scripts/python.exe -m pytest \
        -q -s tests/e2e/test_runner_real_smoke.py

All generated evidence and the isolated jobs root stay under tests/.real_t007/.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "workspace" / "smoke30" / "input" / "smoke30.mp4"
SERVER_PYTHON = ROOT / "server" / ".venv" / "Scripts" / "python.exe"
RUNS = ROOT / "tests" / ".real_t007"
TERMINAL = {"succeeded", "failed", "cancelled"}

pytestmark = pytest.mark.skipif(
    os.environ.get("STUDYHACK_RUN_REAL_SMOKE") != "1",
    reason="set STUDYHACK_RUN_REAL_SMOKE=1 for the real model/API regression",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _snapshot(paths: list[Path]) -> dict:
    result = {}
    for base in paths:
        if not base.exists():
            result[str(base)] = {"exists": False}
            continue
        rows = {}
        for path in sorted(base.rglob("*")):
            if path.is_file():
                stat = path.stat()
                rows[str(path.relative_to(base))] = {
                    "size": stat.st_size, "mtime_ns": stat.st_mtime_ns,
                }
        result[str(base)] = {"exists": True, "files": rows}
    return result


def _snapshot_diff(before: dict, after: dict) -> dict:
    changes = {}
    for base in before:
        old = before[base]
        new = after[base]
        if old == new:
            continue
        old_files = old.get("files", {})
        new_files = new.get("files", {})
        changes[base] = {
            "added": sorted(set(new_files) - set(old_files)),
            "removed": sorted(set(old_files) - set(new_files)),
            "modified": sorted(k for k in set(old_files) & set(new_files)
                               if old_files[k] != new_files[k]),
        }
    return changes


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _probe(path: Path) -> dict:
    proc = subprocess.run([
        shutil.which("ffprobe") or "ffprobe", "-v", "error", "-show_entries",
        "format=duration,size,bit_rate:stream=index,codec_type,codec_name,width,height,"
        "r_frame_rate,avg_frame_rate,sample_rate,channels,bit_rate,duration",
        "-of", "json", str(path),
    ], capture_output=True, text=True, timeout=60, check=True)
    return json.loads(proc.stdout)


def _gpu_sample(backend_pid: int, job_id: str | None, base_url: str) -> dict:
    row = {"ts": datetime.now(timezone.utc).isoformat(), "backend_pid": backend_pid}
    try:
        proc = subprocess.run([
            "nvidia-smi", "--query-gpu=timestamp,memory.used,memory.total",
            "--format=csv,noheader,nounits",
        ], capture_output=True, text=True, timeout=15, check=True)
        values = [float(x.strip()) for x in proc.stdout.strip().split(",")[-2:]]
        row.update(gpu_used_mib=values[0], gpu_total_mib=values[1])
        apps = subprocess.run([
            "nvidia-smi", "--query-compute-apps=pid,process_name,used_memory",
            "--format=csv,noheader,nounits",
        ], capture_output=True, text=True, timeout=15, check=True)
        compute_pids = []
        for line in apps.stdout.splitlines():
            parts = [x.strip() for x in line.split(",")]
            if len(parts) >= 3 and parts[0].isdigit():
                compute_pids.append({"pid": int(parts[0]), "name": parts[1],
                                     "used_mib": float(parts[2])})
        row["compute_apps"] = compute_pids
        row["backend_has_cuda_model"] = any(x["pid"] == backend_pid for x in compute_pids)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        row["gpu_error"] = str(exc)
    return row


def _extract_frame(video: Path, timestamp: float, output: Path) -> None:
    subprocess.run([
        shutil.which("ffmpeg") or "ffmpeg", "-y", "-v", "error", "-ss",
        f"{timestamp:.6f}", "-i", str(video), "-frames:v", "1", str(output),
    ], capture_output=True, timeout=60, check=True)


def _lower_band_change_ratio(dubbed: Path, silent: Path) -> float:
    Image = pytest.importorskip("PIL.Image")
    np = pytest.importorskip("numpy")
    with Image.open(dubbed) as a, Image.open(silent) as b:
        aa = np.asarray(a.convert("RGB"), dtype=np.int16)
        bb = np.asarray(b.convert("RGB"), dtype=np.int16)
        top = aa.shape[0] // 2
        changed = np.max(np.abs(aa[top:] - bb[top:]), axis=2) > 20
        return float(np.count_nonzero(changed) / changed.size)


def _wav_stats(path: Path) -> dict:
    """Decode PCM16 or PCM float WAV uniformly; natural.wav is pcm_f32le."""
    np = pytest.importorskip("numpy")
    stream = next(x for x in _probe(path)["streams"] if x["codec_type"] == "audio")
    rate = int(stream["sample_rate"])
    channels = int(stream["channels"])
    proc = subprocess.run([
        shutil.which("ffmpeg") or "ffmpeg", "-v", "error", "-i", str(path),
        "-map", "0:a:0", "-f", "f32le", "-acodec", "pcm_f32le", "pipe:1",
    ], capture_output=True, timeout=60, check=True)
    pcm = np.frombuffer(proc.stdout, dtype="<f4").astype(np.float32)
    frames = len(pcm) // channels
    return {
        "sample_rate": rate, "channels": channels, "frames": frames,
        "duration": frames / rate,
        "peak": float(np.max(np.abs(pcm))),
        "rms": float(np.sqrt(np.mean(pcm * pcm))),
    }


def _srt_rows(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8-sig").strip()
    rows = []
    for block in text.split("\n\n"):
        lines = block.splitlines()
        if len(lines) < 4:
            continue
        rows.append({"index": int(lines[0]), "timing": lines[1],
                     "en": lines[2], "zh": "\n".join(lines[3:])})
    return rows


def test_real_runner_api_smoke_and_media_contract():
    assert SOURCE.is_file(), SOURCE
    assert SERVER_PYTHON.is_file(), SERVER_PYTHON
    httpx = pytest.importorskip("httpx")
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:8]
    run = RUNS / run_id
    run.mkdir(parents=True, exist_ok=False)
    jobs_root = run / "jobs"
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    backend_log = (run / "backend.log").open("wb")
    env = dict(os.environ)
    env.update({
        "STUDYHACK_JOBS_ROOT": str(jobs_root),
        "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8",
        "PYTHONUNBUFFERED": "1", "NO_PROXY": "localhost,127.0.0.1",
        "no_proxy": "localhost,127.0.0.1",
    })
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env.pop(key, None)
    backend = subprocess.Popen([
        str(SERVER_PYTHON), "-m", "uvicorn", "app:app", "--host", "127.0.0.1",
        "--port", str(port), "--log-level", "info",
    ], cwd=str(ROOT / "server"), env=env, stdout=backend_log, stderr=subprocess.STDOUT,
       creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
    monitor_stop = threading.Event()
    gpu_samples: list[dict] = []
    monitor_errors: list[str] = []
    current_job: dict[str, str | None] = {"id": None}
    evidence: dict = {
        "schema_version": 1, "run_id": run_id, "run_dir": str(run),
        "source": str(SOURCE), "source_sha256": _sha256(SOURCE),
        "jobs_root": str(jobs_root), "backend_pid": backend.pid, "base_url": base_url,
    }
    watched = [ROOT / "resource", ROOT / "refine", ROOT / "glossary",
               ROOT / "workspace" / "smoke30" / "output"]
    before = _snapshot(watched)
    (run / "isolation_before.json").write_text(json.dumps(before, ensure_ascii=False, indent=2),
                                               encoding="utf-8")

    def monitor():
        with httpx.Client(trust_env=False, timeout=20.0) as client:
            while not monitor_stop.is_set():
                job_id = current_job["id"]
                sample = _gpu_sample(backend.pid, job_id, base_url)
                if job_id:
                    try:
                        payload = client.get(f"{base_url}/api/jobs/{job_id}").json()
                        sample.update(stage=payload.get("stage"), status=payload.get("status"))
                    except Exception as exc:  # evidence only; the SSE/GET path remains authoritative
                        monitor_errors.append(str(exc))
                sample["wall_ts"] = time.time()
                gpu_samples.append(sample)
                with (run / "gpu_samples.jsonl").open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(sample, ensure_ascii=False) + "\n")
                monitor_stop.wait(0.75)

    thread = None
    try:
        with httpx.Client(trust_env=False, timeout=60.0) as client:
            deadline = time.monotonic() + 45
            while True:
                if backend.poll() is not None:
                    raise RuntimeError(f"backend exited {backend.returncode}; see {run / 'backend.log'}")
                try:
                    voices = client.get(f"{base_url}/api/voices")
                    if voices.status_code == 200:
                        evidence["voices"] = voices.json()
                        break
                except httpx.HTTPError:
                    pass
                if time.monotonic() > deadline:
                    raise RuntimeError("backend did not become ready")
                time.sleep(0.25)
            thread = threading.Thread(target=monitor, name="t007-gpu-monitor", daemon=True)
            thread.start()
            with SOURCE.open("rb") as source:
                created = client.post(f"{base_url}/api/jobs", files={
                    "video": (SOURCE.name, source, "video/mp4")},
                    data={"voice_id": "voice_odette"})
            assert created.status_code == 202, created.text
            evidence["create_response"] = created.json()
            job_id = created.json()["id"]
            current_job["id"] = job_id
            evidence["job_id"] = job_id
            job_dir = jobs_root / job_id
            evidence["job_dir"] = str(job_dir)

            events = []
            raw_frames = []
            deadline = time.monotonic() + 1200
            with client.stream("GET", f"{base_url}/api/jobs/{job_id}/events") as response:
                assert response.status_code == 200
                event_id = None
                data_lines = []
                for line in response.iter_lines():
                    if time.monotonic() > deadline:
                        raise TimeoutError("real Runner smoke exceeded 1200s")
                    if line.startswith("id:"):
                        event_id = int(line[3:].strip())
                    elif line.startswith("data:"):
                        data_lines.append(line[5:].lstrip())
                    elif line == "":
                        if event_id is not None and data_lines:
                            payload = json.loads("\n".join(data_lines))
                            event = {"seq": event_id, "payload": payload}
                            events.append(event)
                            raw_frames.append(f"id: {event_id}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n")
                            if payload.get("status") in TERMINAL:
                                break
                        event_id, data_lines = None, []
            (run / "sse.txt").write_text("".join(raw_frames), encoding="utf-8")
            final_get = client.get(f"{base_url}/api/jobs/{job_id}").json()
            evidence["events"] = events
            evidence["final_get"] = final_get
            assert events and events[-1]["payload"] == final_get
            assert [x["seq"] for x in events] == list(range(1, len(events) + 1))
            stages = list(dict.fromkeys(x["payload"]["stage"] for x in events
                                        if x["payload"].get("stage")))
            evidence["sse_stages"] = stages
            assert stages == ["asr", "survey", "stage1", "tts", "compress", "render"]
            assert final_get["status"] == "succeeded", final_get
            assert final_get["percent"] == 100
            assert [a["kind"] for a in final_get["artifacts"]] == [
                "video", "bilingual_srt", "zh_srt", "wav"]
            for artifact in final_get["artifacts"]:
                got = client.get(f"{base_url}{artifact['url']}", headers={"Range": "bytes=0-31"})
                assert got.status_code == 206, (artifact, got.status_code)
                assert len(got.content) == 32

        # Let the final GPU sample observe the post-child/unload boundary.
        time.sleep(1.5)
        monitor_stop.set()
        thread.join(timeout=30)
        final_gpu = _gpu_sample(backend.pid, job_id, base_url)
        gpu_samples.append(final_gpu)
        evidence["gpu_samples"] = gpu_samples
        evidence["gpu_monitor_errors"] = monitor_errors
        assert not any(x.get("backend_has_cuda_model") for x in gpu_samples)
        evidence["final_gpu"] = final_gpu

        job_json = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
        stage_state = json.loads((job_dir / "work" / ".runner" / "stage_state.json").read_text(encoding="utf-8"))
        evidence["job_json"] = job_json
        evidence["stage_state"] = stage_state
        evidence["stage_durations_s"] = {k: v["duration_s"] for k, v in stage_state["stages"].items()}
        assert list(stage_state["stages"]) == stages
        uploaded = next((job_dir / "input").glob("*.mp4"))
        evidence["uploaded_sha256"] = _sha256(uploaded)
        assert evidence["uploaded_sha256"] == evidence["source_sha256"]

        output = job_dir / "output"
        video = output / "dubbed.mp4"
        wav = output / "final.wav"
        silent = job_dir / "work" / "compress" / "compressed_silent.mp4"
        comp_path = job_dir / "work" / "compress" / "compress_map.json"
        render_audit_path = job_dir / "work" / "render" / "render.audit.json"
        comp = json.loads(comp_path.read_text(encoding="utf-8"))
        render_audit = json.loads(render_audit_path.read_text(encoding="utf-8"))
        evidence["compress_map"] = comp
        evidence["render_audit"] = render_audit
        probes = {name: _probe(path) for name, path in {
            "source": SOURCE, "video": video, "output_audio": video,
            "final_wav": wav, "container": video, "silent": silent,
        }.items()}
        (run / "ffprobe.json").write_text(json.dumps(probes, ensure_ascii=False, indent=2), encoding="utf-8")
        vstream = next(x for x in probes["video"]["streams"] if x["codec_type"] == "video")
        astream = next(x for x in probes["output_audio"]["streams"] if x["codec_type"] == "audio")
        durations = {
            "video": float(vstream["duration"]),
            "audio": float(astream["duration"]),
            "container": float(probes["container"]["format"]["duration"]),
            "final_wav": float(probes["final_wav"]["format"]["duration"]),
            "map_end": float(comp["durations"]["map_end"]),
        }
        spread = max(durations.values()) - min(durations.values())
        evidence["durations"] = durations
        evidence["duration_spread_s"] = spread
        evidence["duration_limit_s"] = 1 / 25
        assert spread <= 1 / 25 + 1e-6, durations
        assert durations["container"] < 30.0
        assert vstream["width"] == 1280 and vstream["height"] == 720
        assert vstream["avg_frame_rate"] == "25/1"
        assert vstream["codec_name"] == "h264" and astream["codec_name"] == "aac"
        # SPEC freezes AAC 48 kHz / 192 kbps target, not stereo: the natural-unit
        # 24 kHz mono WAV remains mono through the resample/mux path.
        assert astream["sample_rate"] == "48000"
        evidence["output_audio_channels"] = astream["channels"]
        assert render_audit["config"]["crf"] == 20
        assert render_audit["config"]["preset"] == "medium"
        assert render_audit["config"]["audio_bitrate"] == "192k"

        segments = comp["map"]["segments"]
        motion = [x for x in segments if x.get("motion")]
        allocation_motion = [x for x in comp["map"]["frame_allocation"] if x.get("motion")]
        evidence["quality"] = {
            "max_motion_speed": max((x["speed"] for x in motion), default=0),
            "max_motion_effective_speed": max((x["effective_speed"] for x in allocation_motion), default=0),
            "motion_segments": len(motion), "segments": len(segments),
            "cuts": comp["map"]["cuts"],
            "warnings": comp["checks"]["warnings"],
            "speed_violations": comp["checks"]["speed_violations"],
        }
        assert evidence["quality"]["max_motion_speed"] <= 1.2 + 1e-6
        assert evidence["quality"]["max_motion_effective_speed"] <= 1.2 + 1e-6
        assert not comp["checks"]["speed_violations"]
        assert comp["checks"]["cpu_only"] and not comp["checks"]["gpu_models_loaded"]
        assert not comp["checks"]["apad_used"]
        for cut in comp["map"]["cuts"]:
            if cut.get("kind") == "long_blank_cut":
                assert cut["blank_run_seconds"] >= 30
                assert cut["kept_seconds"] <= 2 + 1e-6
        joins = [abs(b["out_start"] - a["out_end"]) for a, b in zip(segments, segments[1:])]
        evidence["narrow_boundaries"] = {
            "max_segment_join_delta_s": max(joins, default=0),
            "segment_end_minus_map_end_s": segments[-1]["out_end"] - comp["map"]["total_output_duration"],
            "frame_allocation_error_12_vs_10_triggered": False,
            "note": "12-vs-10 is only triggered if CompressError occurs; successful allocation proves non-trigger.",
        }
        evidence["quality"]["wav"] = _wav_stats(wav)
        evidence["quality"]["natural_wav"] = _wav_stats(job_dir / "work" / "tts" / "natural.wav")
        assert evidence["quality"]["wav"]["peak"] <= 0.7001
        assert evidence["quality"]["wav"]["rms"] > 0.001
        assert evidence["quality"]["wav"]["frames"] >= evidence["quality"]["natural_wav"]["frames"]

        frame_times = [durations["container"] / 2,
                       float(render_audit["frame_check"]["timestamp"]),
                       durations["container"] * 0.75]
        frame_rows = []
        for index, timestamp in enumerate(dict.fromkeys(frame_times)):
            dubbed_frame = run / f"frame_{index}_{timestamp:.3f}.png"
            silent_frame = run / f"silent_{index}_{timestamp:.3f}.png"
            _extract_frame(video, timestamp, dubbed_frame)
            _extract_frame(silent, timestamp, silent_frame)
            ratio = _lower_band_change_ratio(dubbed_frame, silent_frame)
            frame_rows.append({"timestamp": timestamp, "dubbed_frame": str(dubbed_frame),
                               "silent_frame": str(silent_frame), "lower_band_changed_ratio": ratio})
        evidence["frames"] = frame_rows
        evidence["render_frame_check"] = {
            "path": render_audit["frame_check"]["check_frame"],
            **render_audit["frame_check"],
        }
        assert render_audit["frame_check"]["burn_in_visible"]
        assert max(x["lower_band_changed_ratio"] for x in frame_rows) > 0.0001

        cues = _srt_rows(output / "bilingual.srt")
        evidence["subtitle_readability"] = {
            "cues": len(cues),
            "max_en_chars": max(len(x["en"]) for x in cues),
            "max_zh_chars": max(len(x["zh"]) for x in cues),
            "max_en_lines": max(len(x["en"].splitlines()) for x in cues),
            "max_zh_lines": max(len(x["zh"].splitlines()) for x in cues),
            "long_en_over_84": sum(len(x["en"]) > 84 for x in cues),
            "long_zh_over_44": sum(len(x["zh"]) > 44 for x in cues),
        }
        after = _snapshot(watched)
        evidence["isolation_diff"] = _snapshot_diff(before, after)
        (run / "isolation_after.json").write_text(json.dumps(after, ensure_ascii=False, indent=2), encoding="utf-8")
        assert not evidence["isolation_diff"], evidence["isolation_diff"]
        evidence["status"] = "passed"
        print("\nT007_REAL_EVIDENCE=" + json.dumps({
            "run_dir": str(run), "job_id": job_id, "durations": durations,
            "stage_durations_s": evidence["stage_durations_s"], "quality": evidence["quality"],
            "frames": frame_rows, "final_gpu": final_gpu,
        }, ensure_ascii=False))
    except Exception as exc:
        evidence["status"] = "failed"
        evidence["failure"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        monitor_stop.set()
        if thread is not None:
            thread.join(timeout=30)
        if backend.poll() is None:
            backend.terminate()
            try:
                backend.wait(timeout=30)
            except subprocess.TimeoutExpired:
                backend.kill()
                backend.wait(timeout=15)
        backend_log.close()
        evidence["backend_returncode"] = backend.returncode
        (run / "verification.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        (RUNS / "latest.txt").write_text(str(run), encoding="utf-8")
