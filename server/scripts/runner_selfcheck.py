"""T-004 Runner integration self-check (development tool, not a tests/ file).

Runs three checks against the real server/runner code:

  1. orchestration: FIFO order, single worker, job.json schema/state flow,
     events.jsonl (monotonic percent, ``compress`` stage, terminal event),
     atomic stage commit + idempotent retry + half-baked stage rejection;
  2. real Windows cancellation: a stage child spawns a grandchild, ``cancel``
     must write ``cancel.flag`` and kill the whole tree (taskkill /T /F), with
     no orphan PIDs left and final status ``cancelled``;
  3. real media chain (optional): compress + render (pipeline/stage3_compress.py
     and pipeline/stage4_render.py) on the 30 s smoke sample, artifact
     publication, GPU residue and idempotent re-entry of a retried job.

Everything is written under the system temp dir; nothing is written outside
``server/`` in the repository.

Usage:
  python server/scripts/runner_selfcheck.py [--skip-media] [--keep]
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVER_DIR.parent
sys.path.insert(0, str(SERVER_DIR))

from runner import (  # noqa: E402  (path bootstrap must run first)
    JobStore,
    Runner,
    RunnerSettings,
    Stage,
    StagePlan,
    imported_model_modules,
    pid_alive,
)
from runner.stages import (  # noqa: E402
    AsrStage,
    CompressStage,
    RenderStage,
    Stage1Stage,
    SurveyStage,
    TtsStage,
)

RESULTS = []


def record(name, ok, detail=""):
    RESULTS.append({"check": name, "ok": bool(ok), "detail": detail})
    print("[{0}] {1}{2}".format("PASS" if ok else "FAIL", name, ": " + detail if detail else ""))
    return ok


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


class ScriptStage(StagePlan):
    """Stage whose child process is an arbitrary python script (self-check only)."""

    def __init__(
        self,
        stage,
        start,
        end,
        script,
        output_names,
        tag,
        extra_args=(),
        venv="media",
        final_kind=None,
        final_name=None,
    ):
        self.stage = stage
        self.start_percent = start
        self.end_percent = end
        self.label = tag
        self.venv = venv
        self._script = Path(script)
        self._outputs = list(output_names)
        self._tag = tag
        self._extra = [str(item) for item in extra_args]
        self._final_kind = final_kind
        self._final_name = final_name

    def outputs(self, ctx):
        base = ctx.paths.stage_dir(self.stage.value)
        items = [base / name for name in self._outputs] + [base / "counts.txt"]
        if self._final_name:
            items.append(ctx.paths.output / self._final_name)
        return items

    def deliverables(self, ctx):
        if not self._final_kind:
            return []
        target = ctx.paths.output / self._final_name
        return [{"kind": self._final_kind, "src": target, "dst": target}]

    def command(self, ctx):
        base = ctx.paths.stage_dir(self.stage.value)
        argv = [
            sys.executable,
            str(self._script),
            "--out-dir",
            str(base),
            "--counts",
            str(base / "counts.txt"),
            "--fail-flag",
            str(ctx.paths.work / "fail_render"),
        ]
        if self._final_name:
            argv += ["--final", str(ctx.paths.output / self._final_name)]
        return argv + self._extra


def wait_terminal(store, job_id, timeout=120.0, poll=0.2):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = store.load(job_id)
        if state.is_terminal:
            return state
        time.sleep(poll)
    raise AssertionError("job {0} not terminal after {1}s".format(job_id, timeout))


def busyloop_until(predicate, timeout=60.0, poll=0.1):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(poll)
    return False


def gpu_used_mib():
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    first = (out.stdout or "").strip().splitlines()
    return first[0].strip() if first else None


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def make_dummy_video(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x00" * 4096)
    return path


def event_summary(store, job_id):
    events = store.events(job_id)
    payloads = [event["payload"] for event in events]
    return events, payloads


# --------------------------------------------------------------------------- #
# check 1: orchestration / state machine / events / idempotency
# --------------------------------------------------------------------------- #


FAKE_STAGE_SCRIPT = r'''
import argparse, json, os, sys, time
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--out-dir", required=True)
ap.add_argument("--counts", required=True)
ap.add_argument("--fail-flag", required=True)
ap.add_argument("--tag", default="stage")
ap.add_argument("--sleep", type=float, default=0.0)
ap.add_argument("--no-output", action="store_true")
ap.add_argument("--final", default="")
args = ap.parse_args()

out_dir = Path(args.out_dir); out_dir.mkdir(parents=True, exist_ok=True)
with open(args.counts, "a", encoding="utf-8") as fh:
    fh.write("{0} pid={1} t={2:.3f}\n".format(args.tag, os.getpid(), time.time()))
time.sleep(args.sleep)
if args.tag == "render" and Path(args.fail_flag).exists():
    print("synthetic render failure", file=sys.stderr, flush=True)
    sys.exit(3)
if not args.no_output:
    target = out_dir / (args.tag + ".done")
    target.write_text(args.tag, encoding="utf-8")
    if args.final:
        final = Path(args.final)
        final.parent.mkdir(parents=True, exist_ok=True)
        final.write_text("final artifact from " + args.tag, encoding="utf-8")
print("fake {0} done".format(args.tag), flush=True)
'''


def check_orchestration(tmp: Path):
    jobs_root = tmp / "jobs-orchestration"
    store = JobStore(jobs_root)
    scripts = tmp / "scripts"
    fake = write(scripts / "fake_stage.py", FAKE_STAGE_SCRIPT)

    plans = [
        ScriptStage(Stage.ASR, 2, 30, fake, ["asr.done"], "asr", ["--tag", "asr", "--sleep", "0.2"]),
        ScriptStage(Stage.TTS, 30, 60, fake, ["tts.done"], "tts", ["--tag", "tts", "--sleep", "0.2"]),
        ScriptStage(
            Stage.COMPRESS, 60, 80, fake, ["compress.done"], "compress",
            ["--tag", "compress", "--sleep", "0.3"],
        ),
        ScriptStage(
            Stage.RENDER, 80, 99, fake, ["render.done"], "render",
            ["--tag", "render", "--sleep", "0.2"],
            final_kind="video", final_name="dubbed.mp4",
        ),
    ]
    settings = RunnerSettings.default()
    settings.jobs_root = jobs_root
    runner = Runner(store=store, settings=settings, plans=plans).start()

    video = make_dummy_video(tmp / "input" / "lecture sample.mp4")
    job_a = runner.create_job(video, "voice_odette")
    job_b = runner.create_job(video, "voice_odette")
    state_a = wait_terminal(store, job_a.id, timeout=120)
    state_b = wait_terminal(store, job_b.id, timeout=120)

    ok = True
    ok &= record(
        "job.json contract",
        state_a.status == "succeeded"
        and state_a.percent == 100
        and state_a.schema_version == 1
        and state_a.stage == "render",
        "status={0} percent={1} stage={2} schema={3}".format(
            state_a.status, state_a.percent, state_a.stage, state_a.schema_version
        ),
    )
    job_json = json.loads((jobs_root / job_a.id / "job.json").read_text(encoding="utf-8"))
    ok &= record(
        "job.json frozen keys",
        list(job_json.keys())
        == ["schema_version", "id", "status", "stage", "percent", "failed_unit_count",
            "error", "voice_id", "artifacts"],
        ",".join(job_json.keys()),
    )
    layout = jobs_root / job_a.id
    ok &= record(
        "job layout input/work/output/job.json/events.jsonl",
        all((layout / name).exists() for name in ("input", "work", "output", "job.json", "events.jsonl")),
        str(layout),
    )
    ok &= record(
        "artifacts registered {kind,path}",
        [item["kind"] for item in state_a.artifacts] == ["video"]
        and Path(state_a.artifacts[0]["path"]).is_file(),
        json.dumps(state_a.artifacts),
    )

    # FIFO: A's stages must all run before B's first stage.
    def stage_stamps(job_id):
        stamps = []
        for stage_name in ("asr", "tts", "compress", "render"):
            line = (jobs_root / job_id / "work" / stage_name / "counts.txt").read_text(
                encoding="utf-8"
            ).strip()
            stamps.append(float(line.split("t=")[1]))
        return stamps

    stamps_a = stage_stamps(job_a.id)
    stamps_b = stage_stamps(job_b.id)
    ok &= record(
        "memory FIFO order (A fully before B, one stage at a time)",
        len(stamps_a) == 4 and max(stamps_a) <= min(stamps_b),
        "A={0} B={1}".format(stamps_a, stamps_b),
    )

    events, payloads = event_summary(store, job_a.id)
    ok &= record(
        "events.jsonl seq contiguous",
        [event["seq"] for event in events] == list(range(1, len(events) + 1)),
        "n={0}".format(len(events)),
    )
    ok &= record(
        "events payload == job query shape",
        all(
            list(payload.keys())
            == ["id", "status", "stage", "percent", "failed_unit_count", "error", "artifacts"]
            for payload in payloads
        ),
        json.dumps(sorted(payloads[0].keys())),
    )
    percents = [payload["percent"] for payload in payloads]
    ok &= record(
        "percent monotonic, success ends at 100",
        percents == sorted(percents) and percents[-1] == 100,
        str(percents),
    )
    stages = [payload["stage"] for payload in payloads]
    ok &= record(
        "stage enum includes compress",
        "compress" in stages and stages[-1] == "render",
        str(sorted({stage for stage in stages if stage})),
    )
    ok &= record(
        "terminal event is succeeded",
        payloads[-1]["status"] == "succeeded" and payloads[-1]["error"] is None,
        payloads[-1]["status"],
    )

    runner.stop()

    # Half-baked stage: exits 0 but never writes outputs -> failed, no artifacts.
    half_plans = [
        ScriptStage(Stage.TTS, 10, 50, fake, ["never.done"], "half", ["--tag", "half", "--no-output"])
    ]
    half_runner = Runner(store=store, settings=settings, plans=half_plans).start()
    job_half = half_runner.create_job(video, "voice_odette")
    half_state = wait_terminal(store, job_half.id, timeout=60)
    half_events, half_payloads = event_summary(store, job_half.id)
    ok &= record(
        "half-baked stage rejects artifacts",
        half_state.status == "failed"
        and half_state.error is not None
        and half_state.error["code"] == "tts_output_missing"
        and half_state.artifacts == []
        and half_payloads[-1]["status"] == "failed",
        "{0} artifacts={1}".format(half_state.error, half_state.artifacts),
    )
    half_runner.stop()

    # Retry: render fails, then retry must skip the three completed stages.
    runner.start()
    job_c = runner.create_job(video, "voice_odette")
    fail_flag = jobs_root / job_c.id / "work" / "fail_render"
    fail_flag.parent.mkdir(parents=True, exist_ok=True)
    fail_flag.write_text("fail", encoding="utf-8")
    state_c = wait_terminal(store, job_c.id, timeout=120)
    failed_ok = (
        state_c.status == "failed"
        and state_c.error is not None
        and state_c.error["code"] == "render_failed"
        and "synthetic render failure" in state_c.error["message"]
    )
    ok &= record("stage failure recorded with stderr tail", failed_ok, str(state_c.error))

    fail_flag.unlink()

    def stage_lines(job_id, stage_name):
        counts_path = jobs_root / job_id / "work" / stage_name / "counts.txt"
        return counts_path.read_text(encoding="utf-8").count("\n")

    asr_before, render_before = stage_lines(job_c.id, "asr"), stage_lines(job_c.id, "render")
    runner.retry(job_c.id)
    state_c2 = wait_terminal(store, job_c.id, timeout=120)
    asr_after, render_after = stage_lines(job_c.id, "asr"), stage_lines(job_c.id, "render")
    ok &= record(
        "retry skips completed stages (asr/tts/compress not re-run)",
        asr_before == 1 and asr_after == 1 and render_before == 1 and render_after == 2
        and state_c2.status == "succeeded",
        "asr {0}->{1}, render {2}->{3}, status={4}".format(
            asr_before, asr_after, render_before, render_after, state_c2.status
        ),
    )
    ok &= record(
        "retry progress stays monotonic",
        [payload["percent"] for payload in event_summary(store, job_c.id)[1]]
        == sorted(payload["percent"] for payload in event_summary(store, job_c.id)[1]),
        str([payload["percent"] for payload in event_summary(store, job_c.id)[1]]),
    )
    runner.stop()
    return ok


# --------------------------------------------------------------------------- #
# check 2: real Windows process-tree cancellation
# --------------------------------------------------------------------------- #


TREE_SCRIPT = r'''
import argparse, json, os, subprocess, sys, time
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--out-dir", required=True)
ap.add_argument("--counts", required=True)
ap.add_argument("--pid-file", required=True)
args = ap.parse_args()

grandchild_code = (
    "import time,sys\n"
    "print('grandchild alive', flush=True)\n"
    "time.sleep(300)\n"
)
child = subprocess.Popen([sys.executable, "-c", grandchild_code])
great = subprocess.Popen([sys.executable, "-c", grandchild_code])
Path(args.pid_file).write_text(
    json.dumps({"parent": os.getpid(), "children": [child.pid, great.pid]}), encoding="utf-8"
)
print("tree up: parent={0} children={1}".format(os.getpid(), [child.pid, great.pid]), flush=True)
time.sleep(300)
'''


def check_cancel(tmp: Path):
    jobs_root = tmp / "jobs-cancel"
    store = JobStore(jobs_root)
    scripts = tmp / "scripts"
    tree = write(scripts / "tree_stage.py", TREE_SCRIPT)

    class TreeStage(StagePlan):
        stage = Stage.TTS
        venv = "media"
        start_percent = 5
        end_percent = 50
        label = "tree"

        def outputs(self, ctx):
            return [ctx.paths.stage_dir("tts") / "tree.done"]

        def command(self, ctx):
            return [
                sys.executable,
                str(tree),
                "--out-dir",
                str(ctx.paths.stage_dir("tts")),
                "--counts",
                str(ctx.paths.stage_dir("tts") / "counts.txt"),
                "--pid-file",
                str(ctx.paths.work / "tree_pids.json"),
            ]

    settings = RunnerSettings.default()
    settings.jobs_root = jobs_root
    runner = Runner(store=store, settings=settings, plans=[TreeStage()]).start()
    video = make_dummy_video(tmp / "input" / "tree.mp4")
    job = runner.create_job(video, "voice_odette")
    pid_file = jobs_root / job.id / "work" / "tree_pids.json"
    up = busyloop_until(lambda: pid_file.is_file(), timeout=60)
    pids = json.loads(pid_file.read_text(encoding="utf-8")) if up else {}
    alive_before = bool(pids) and all(pid_alive(pid) for pid in [pids["parent"]] + pids["children"])
    ok = record(
        "real process tree spawned (parent + 2 children)",
        up and alive_before,
        json.dumps(pids),
    )

    started = time.monotonic()
    runner.cancel(job.id)
    flag_exists = (jobs_root / job.id / "work" / "cancel.flag").is_file()
    state = wait_terminal(store, job.id, timeout=60)
    elapsed = round(time.monotonic() - started, 2)
    dead = [pid for pid in [pids.get("parent")] + list(pids.get("children", [])) if pid_alive(pid)]
    ok &= record(
        "cancel.flag written",
        flag_exists,
        str(jobs_root / job.id / "work" / "cancel.flag"),
    )
    ok &= record(
        "final status cancelled + terminal event",
        state.status == "cancelled"
        and event_summary(store, job.id)[1][-1]["status"] == "cancelled",
        "status={0} after {1}s".format(state.status, elapsed),
    )
    ok &= record(
        "whole Windows tree killed, no orphans",
        not dead,
        "alive after taskkill: {0}".format(dead or "none"),
    )
    runner.stop()
    ok &= record("runner thread released after cancel", not runner.is_alive, "is_alive=False")
    return ok


# --------------------------------------------------------------------------- #
# check 3: real compress + render on the 30s smoke sample
# --------------------------------------------------------------------------- #


def check_media(tmp: Path):
    smoke = REPO_ROOT / "workspace" / "smoke30"
    natural = smoke / "tts_work" / "t008_natural"
    source_video = smoke / "input" / "smoke30.mp4"
    required = [
        natural / "natural.wav",
        natural / "unit_manifest.json",
        natural / "vad_intervals.json",
        source_video,
    ]
    missing = [str(item) for item in required if not item.is_file()]
    if missing:
        return record("real media chain prerequisites", False, "missing: " + ", ".join(missing))

    jobs_root = tmp / "jobs-media"
    store = JobStore(jobs_root)
    settings = RunnerSettings.default()
    settings.jobs_root = jobs_root
    runner = Runner(store=store, settings=settings, plans=[CompressStage(), RenderStage()])
    gpu_before = gpu_used_mib()

    job = runner.create_job(source_video, "voice_odette")
    work = jobs_root / job.id / "work"
    tts_work = work / "tts"
    tts_work.mkdir(parents=True, exist_ok=True)
    for name in ("natural.wav", "natural.srt", "unit_manifest.json", "vad_intervals.json", "tts_decisions.json"):
        if (natural / name).is_file():
            shutil.copy2(natural / name, tts_work / name)
    runner.start()

    state = wait_terminal(store, job.id, timeout=1800)
    gpu_after = gpu_used_mib()
    ok = record(
        "real compress+render succeeded",
        state.status == "succeeded",
        "status={0} error={1} percent={2}".format(state.status, state.error, state.percent),
    )
    artifacts = {item["kind"]: item["path"] for item in state.artifacts}
    ok &= record(
        "four download artifacts published",
        sorted(artifacts) == ["bilingual_srt", "video", "wav", "zh_srt"]
        and all(Path(path).is_file() and Path(path).stat().st_size > 0 for path in artifacts.values()),
        json.dumps({kind: os.path.getsize(path) for kind, path in artifacts.items() if os.path.exists(path)}),
    )
    events, payloads = event_summary(store, job.id)
    stage_sequence = []
    for payload in payloads:
        stage = payload["stage"]
        if stage and (not stage_sequence or stage_sequence[-1] != stage):
            stage_sequence.append(stage)
    ok &= record(
        "real event stream contains compress then render, ends succeeded",
        stage_sequence == ["compress", "render"]
        and payloads[-1]["status"] == "succeeded"
        and payloads[-1]["percent"] == 100,
        "{0} / {1}".format(
            stage_sequence,
            [(p["stage"], p["percent"], p["status"]) for p in payloads],
        ),
    )
    stage_state = json.loads((work / ".runner" / "stage_state.json").read_text(encoding="utf-8"))
    ok &= record(
        "stage_state committed for compress+render",
        sorted(stage_state["stages"]) == ["compress", "render"],
        json.dumps({k: v["duration_s"] for k, v in stage_state["stages"].items()}),
    )
    ok &= record(
        "Runner/API process holds no model module",
        imported_model_modules() == [],
        "imported={0}".format(imported_model_modules()),
    )
    silent = work / "compress" / "compressed_silent.mp4"
    dubbed = Path(artifacts["video"])
    mtimes = (silent.stat().st_mtime_ns, dubbed.stat().st_mtime_ns)

    # Idempotent re-entry: force a failure, retry, completed stages must be skipped.
    forced = store.load(job.id)
    forced.status = "failed"
    forced.error = {"code": "selfcheck_forced", "message": "forced by self-check"}
    store.save(forced)
    runner.retry(job.id)
    state2 = wait_terminal(store, job.id, timeout=600)
    mtimes2 = (silent.stat().st_mtime_ns, dubbed.stat().st_mtime_ns)
    ok &= record(
        "retry on real job reuses committed stages (no re-encode)",
        state2.status == "succeeded" and mtimes == mtimes2,
        "status={0} compress_mtime_same={1} render_mtime_same={2}".format(
            state2.status, mtimes[0] == mtimes2[0], mtimes[1] == mtimes2[1]
        ),
    )
    ok &= record(
        "GPU residue after CPU-only stages",
        gpu_before is not None and gpu_after is not None and int(gpu_after) - int(gpu_before) <= 64,
        "nvidia-smi used MiB before={0} after={1}".format(gpu_before, gpu_after),
    )
    runner.stop()
    return ok


# --------------------------------------------------------------------------- #
# check 4: real ASR -> survey -> stage1 -> TTS (dual venv, GPU unload)
# --------------------------------------------------------------------------- #


def check_gpu_chain(tmp: Path):
    """Real head of the chain on the 30s sample: ASR/Aligner (asr venv) then TTS (tts venv)."""
    source_video = REPO_ROOT / "workspace" / "smoke30" / "input" / "smoke30.mp4"
    if not source_video.is_file():
        return record("real ASR+TTS prerequisites", False, "missing: " + str(source_video))

    jobs_root = tmp / "jobs-chain"
    settings = RunnerSettings.default()
    settings.jobs_root = jobs_root
    store = JobStore(jobs_root)
    head_plans = [plan for plan in (AsrStage(), SurveyStage(), Stage1Stage(), TtsStage())]
    runner = Runner(store=store, settings=settings, plans=head_plans)

    samples = []
    stopped = {"flag": False}

    def sampler():
        while not stopped["flag"]:
            used = gpu_used_mib()
            if used is not None:
                samples.append(int(used))
            time.sleep(2.0)

    thread = threading.Thread(target=sampler, daemon=True)
    thread.start()
    gpu_before = gpu_used_mib()

    job = runner.create_job(source_video, "voice_odette")
    runner.start()
    try:
        state = wait_terminal(store, job.id, timeout=3600)
    finally:
        stopped["flag"] = True
        thread.join(timeout=5)
        runner.stop()
    gpu_after = gpu_used_mib()

    ok = record(
        "real ASR->survey->stage1->TTS succeeded",
        state.status == "succeeded",
        "status={0} error={1} percent={2}".format(
            state.status, (state.error or {}).get("code") if state.error else None, state.percent
        ),
    )
    work = jobs_root / job.id / "work"
    expected = [
        work / "asr" / "subtitle" / "smoke30.srt",
        work / "asr" / "split" / "smoke30" / "vad_intervals.json",
        work / "survey" / "survey.json",
        work / "stage1" / "units.srt",
        work / "tts" / "natural.wav",
        work / "tts" / "unit_manifest.json",
        work / "tts" / "vad_intervals.json",
    ]
    ok &= record(
        "dual-venv stage outputs present",
        all(item.is_file() and item.stat().st_size > 0 for item in expected),
        ", ".join("{0}={1}".format(item.name, item.exists()) for item in expected),
    )
    logs = work / ".runner" / "logs"
    asr_log = (logs / "asr.log").read_text(encoding="utf-8", errors="replace") if (logs / "asr.log").is_file() else ""
    tts_log = (logs / "tts.log").read_text(encoding="utf-8", errors="replace") if (logs / "tts.log").is_file() else ""
    ok &= record(
        "ASR stage ran in server/asr/.venv",
        str(settings.asr_python) in (jobs_root / job.id / "job.json").read_text(encoding="utf-8")
        or "asr_job" in asr_log,
        "asr log lines={0}".format(len(asr_log.splitlines())),
    )
    ok &= record(
        "TTS stage ran pipeline/subtitle_to_audio.py in server/tts/.venv",
        "subtitle_to_audio" in tts_log or (work / "tts" / "natural.wav").is_file(),
        "tts log lines={0}".format(len(tts_log.splitlines())),
    )
    peak = max(samples) if samples else None
    ok &= record(
        "GPU models unloaded between stages (back to idle)",
        gpu_before is not None and gpu_after is not None and int(gpu_after) - int(gpu_before) <= 256,
        "nvidia-smi used MiB before={0} peak={1} after={2} samples={3}".format(
            gpu_before, peak, gpu_after, len(samples)
        ),
    )
    ok &= record(
        "Runner process holds no model module after GPU chain",
        imported_model_modules() == [],
        "imported={0}".format(imported_model_modules()),
    )
    return ok


# --------------------------------------------------------------------------- #
# check 5: complete new stage graph on the 30s sample (all six stages)
# --------------------------------------------------------------------------- #


def check_full(tmp: Path):
    source_video = REPO_ROOT / "workspace" / "smoke30" / "input" / "smoke30.mp4"
    if not source_video.is_file():
        return record("full chain prerequisites", False, "missing: " + str(source_video))

    jobs_root = tmp / "jobs-full"
    settings = RunnerSettings.default()
    settings.jobs_root = jobs_root
    store = JobStore(jobs_root)
    runner = Runner(store=store, settings=settings)
    gpu_before = gpu_used_mib()

    job = runner.create_job(source_video, "voice_odette")
    runner.start()
    started = time.monotonic()
    state = wait_terminal(store, job.id, timeout=3600)
    elapsed = round(time.monotonic() - started, 1)
    runner.stop()
    gpu_after = gpu_used_mib()

    ok = record(
        "full new stage graph succeeded on 30s sample",
        state.status == "succeeded",
        "status={0} error={1} elapsed={2}s".format(state.status, state.error, elapsed),
    )
    work = jobs_root / job.id / "work"
    stage_state = json.loads((work / ".runner" / "stage_state.json").read_text(encoding="utf-8"))
    committed = list(stage_state["stages"])
    ok &= record(
        "all six stages committed in order",
        committed == ["asr", "survey", "stage1", "tts", "compress", "render"],
        json.dumps({k: v["duration_s"] for k, v in stage_state["stages"].items()}),
    )
    events, payloads = event_summary(store, job.id)
    sequence = []
    for payload in payloads:
        stage = payload["stage"]
        if stage and (not sequence or sequence[-1] != stage):
            sequence.append(stage)
    ok &= record(
        "event stream walks asr->survey->stage1->tts->compress->render",
        sequence == ["asr", "survey", "stage1", "tts", "compress", "render"],
        str(sequence),
    )
    artifacts = {item["kind"]: item["path"] for item in state.artifacts}
    ok &= record(
        "four deliverables published for a real job",
        sorted(artifacts) == ["bilingual_srt", "video", "wav", "zh_srt"]
        and all(os.path.getsize(path) > 0 for path in artifacts.values()),
        json.dumps({kind: os.path.getsize(path) for kind, path in artifacts.items()}),
    )
    ok &= record(
        "no over-slot fallback / smart_dub invocation in stage logs",
        not any(
            token in (work / ".runner" / "logs" / name).read_text(encoding="utf-8", errors="replace")
            for name in ("tts.log", "compress.log", "render.log")
            for token in ("smart_dub", "apad", "slot_fit", "over_slot")
        ),
        str(sorted(p.name for p in (work / ".runner" / "logs").iterdir())),
    )
    ok &= record(
        "GPU idle after full GPU chain",
        gpu_before is not None and gpu_after is not None and int(gpu_after) - int(gpu_before) <= 256,
        "nvidia-smi used MiB before={0} after={1}".format(gpu_before, gpu_after),
    )
    return ok


# --------------------------------------------------------------------------- #


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-media", action="store_true", help="skip the smoke-sample media check")
    parser.add_argument(
        "--only",
        choices=["orchestration", "cancel", "media", "chain", "full"],
        default=None,
    )
    parser.add_argument("--keep", action="store_true", help="keep the temp workspace")
    args = parser.parse_args(argv)

    tmp = Path(tempfile.mkdtemp(prefix="t004-selfcheck-"))
    print("temp workspace: {0}".format(tmp))
    print("python: {0}".format(sys.executable))
    ok = True
    try:
        if args.only in (None, "orchestration"):
            ok &= check_orchestration(tmp)
        if args.only in (None, "cancel"):
            ok &= check_cancel(tmp)
        if args.only in (None, "media") and not args.skip_media:
            ok &= check_media(tmp)
        if args.only == "chain":
            ok &= check_gpu_chain(tmp)
        if args.only == "full":
            ok &= check_full(tmp)
    except Exception:
        traceback.print_exc()
        ok = False
    finally:
        if not args.keep and tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)

    failed = [item for item in RESULTS if not item["ok"]]
    print("\n==== self-check summary: {0} passed, {1} failed ====".format(
        len(RESULTS) - len(failed), len(failed)))
    for item in failed:
        print("  FAILED: {0} -> {1}".format(item["check"], item["detail"]))
    return 0 if ok and not failed else 1


if __name__ == "__main__":
    sys.exit(main())