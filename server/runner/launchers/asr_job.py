"""ASR-stage launcher for the T-004 Runner (executed by the ASR venv).

Why this file exists
--------------------
``pipeline/asr/inference.py`` is the de-facto ASR/Aligner/refine/translate entry,
but it is a *repo-batch* script: it globs ``resource/video/*.mp4`` and writes
``resource/{audio,split,transcript,alignment,subtitle}`` + ``refine/`` with
module-level constants.  It exposes no per-job path arguments.

The Runner must never touch another job's data (and must never re-process the
long lectures already sitting in ``resource/video``), so this launcher runs in
the ASR venv **as a child process** and redirects those module constants to the
job's ``work/asr`` directory before calling the frozen ``inference.main()``.
No file under ``pipeline/`` is modified; the frozen entry point is invoked
as-is.  The Runner itself never imports pipeline or model code.

Usage (invoked by server/runner/stages.py):
  <asr venv python> server/runner/launchers/asr_job.py \
      --video <uploaded.mp4> --work-dir <job work>/asr
"""

from __future__ import annotations

import argparse
import importlib
import os
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
ASR_PACKAGE_ROOT = REPO_ROOT / "pipeline" / "asr"

# Sub-packages that import directory constants by name at import time.
_DIR_MODULES = (
    "pipeline.arbitrate",
    "pipeline.mapping",
    "pipeline.nlp_a",
    "pipeline.nlp_b",
    "pipeline.render",
    "pipeline.split",
    "pipeline.translate",
    "pipeline.edits",
    "pipeline.metrics",
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run pipeline/asr/inference.py against one job video with per-job output dirs"
    )
    parser.add_argument("--video", required=True, help="uploaded source video (mp4)")
    parser.add_argument("--work-dir", required=True, help="job work dir for the ASR stage")
    return parser


def _redirect_dirs(work_dir: Path) -> dict:
    """Point every ASR-chain directory constant at the job work dir."""
    dirs = {
        "RESOURCE_DIR": work_dir,
        "VIDEO_DIR": work_dir / "video",
        "AUDIO_DIR": work_dir / "audio",
        "SPLIT_DIR": work_dir / "split",
        "TRANSCRIPT_DIR": work_dir / "transcript",
        "ALIGNMENT_DIR": work_dir / "alignment",
        "SUBTITLE_DIR": work_dir / "subtitle",
        "REFINE_DIR": work_dir / "refine",
    }
    for path in dirs.values():
        path.mkdir(parents=True, exist_ok=True)

    # The `pipeline` package import below resolves to pipeline/asr/pipeline.
    sys.path.insert(0, str(ASR_PACKAGE_ROOT))
    inference = importlib.import_module("inference")  # pipeline/asr/inference.py
    stage_config = importlib.import_module("pipeline.config")

    targets = [inference, stage_config]
    for name in _DIR_MODULES:
        try:
            targets.append(importlib.import_module(name))
        except ImportError:
            continue

    for module in targets:
        for attr, value in dirs.items():
            if hasattr(module, attr):
                setattr(module, attr, value)
    return {"inference": inference, "dirs": dirs}


def main(argv=None) -> int:
    args = _build_parser().parse_args(argv)
    video = Path(args.video).resolve()
    work_dir = Path(args.work_dir).resolve()
    if not video.is_file():
        print("ERROR: video not found: {0}".format(video), file=sys.stderr, flush=True)
        return 3
    work_dir.mkdir(parents=True, exist_ok=True)

    state = _redirect_dirs(work_dir)
    dirs = state["dirs"]
    inference = state["inference"]

    # Isolate the batch input dir: only this job's video may be visible.
    video_dir = dirs["VIDEO_DIR"]
    for stale in video_dir.glob("*.mp4"):
        if stale.stem != video.stem:
            stale.unlink()
    staged = video_dir / "{0}.mp4".format(video.stem)
    if not (staged.is_file() and staged.stat().st_size == video.stat().st_size):
        shutil.copy2(video, staged)

    print(
        "[asr_job] video={0} work={1} video_dir={2}".format(video, work_dir, video_dir),
        flush=True,
    )
    code = inference.main()
    try:
        code = int(code)
    except (TypeError, ValueError):
        code = 0
    print("[asr_job] inference.main() -> {0}".format(code), flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())