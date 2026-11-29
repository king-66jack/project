"""T-019 real uploaded-voice API -> Runner -> models -> media smoke.

Run with the existing API interpreter (no pytest dependency required):
    server/.venv/Scripts/python.exe tests/e2e/uploaded_voice_real_smoke.py

The reference WAV is synthesized fresh under tests/ for this run.  No model,
API, stage output or old handmade artifact is mocked or reused.
"""
from __future__ import annotations

import array
import hashlib
import json
import math
import os
import shutil
import socket
import subprocess
import sys
import time
import uuid
import wave
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True

import httpx

ROOT = Path(__file__).resolve().parents[2]
SERVER_PYTHON = ROOT / "server" / ".venv" / "Scripts" / "python.exe"
SOURCE = ROOT / "workspace" / "smoke30" / "input" / "smoke30.mp4"
RUNS = ROOT / "tests" / ".real_t019"
TERMINAL = {"succeeded", "failed", "cancelled"}
REFERENCE_TEXT = "这是用于零样本音色克隆验收的全新参考音频。我们会保留自然语速、清晰发音和稳定音色，并用它完成真实样片的端到端配音测试。"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def probe(path: Path) -> dict:
    result = subprocess.run([
        "ffprobe", "-v", "error", "-show_entries",
        "format=duration,size:stream=index,codec_type,codec_name,width,height,avg_frame_rate,sample_rate,channels,duration",
        "-of", "json", str(path),
    ], capture_output=True, text=True, timeout=60, check=True)
    return json.loads(result.stdout)


def wav_stats(path: Path) -> dict:
    info = probe(path)
    stream = next(item for item in info["streams"] if item["codec_type"] == "audio")
    result = subprocess.run([
        "ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0",
        "-f", "f32le", "-acodec", "pcm_f32le", "pipe:1",
    ], capture_output=True, timeout=120, check=True)
    samples = array.array("f")
    samples.frombytes(result.stdout)
    if sys.byteorder != "little":
        samples.byteswap()
    peak = max((abs(value) for value in samples), default=0.0)
    rms = math.sqrt(sum(value * value for value in samples) / max(1, len(samples)))
    longest_zero = 0
    current_zero = 0
    for value in samples:
        if value == 0.0:
            current_zero += 1
            longest_zero = max(longest_zero, current_zero)
        else:
            current_zero = 0
    return {
        "sample_rate": int(stream["sample_rate"]), "channels": int(stream["channels"]),
        "frames": len(samples) // int(stream["channels"]),
        "duration": len(samples) / int(stream["sample_rate"]) / int(stream["channels"]),
        "peak": peak, "rms": rms, "longest_exact_zero_seconds": longest_zero / int(stream["sample_rate"]),
    }


def extract_frame(video: Path, timestamp: float, output: Path) -> None:
    subprocess.run([
        "ffmpeg", "-y", "-v", "error", "-ss", f"{timestamp:.6f}", "-i", str(video),
        "-frames:v", "1", str(output),
    ], capture_output=True, timeout=60, check=True)
    assert output.is_file() and output.stat().st_size > 0


def generate_reference(run: Path) -> Path:
    output = run / "reference.wav"
    script = run / "generate_reference.ps1"
    script.write_text(
        "Add-Type -AssemblyName System.Speech\n"
        "$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer\n"
        "$synth.SelectVoice('Microsoft Huihui Desktop')\n"
        "$format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)\n"
        f"$synth.SetOutputToWaveFile('{output}', $format)\n"
        f"$synth.Speak('{REFERENCE_TEXT}')\n"
        "$synth.Dispose()\n",
        encoding="utf-8-sig",
    )
    subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                   capture_output=True, text=True, timeout=60, check=True)
    with wave.open(str(output), "rb") as handle:
        duration = handle.getnframes() / handle.getframerate()
        assert handle.getframerate() == 16000 and handle.getnchannels() == 1
    assert 3.0 <= duration <= 30.0, duration
    return output


def main() -> None:
    assert SERVER_PYTHON.is_file(), SERVER_PYTHON
    assert SOURCE.is_file(), SOURCE
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:8]
    run = RUNS / run_id
    run.mkdir(parents=True, exist_ok=False)
    jobs_root = run / "resource" / "jobs"
    voices_root = run / "resource" / "voices"
    jobs_root.mkdir(parents=True)
    voices_root.mkdir(parents=True)
    reference = generate_reference(run)
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"
    backend_log = (run / "backend.log").open("wb")
    env = dict(os.environ)
    env.update({
        "STUDYHACK_JOBS_ROOT": str(jobs_root), "STUDYHACK_VOICES_ROOT": str(voices_root),
        "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1",
        "NO_PROXY": "localhost,127.0.0.1", "no_proxy": "localhost,127.0.0.1",
    })
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env.pop(key, None)
    backend = subprocess.Popen([
        str(SERVER_PYTHON), "-m", "uvicorn", "app:app", "--app-dir", str(ROOT / "server"),
        "--host", "127.0.0.1", "--port", str(port), "--log-level", "info",
    ], cwd=str(ROOT / "server"), env=env, stdout=backend_log, stderr=subprocess.STDOUT,
       creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
    evidence = {
        "schema_version": 1, "run_id": run_id, "run_dir": str(run), "source": str(SOURCE),
        "source_sha256": sha256(SOURCE), "reference": str(reference), "reference_sha256": sha256(reference),
        "reference_text": REFERENCE_TEXT, "backend_pid": backend.pid, "base_url": base_url,
        "jobs_root": str(jobs_root), "voices_root": str(voices_root), "http_statuses": [],
    }
    try:
        with httpx.Client(trust_env=False, timeout=60.0) as client:
            deadline = time.monotonic() + 45
            while True:
                if backend.poll() is not None:
                    raise RuntimeError(f"backend exited {backend.returncode}")
                try:
                    response = client.get(f"{base_url}/api/voices")
                    evidence["http_statuses"].append({"method": "GET", "path": "/api/voices", "status": response.status_code})
                    if response.status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                if time.monotonic() > deadline:
                    raise TimeoutError("backend did not become ready")
                time.sleep(0.25)

            with reference.open("rb") as handle:
                response = client.post(f"{base_url}/api/voices", files={
                    "audio": (reference.name, handle, "audio/wav"),
                }, data={"name": "T019全新音色", "text": REFERENCE_TEXT})
            evidence["http_statuses"].append({"method": "POST", "path": "/api/voices", "status": response.status_code})
            assert response.status_code == 201, response.text
            voice = response.json()
            evidence["voice"] = voice
            assert voice["kind"] == "uploaded" and voice["default"] is False
            voice_dir = voices_root / voice["id"]
            assert {item.name for item in voice_dir.iterdir()} == {"prompt.wav", "prompt.lab", "voice.json"}
            with wave.open(str(voice_dir / "prompt.wav"), "rb") as handle:
                prompt_duration = handle.getnframes() / handle.getframerate()
            assert 3.0 <= prompt_duration <= 30.0

            with SOURCE.open("rb") as handle:
                response = client.post(f"{base_url}/api/jobs", files={
                    "video": (SOURCE.name, handle, "video/mp4"),
                }, data={"voice_id": voice["id"]})
            evidence["http_statuses"].append({"method": "POST", "path": "/api/jobs", "status": response.status_code})
            assert response.status_code == 202, response.text
            job_id = response.json()["id"]
            evidence["job_id"] = job_id
            job_dir = jobs_root / job_id
            events = []
            raw_frames = []
            deadline = time.monotonic() + 1200
            with client.stream("GET", f"{base_url}/api/jobs/{job_id}/events") as response:
                evidence["http_statuses"].append({"method": "GET", "path": f"/api/jobs/{job_id}/events", "status": response.status_code})
                assert response.status_code == 200
                event_id = None
                data_lines = []
                for line in response.iter_lines():
                    if time.monotonic() > deadline:
                        raise TimeoutError("uploaded-voice real smoke exceeded 1200s")
                    if line.startswith("id:"):
                        event_id = int(line[3:].strip())
                    elif line.startswith("data:"):
                        data_lines.append(line[5:].lstrip())
                    elif line == "":
                        if event_id is not None and data_lines:
                            payload = json.loads("\n".join(data_lines))
                            events.append({"seq": event_id, "payload": payload})
                            raw_frames.append(f"id: {event_id}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n")
                            if payload.get("status") in TERMINAL:
                                break
                        event_id, data_lines = None, []
            (run / "sse.txt").write_text("".join(raw_frames), encoding="utf-8")
            final_get = client.get(f"{base_url}/api/jobs/{job_id}").json()
            evidence["events"] = events
            evidence["final_get"] = final_get
            assert events and events[-1]["payload"] == final_get
            stages = list(dict.fromkeys(item["payload"]["stage"] for item in events if item["payload"].get("stage")))
            evidence["stages"] = stages
            assert stages == ["asr", "survey", "stage1", "tts", "compress", "render"], stages
            assert final_get["status"] == "succeeded", final_get
            assert final_get["percent"] == 100
            assert [item["kind"] for item in final_get["artifacts"]] == ["video", "bilingual_srt", "zh_srt", "wav"]
            for artifact in final_get["artifacts"]:
                response = client.get(f"{base_url}{artifact['url']}", headers={"Range": "bytes=0-31"})
                evidence["http_statuses"].append({"method": "GET", "path": artifact["url"], "status": response.status_code})
                assert response.status_code == 206 and len(response.content) == 32

        tts_log = job_dir / "work" / ".runner" / "logs" / "tts.log"
        log_text = tts_log.read_text(encoding="utf-8", errors="replace")
        evidence["tts_log"] = str(tts_log)
        evidence["zero_shot_log_line"] = next((line for line in log_text.splitlines() if "Voice mode: zero-shot clone" in line), None)
        assert evidence["zero_shot_log_line"], log_text[-4000:]
        assert str(voice_dir / "prompt.wav") in evidence["zero_shot_log_line"]
        decisions = json.loads((job_dir / "work" / "tts" / "tts_decisions.json").read_text(encoding="utf-8"))
        job_json = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
        assert job_json["voice_id"] == voice["id"]
        assert (voice_dir / "prompt.lab").read_text(encoding="utf-8") == REFERENCE_TEXT
        assert decisions["unit_pause_policy"] == {"ratio": 0.4, "min_seconds": 0.3, "max_seconds": 1.2}
        assert decisions["intra_pause_policy"]["ratio"] == 0.4
        assert decisions["intra_pause_policy"]["min_seconds"] == 0.15
        assert decisions["intra_pause_policy"]["max_seconds"] == 1.2
        manifest = json.loads((job_dir / "work" / "tts" / "unit_manifest.json").read_text(encoding="utf-8"))
        assert manifest["unit_count"] > 0 and len(manifest["units"]) == manifest["unit_count"]
        assert (job_dir / "work" / "tts" / "vad_intervals.json").is_file()

        output = job_dir / "output"
        video = output / "dubbed.mp4"
        final_wav = output / "final.wav"
        comp = json.loads((job_dir / "work" / "compress" / "compress_map.json").read_text(encoding="utf-8"))
        render = json.loads((job_dir / "work" / "render" / "render.audit.json").read_text(encoding="utf-8"))
        probes = {name: probe(path) for name, path in {
            "source": SOURCE, "video": video, "container": video, "final_wav": final_wav,
            "silent": job_dir / "work" / "compress" / "compressed_silent.mp4",
        }.items()}
        (run / "ffprobe.json").write_text(json.dumps(probes, ensure_ascii=False, indent=2), encoding="utf-8")
        vstream = next(item for item in probes["video"]["streams"] if item["codec_type"] == "video")
        astream = next(item for item in probes["video"]["streams"] if item["codec_type"] == "audio")
        durations = {
            "video": float(vstream["duration"]), "audio": float(astream["duration"]),
            "container": float(probes["container"]["format"]["duration"]),
            "final_wav": float(probes["final_wav"]["format"]["duration"]),
            "map_end": float(comp["durations"]["map_end"]),
        }
        spread = max(durations.values()) - min(durations.values())
        evidence["durations"] = durations
        evidence["duration_spread_s"] = spread
        assert spread <= 0.04 + 1e-6, durations
        assert vstream["codec_name"] == "h264" and astream["codec_name"] == "aac"
        assert vstream["avg_frame_rate"] == "25/1" and astream["sample_rate"] == "48000"
        assert comp["checks"]["cpu_only"] and not comp["checks"]["gpu_models_loaded"]
        assert not comp["checks"]["apad_used"] and not comp["checks"]["speed_violations"]
        evidence["wav"] = wav_stats(final_wav)
        assert evidence["wav"]["peak"] <= 0.7001
        assert evidence["wav"]["rms"] > 0.001
        assert evidence["wav"]["longest_exact_zero_seconds"] < 0.150
        frame_times = [durations["container"] / 2, float(render["frame_check"]["timestamp"]), durations["container"] * 0.75]
        evidence["frames"] = []
        for index, timestamp in enumerate(dict.fromkeys(frame_times)):
            frame = run / f"frame_{index}_{timestamp:.3f}.png"
            extract_frame(video, timestamp, frame)
            evidence["frames"].append({"timestamp": timestamp, "path": str(frame), "size": frame.stat().st_size})
        assert render["frame_check"]["burn_in_visible"] is True
        evidence["render_frame_check"] = render["frame_check"]
        error_statuses = [row["status"] for row in evidence["http_statuses"] if row["status"] >= 400]
        assert all(status in {400, 404, 409, 507} for status in error_statuses), error_statuses
        evidence["error_statuses"] = error_statuses
        evidence["status"] = "passed"
        print("T019_REAL_EVIDENCE=" + json.dumps({
            "run_dir": str(run), "job_id": job_id, "voice_id": voice["id"],
            "zero_shot_log_line": evidence["zero_shot_log_line"], "durations": durations,
            "duration_spread_s": spread, "wav": evidence["wav"], "frames": evidence["frames"],
        }, ensure_ascii=False))
    except Exception as exc:
        evidence["status"] = "failed"
        evidence["failure"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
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


if __name__ == "__main__":
    main()
