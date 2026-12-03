"""Stage graph of the frozen pipeline: ASR -> survey -> stage1 -> TTS -> compress -> render.

T-004 (rev. frozen 2026-11-28): the old C/A/B slot stuffing, over-slot fallback
and ``apad`` orchestration are **removed**.  The main chain is

    ASR/Aligner/refine (server/asr/.venv)
      -> Stage0 survey (parameters for Stage1)
      -> Stage1 semantic units  (pipeline/stage1_segment.py)
      -> natural unit TTS       (pipeline/subtitle_to_audio.py, server/tts/.venv)
      -> compress               (pipeline/stage3_compress.py, CPU ffmpeg)
      -> render burn-in/mux     (pipeline/stage4_render.py, CPU ffmpeg)

Every stage is one child process of its own venv, so the process exit is the
model-unload boundary required by DESIGN §4 (8 GB VRAM, strictly serial).
Each plan declares its own inputs/outputs, which gives atomic, idempotent
stage re-entry: a stage is committed only after all outputs exist.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any, Dict, List, Sequence

from .context import JobContext, asr_subtitle_path, prepare_stage_config
from .models import Stage

# T-067 (DESIGN §8.1 / SPEC §6): the ASR stage is *one* child process that runs
# extraction, split/VAD, ASR, forced alignment, refine and the translate step.
# Its whole band (``AsrStage.start_percent`` -> ``AsrStage.end_percent``) used to
# be one frozen number, so the UI sat at 2% for the entire ASR+align+translate
# run.  The band is therefore split into observable milestones: the Runner
# samples the job's own ``work/asr`` tree (never the child's stdout protocol)
# and advances the percent monotonically inside the band.
#
#   2  -> 30   asr proper   (wav extracted / VAD split / transcript)
#   30 -> 35   forced alignment
#   35 -> 40   translate     (per-unit progress from ``translate/units/*.json``)
ASR_MILESTONE_PERCENT = {
    "wav": 8.0,
    "split": 14.0,
    "transcript": 26.0,
    "alignment": 35.0,
}
# Lower/upper bound of the translate sub-phase inside the ASR band.
ASR_TRANSLATE_PERCENT = (35.0, 40.0)
# ``translate`` progress comes from ``units/*.json``; never report the last
# fraction of a point before the stage itself commits its end percent.
ASR_TRANSLATE_TAIL_RESERVE = 0.5


class StagePlan:
    """Declarative description of one pipeline stage (no side effects at import)."""

    stage = Stage.ASR
    venv = "media"
    start_percent = 0.0
    end_percent = 0.0
    label = "stage"
    timeout: "float | None" = None

    # ----------------------------------------------------------- contract ---

    def requires(self, ctx: JobContext) -> List[Path]:
        return []

    def outputs(self, ctx: JobContext) -> List[Path]:
        return []

    def prepare(self, ctx: JobContext) -> None:
        """Hook for derived per-job files (e.g. ``work/config.yaml``)."""

    def command(self, ctx: JobContext) -> List[str]:
        raise NotImplementedError

    def deliverables(self, ctx: JobContext) -> List[Dict[str, Any]]:
        """Downloadable artifacts produced by this stage: kind + src + dst."""
        return []

    def publish(self, ctx: JobContext) -> List[Dict[str, str]]:
        """Atomically place validated deliverables into ``output/``."""
        published: List[Dict[str, str]] = []
        for item in self.deliverables(ctx):
            src = Path(item["src"])
            dst = Path(item["dst"])
            if not src.is_file() or src.stat().st_size <= 0:
                continue
            if src.resolve() != dst.resolve():
                _publish_file(src, dst)
            published.append({"kind": str(item["kind"]), "path": str(dst)})
        return published

    def cwd(self, ctx: JobContext) -> Path:
        return ctx.repo_root

    def log_name(self) -> str:
        return str(self.stage.value)


def _publish_file(src: Path, dst: Path) -> Path:
    """Atomically publish a validated file into ``output/`` (hardlink or copy)."""
    src = Path(src)
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.parent / ".{0}.publish.tmp".format(dst.name)
    if tmp.exists():
        tmp.unlink()
    try:
        os.link(src, tmp)
    except OSError:
        shutil.copy2(src, tmp)
    os.replace(tmp, dst)
    return dst


class AsrStage(StagePlan):
    """ASR + aligner + refine + translate, one child of the ASR venv.

    ``start_percent``/``end_percent`` stay the frozen 2 -> 40 band (T-004); the
    sub-band milestones live in :data:`ASR_MILESTONE_PERCENT` and
    :data:`ASR_TRANSLATE_PERCENT` and are only *read* by the Runner (T-067).
    """

    stage = Stage.ASR
    venv = "asr"
    start_percent = 2
    end_percent = 40
    label = "asr"

    def requires(self, ctx: JobContext) -> List[Path]:
        return [ctx.video] if ctx.video else []

    def outputs(self, ctx: JobContext) -> List[Path]:
        base = ctx.paths.stage_dir("asr")
        return [
            base / "subtitle" / "{0}.srt".format(ctx.stem),
            base / "subtitle" / "{0}.en.srt".format(ctx.stem),
            base / "split" / ctx.stem / "vad_intervals.json",
            base / "audio" / "{0}.wav".format(ctx.stem),
            base / "alignment" / ctx.stem / "full.json",
            base / "transcript" / ctx.stem / "full.txt",
        ]

    def command(self, ctx: JobContext) -> List[str]:
        launcher = ctx.repo_root / "server" / "runner" / "launchers" / "asr_job.py"
        return [
            str(ctx.python_for(self.venv)),
            str(launcher),
            "--video",
            str(ctx.video),
            "--work-dir",
            str(ctx.paths.stage_dir("asr")),
        ]


class SurveyStage(StagePlan):
    stage = Stage.SURVEY
    venv = "asr"
    start_percent = 40
    end_percent = 45
    label = "survey"

    def prepare(self, ctx: JobContext) -> None:
        # survey.json measures the ASR-produced source subtitle, so this stage
        # always runs after ASR; it derives the per-job stage config too.
        prepare_stage_config(ctx)

    def requires(self, ctx: JobContext) -> List[Path]:
        subtitle = asr_subtitle_path(ctx)
        return [ctx.video, subtitle] if subtitle else ([ctx.video] if ctx.video else [])

    def outputs(self, ctx: JobContext) -> List[Path]:
        return [ctx.paths.stage_dir("survey") / "survey.json"]

    def command(self, ctx: JobContext) -> List[str]:
        return [
            str(ctx.python_for(self.venv)),
            str(ctx.repo_root / "pipeline" / "stage0_survey.py"),
            "--config",
            str(ctx.stage_config),
            "--work-dir",
            str(ctx.paths.stage_dir("survey")),
        ]


class Stage1Stage(StagePlan):
    stage = Stage.STAGE1
    venv = "asr"
    start_percent = 45
    end_percent = 55
    label = "stage1"

    def prepare(self, ctx: JobContext) -> None:
        prepare_stage_config(ctx)

    def requires(self, ctx: JobContext) -> List[Path]:
        subtitle = asr_subtitle_path(ctx)
        survey = ctx.paths.stage_dir("survey") / "survey.json"
        return [subtitle, survey] if subtitle else [survey]

    def outputs(self, ctx: JobContext) -> List[Path]:
        base = ctx.paths.stage_dir("stage1")
        return [base / "units.json", base / "units.srt"]

    def command(self, ctx: JobContext) -> List[str]:
        return [
            str(ctx.python_for(self.venv)),
            str(ctx.repo_root / "pipeline" / "stage1_segment.py"),
            "--srt",
            str(asr_subtitle_path(ctx)),
            "--bilingual",
            "--work-dir",
            str(ctx.paths.stage_dir("stage1")),
            "--config",
            str(ctx.stage_config),
            "--survey",
            str(ctx.paths.stage_dir("survey") / "survey.json"),
        ]


class TtsStage(StagePlan):
    """Sole production TTS entry: pipeline/subtitle_to_audio.py (never smart_dub)."""

    stage = Stage.TTS
    venv = "tts"
    start_percent = 55
    end_percent = 85
    label = "tts"

    def prepare(self, ctx: JobContext) -> None:
        prepare_stage_config(ctx)

    def requires(self, ctx: JobContext) -> List[Path]:
        base = ctx.paths.stage_dir("stage1")
        asr_base = ctx.paths.stage_dir("asr")
        required = [
            base / "units.srt",
            asr_subtitle_path(ctx),
            asr_base / "split" / ctx.stem / "vad_intervals.json",
        ]
        prompt = ctx.uploaded_voice_prompt()
        if prompt is not None:
            # The zero-shot reference pair must be intact before the TTS venv
            # is ever started: pipeline/subtitle_to_audio.py reads prompt.lab
            # from the same directory as the wav (DESIGN §7.4).
            required.extend([prompt, prompt.with_suffix(".lab")])
        return required

    def outputs(self, ctx: JobContext) -> List[Path]:
        base = ctx.paths.stage_dir("tts")
        return [
            base / "natural.wav",
            base / "natural.srt",
            base / "unit_manifest.json",
            base / "vad_intervals.json",
            base / "tts_decisions.json",
        ]

    def command(self, ctx: JobContext) -> List[str]:
        base = ctx.paths.stage_dir("tts")
        asr_base = ctx.paths.stage_dir("asr")
        prompt = ctx.uploaded_voice_prompt()
        if prompt is None:
            # Builtin voice: byte-identical to the pre-T-014 argv.
            voice_args = ["--voice", ctx.voice_arg()]
        else:
            # Uploaded zero-shot voice (DESIGN §7.4): pipeline/subtitle_to_audio.py
            # reads prompt.lab from the same directory itself; --voice is omitted.
            voice_args = ["--prompt-wav", str(prompt)]
        return [
            str(ctx.python_for(self.venv)),
            str(ctx.repo_root / "pipeline" / "subtitle_to_audio.py"),
            "--srt",
            str(ctx.paths.stage_dir("stage1") / "units.srt"),
            "--source-srt",
            str(asr_subtitle_path(ctx)),
            # Mandatory: without it the manifest lacks source-side intervals and
            # compress cannot classify pure blanks.
            "--vad-intervals",
            str(asr_base / "split" / ctx.stem / "vad_intervals.json"),
            "--config",
            str(ctx.stage_config),
            *voice_args,
            "--output",
            str(base / "natural.wav"),
            "--natural-srt",
            str(base / "natural.srt"),
            "--manifest",
            str(base / "unit_manifest.json"),
            "--vad-intervals-json",
            str(base / "vad_intervals.json"),
            "--decisions-json",
            str(base / "tts_decisions.json"),
            "--clips-dir",
            str(base / "clips"),
        ]


class CompressStage(StagePlan):
    """T-012: audio-led time compression; CPU ffmpeg only, owns the timeline."""

    stage = Stage.COMPRESS
    venv = "media"
    start_percent = 85
    end_percent = 95
    label = "compress"

    def prepare(self, ctx: JobContext) -> None:
        prepare_stage_config(ctx)

    def requires(self, ctx: JobContext) -> List[Path]:
        tts = ctx.paths.stage_dir("tts")
        return [
            ctx.video,
            tts / "unit_manifest.json",
            tts / "vad_intervals.json",
            tts / "natural.wav",
        ]

    def outputs(self, ctx: JobContext) -> List[Path]:
        base = ctx.paths.stage_dir("compress")
        return [
            base / "compress_map.json",
            base / "compressed_silent.mp4",
            base / "final.wav",
            base / "bilingual.srt",
            base / "zh.srt",
        ]

    def command(self, ctx: JobContext) -> List[str]:
        tts = ctx.paths.stage_dir("tts")
        base = ctx.paths.stage_dir("compress")
        return [
            str(ctx.python_for(self.venv)),
            str(ctx.repo_root / "pipeline" / "stage3_compress.py"),
            "--video",
            str(ctx.video),
            "--manifest",
            str(tts / "unit_manifest.json"),
            "--vad-intervals",
            str(tts / "vad_intervals.json"),
            "--audio",
            str(tts / "natural.wav"),
            "--out-dir",
            str(base),
            "--out-video",
            str(base / "compressed_silent.mp4"),
            "--out-audio",
            str(base / "final.wav"),
            "--out-zh-srt",
            str(base / "zh.srt"),
            "--out-bilingual-srt",
            str(base / "bilingual.srt"),
            "--out-map",
            str(base / "compress_map.json"),
            "--config",
            str(ctx.stage_config),
        ]

    def publish(self, ctx: JobContext) -> List[Dict[str, str]]:
        return StagePlan.publish(self, ctx)

    def deliverables(self, ctx: JobContext) -> List[Dict[str, Any]]:
        base = ctx.paths.stage_dir("compress")
        return [
            {
                "kind": "bilingual_srt",
                "src": base / "bilingual.srt",
                "dst": ctx.paths.output / "bilingual.srt",
            },
            {"kind": "zh_srt", "src": base / "zh.srt", "dst": ctx.paths.output / "zh.srt"},
            {
                "kind": "wav",
                "src": base / "final.wav",
                "dst": ctx.paths.output / "final.wav",
            },
        ]


class RenderStage(StagePlan):
    """T-011: burn-in bilingual subtitles + mux only; never re-times the video."""

    stage = Stage.RENDER
    venv = "media"
    start_percent = 95
    end_percent = 99
    label = "render"

    def prepare(self, ctx: JobContext) -> None:
        prepare_stage_config(ctx)

    def requires(self, ctx: JobContext) -> List[Path]:
        base = ctx.paths.stage_dir("compress")
        return [
            base / "compressed_silent.mp4",
            base / "final.wav",
            base / "bilingual.srt",
            base / "compress_map.json",
        ]

    def outputs(self, ctx: JobContext) -> List[Path]:
        return [ctx.paths.output / "dubbed.mp4"]

    def command(self, ctx: JobContext) -> List[str]:
        base = ctx.paths.stage_dir("compress")
        return [
            str(ctx.python_for(self.venv)),
            str(ctx.repo_root / "pipeline" / "stage4_render.py"),
            "--video",
            str(base / "compressed_silent.mp4"),
            "--audio",
            str(base / "final.wav"),
            "--srt",
            str(base / "bilingual.srt"),
            "--compress-map",
            str(base / "compress_map.json"),
            "--out",
            str(ctx.paths.output / "dubbed.mp4"),
            "--work-dir",
            str(ctx.paths.stage_dir("render")),
            "--config",
            str(ctx.stage_config),
            "--check-frame",
            str(ctx.paths.stage_dir("render") / "frame_check.png"),
        ]

    def publish(self, ctx: JobContext) -> List[Dict[str, str]]:
        return StagePlan.publish(self, ctx)

    def deliverables(self, ctx: JobContext) -> List[Dict[str, Any]]:
        out = ctx.paths.output / "dubbed.mp4"
        return [{"kind": "video", "src": out, "dst": out}]


# Execution order == the frozen chain (no slot stuffing / over-slot fallback).
STAGE_PLANS: Sequence[StagePlan] = (
    AsrStage(),
    SurveyStage(),
    Stage1Stage(),
    TtsStage(),
    CompressStage(),
    RenderStage(),
)


__all__ = [
    "ASR_MILESTONE_PERCENT",
    "ASR_TRANSLATE_PERCENT",
    "ASR_TRANSLATE_TAIL_RESERVE",
    "AsrStage",
    "CompressStage",
    "RenderStage",
    "STAGE_PLANS",
    "Stage1Stage",
    "StagePlan",
    "SurveyStage",
    "TtsStage",
]