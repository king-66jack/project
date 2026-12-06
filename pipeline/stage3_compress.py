"""Stage 3: Compress —— 视频运动分析与时间压缩（SPEC §6 / DESIGN §5）。

音频（T-008 自然中文主音频）是时间轴主轴；本阶段压缩视频死时间去贴合主音频：
  - 纯空白（非语音 + 静态画面）：默认 8x；仅当空白 >= 30s 才裁切，裁后残留 <= 2s。
  - 语音 + 静态画面：按配音时长自由变速（可 >1x，也可 <1x 慢放）。
  - 语音 + 运动 / 非语音运动：限速 <= 1.2x，保护鼠标轨迹上下文。
  - 静态判定：YDIF < 0.05 持续 3s（5fps ffmpeg signalstats 取 YDIF，纯 CPU）。
  - 停顿：T-008 主音频已含单元边界 0.3s 基线停顿，本阶段只补“限速后视频仍比
    音频长”的余量静音，不拉伸音频、不再叠加 0.3s 基线。
  - 零源间隙（相邻单元源区间首尾相接、但自然配音有间隙）：不是错误，追加冻结帧
    region 承载该自然间隙时长（画面保持上一帧），停顿由音频间隙承担，映射仍连续。

输出（Compress 独占时间轴，Render 只烧录/mux）：
  - 连续压缩图 compress_map.json（逐段 src/out 区间、变速因子、裁切、停顿、校验）
  - 无声压缩片 compressed_silent.mp4（setpts 变速，无音频）
  - 最终 WAV final.wav（主音频 + 余量停顿，保持原生采样率，不重采样）
  - 最终时间轴中文 SRT zh.srt 与双语 SRT bilingual.srt（英上中下）；过长单元在
    显示层再切分为多条英中成对 sub-cue（只改 cue 粒度与显式折行，不改音频、
    不改时间轴、不改总时长）

新时长不变量：最终 WAV、无声压缩片、压缩图终点三者一致（两两差 <= 1 输出帧），
不与源时长比较（成片故意比源短）。

本模块只用 CPU（ffmpeg signalstats + numpy），不导入/加载任何 GPU 模型。

Usage:
  server/asr/.venv/Scripts/python.exe pipeline/stage3_compress.py \
      --video workspace/smoke30/input/smoke30.mp4 \
      --manifest workspace/smoke30/tts_work/t008_natural/unit_manifest.json \
      --vad-intervals workspace/smoke30/tts_work/t008_natural/vad_intervals.json \
      --audio workspace/smoke30/tts_work/t008_natural/natural.wav \
      --out-dir workspace/smoke30/compress_work
"""

import argparse
import copy
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import wave
from functools import lru_cache

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_CONFIG = os.path.join(ROOT, "pipeline", "config.yaml")

EPS = 1e-6
YDIF_RE = re.compile(r"lavfi\.signalstats\.YDIF=([0-9.eE+\-]+)")
FRAME_LINE_RE = re.compile(r"^frame:(\d+)\s+pts:\S+\s+pts_time:([0-9.]+)")


def _find(bin_name, fallback):
    return shutil.which(bin_name) or fallback


FFMPEG = _find("ffmpeg", r"D:\ffmpeg-8.0.1-essentials_build\bin\ffmpeg.exe")
FFPROBE = _find("ffprobe", r"D:\ffmpeg-8.0.1-essentials_build\bin\ffprobe.exe")

# stage3_compress 段必须给出的键（缺失即失败，不在代码里重复硬编码）
COMPRESS_KEYS = (
    "frame_sample_fps",
    "static_ydif_threshold",
    "static_min_seconds",
    "blank_speed",
    "motion_max_speed",
    "static_max_speed",
    "long_blank_cut_seconds",
    "long_blank_remainder_seconds",
    "silent_video_codec",
    "silent_video_crf",
    "silent_video_preset",
    "max_filter_segments",
    # T-008 主音频已含的单元基线停顿；记录在案，本阶段绝不再加第二份。
    "unit_pause_baseline_seconds",
)

# Lead 批准的默认阈值（配置段与之一致；测试可审计）
APPROVED_DEFAULTS = {
    "frame_sample_fps": 5,
    "static_ydif_threshold": 0.05,
    "static_min_seconds": 3.0,
    "blank_speed": 8.0,
    "motion_max_speed": 1.2,
    # 语音+静态是“自由变速”（契约不给上界）；此值只是防病态输入的实现安全上界。
    "static_max_speed": 100.0,
    "long_blank_cut_seconds": 30.0,
    "long_blank_remainder_seconds": 2.0,
    "unit_pause_baseline_seconds": 0.3,
}

BLANK = "blank"
SPEECH_STATIC = "speech_static"
SPEECH_MOTION = "speech_motion"
NONSPEECH_MOTION = "non_speech_motion"
# 冻结帧段：无源画面，画面停在上一帧，只占输出时长（零源间隙承载自然间隙）
FROZEN = "frozen"


class CompressError(RuntimeError):
    """Compress 阶段的受控失败（保留审计信息与原始 stderr）。"""

    def __init__(self, message, *, code=None, audit_path=None, violations=None):
        super().__init__(message)
        self.code = code
        self.audit_path = audit_path
        self.violations = list(violations or [])


class _SubtitleGateFailure(CompressError):
    """尚未落盘的硬门失败；compress 边界补齐输入指纹与失败审计。"""

    def __init__(self, message, *, violations, rules, frozen_units=None,
                 candidate_cues=None, invariants=None):
        super().__init__(message, code="subtitle_gate_failed", violations=violations)
        self.rules = rules
        self.frozen_units = frozen_units or []
        self.candidate_cues = candidate_cues or []
        self.invariants = invariants or {}


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------


def load_compress_config(path=None) -> dict:
    """读取并校验 stage3_compress 段；缺键或形态不对直接失败（F-05）。"""
    import yaml

    cfg_path = path or DEFAULT_CONFIG
    with open(cfg_path, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    section = cfg.get("stage3_compress")
    if not isinstance(section, dict):
        raise CompressError(f"{cfg_path} 缺少 stage3_compress 段")
    return validate_compress_config(section)


SUBTITLE_GATE_DEFAULTS = {
    "en_line_chars": 42,
    "zh_line_chars": 20,
    "max_lines": 2,
    "min_duration_seconds": 0.8,
}


def validate_subtitle_gate_config(section) -> dict:
    """T-025：阈值只能收紧，不能缺键、隐式转型或回退软门槛。"""
    expected = SUBTITLE_GATE_DEFAULTS
    if not isinstance(section, dict):
        raise _SubtitleGateFailure(
            "stage3_compress.subtitle_gate 必须是对象",
            violations=[{"language": "config", "actual": type(section).__name__,
                         "limit": "object", "reason": "invalid_type"}],
            rules=section,
        )
    violations = []
    for key, frozen in expected.items():
        if key not in section:
            violations.append({"language": "config", "actual": None,
                               "limit": frozen, "reason": "missing_key", "key": key})
            continue
        value = section[key]
        if key == "min_duration_seconds":
            valid_type = isinstance(value, (int, float)) and not isinstance(value, bool)
        else:
            valid_type = isinstance(value, int) and not isinstance(value, bool)
        if not valid_type:
            violations.append({"language": "config", "actual": value,
                               "limit": frozen, "reason": "invalid_type", "key": key})
        elif key == "min_duration_seconds":
            if not math.isfinite(value) or value < frozen:
                violations.append({"language": "config", "actual": value,
                                   "limit": frozen, "reason": "relaxed_rule", "key": key})
        elif value < 1 or value > frozen:
            violations.append({"language": "config", "actual": value,
                               "limit": frozen, "reason": "relaxed_rule", "key": key})
    if violations:
        raise _SubtitleGateFailure(
            "stage3_compress.subtitle_gate 配置非法（不得放宽冻结硬门）",
            violations=violations, rules=copy.deepcopy(section),
        )
    return {key: section[key] for key in expected}


def validate_compress_config(section: dict) -> dict:
    missing = [k for k in COMPRESS_KEYS if k not in section]
    if missing:
        raise CompressError(
            "stage3_compress 缺键 {}（F-05：pipeline/config.yaml 是数值唯一来源）".format(missing))
    cfg = dict(section)
    cfg["subtitle_gate"] = validate_subtitle_gate_config(section.get("subtitle_gate"))
    cfg["frame_sample_fps"] = float(section["frame_sample_fps"])
    cfg["static_ydif_threshold"] = float(section["static_ydif_threshold"])
    cfg["static_min_seconds"] = float(section["static_min_seconds"])
    cfg["blank_speed"] = float(section["blank_speed"])
    cfg["motion_max_speed"] = float(section["motion_max_speed"])
    cfg["static_max_speed"] = float(section["static_max_speed"])
    cfg["long_blank_cut_seconds"] = float(section["long_blank_cut_seconds"])
    cfg["long_blank_remainder_seconds"] = float(section["long_blank_remainder_seconds"])
    cfg["silent_video_codec"] = str(section["silent_video_codec"])
    cfg["silent_video_crf"] = int(section["silent_video_crf"])
    cfg["silent_video_preset"] = str(section["silent_video_preset"])
    cfg["max_filter_segments"] = int(section["max_filter_segments"])
    cfg["unit_pause_baseline_seconds"] = float(section["unit_pause_baseline_seconds"])

    if cfg["frame_sample_fps"] <= 0:
        raise CompressError("stage3_compress.frame_sample_fps 必须 > 0")
    if cfg["static_ydif_threshold"] <= 0:
        raise CompressError("stage3_compress.static_ydif_threshold 必须 > 0")
    if cfg["static_min_seconds"] <= 0:
        raise CompressError("stage3_compress.static_min_seconds 必须 > 0")
    for key in ("blank_speed", "motion_max_speed", "static_max_speed"):
        if cfg[key] <= 0:
            raise CompressError(f"stage3_compress.{key} 必须 > 0")
    if cfg["motion_max_speed"] > cfg["static_max_speed"]:
        raise CompressError(
            "stage3_compress.motion_max_speed 不应大于 static_max_speed"
            "（运动限速必须严于静态自由变速）")
    if cfg["long_blank_cut_seconds"] <= 0 or cfg["long_blank_remainder_seconds"] < 0:
        raise CompressError("stage3_compress 长空白裁切参数必须非负且阈值 > 0")
    if cfg["long_blank_remainder_seconds"] > cfg["long_blank_cut_seconds"]:
        raise CompressError(
            "stage3_compress.long_blank_remainder_seconds 不得大于 long_blank_cut_seconds")
    if cfg["max_filter_segments"] < 1:
        raise CompressError("stage3_compress.max_filter_segments 必须 >= 1")
    if cfg["unit_pause_baseline_seconds"] < 0:
        raise CompressError("stage3_compress.unit_pause_baseline_seconds 不得为负")
    return cfg


# ---------------------------------------------------------------------------
# 媒体探测
# ---------------------------------------------------------------------------


def _to_float(value, default=None):
    try:
        f = float(value)
    except (TypeError, ValueError):
        return default
    if f != f or f <= 0:
        return default
    return f


def _fps(value):
    try:
        num, den = str(value).split("/")
        num, den = float(num), float(den)
        if den == 0:
            return None
        return num / den
    except (ValueError, ZeroDivisionError):
        return None


def probe_media(path) -> dict:
    """ffprobe 媒体信息：容器、视频流、音频流时长与视频基本参数。"""
    if not os.path.exists(path):
        raise CompressError(f"媒体文件不存在：{path}")
    cmd = [
        FFPROBE, "-v", "error", "-show_entries",
        "format=duration:stream=index,codec_type,codec_name,width,height,"
        "r_frame_rate,avg_frame_rate,duration,nb_frames,sample_rate,channels",
        "-of", "json", path,
    ]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0:
        raise CompressError(
            f"ffprobe 失败（{path}）：{proc.stderr.decode('utf-8', 'replace')[-1500:]}")
    data = json.loads(proc.stdout.decode("utf-8", "replace"))
    streams = data.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), {})
    a = next((s for s in streams if s.get("codec_type") == "audio"), {})
    return {
        "path": os.path.abspath(path),
        "format_duration": _to_float(data.get("format", {}).get("duration")),
        "video": {
            "codec": v.get("codec_name"),
            "width": v.get("width"),
            "height": v.get("height"),
            "fps": _fps(v.get("avg_frame_rate")) or _fps(v.get("r_frame_rate")),
            "r_frame_rate": v.get("r_frame_rate"),
            "duration": _to_float(v.get("duration")),
            "nb_frames": int(v["nb_frames"]) if str(v.get("nb_frames", "")).isdigit() else None,
        } if v else None,
        "audio": {
            "codec": a.get("codec_name"),
            "sample_rate": _to_float(a.get("sample_rate")),
            "channels": a.get("channels"),
            "duration": _to_float(a.get("duration")),
        } if a else None,
    }


# ---------------------------------------------------------------------------
# 运动分析：5fps signalstats YDIF（纯 CPU）
# ---------------------------------------------------------------------------


def analyze_motion(video, cfg, fps=None) -> dict:
    """ffmpeg 5fps signalstats 取 YDIF，导出静态/运动区间（CPU only）。"""
    sample_fps = cfg["frame_sample_fps"]
    cmd = [
        FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin",
        "-i", os.path.abspath(video),
        "-an", "-sn", "-dn",
        "-vf", f"fps={sample_fps:g},signalstats,"
               f"metadata=mode=print:key=lavfi.signalstats.YDIF:file=-",
        "-f", "null", "-",
    ]
    proc = subprocess.run(cmd, capture_output=True)
    text = proc.stdout.decode("utf-8", "replace")
    if proc.returncode != 0:
        raise CompressError(
            "ffmpeg signalstats 运动分析失败："
            + proc.stderr.decode("utf-8", "replace")[-1500:])

    samples = _parse_ydif(text, sample_fps)
    if not samples:
        raise CompressError(f"signalstats 未产出 YDIF 样本：{video}")

    static = static_intervals_from_samples(
        samples, cfg["static_ydif_threshold"], cfg["static_min_seconds"], sample_fps)
    duration = samples[-1]["t"] + 1.0 / sample_fps
    motion = complement_intervals(static, duration)
    values = [s["ydif"] for s in samples]
    return {
        "method": "ffmpeg signalstats YDIF",
        "sample_fps": sample_fps,
        "static_ydif_threshold": cfg["static_ydif_threshold"],
        "static_min_seconds": cfg["static_min_seconds"],
        "sample_count": len(samples),
        "ydif_max": round(max(values), 6),
        "ydif_mean": round(sum(values) / len(values), 6),
        "motion_sample_count": sum(
            1 for s in samples if s["ydif"] >= cfg["static_ydif_threshold"]),
        "samples": [round(s["ydif"], 6) for s in samples],
        "static_intervals": static,
        "motion_intervals": motion,
    }


def _parse_ydif(text, sample_fps) -> list:
    """解析 metadata=print 输出：frame/pts_time + YDIF 值（每帧两行）。"""
    samples = []
    pending_t = None
    for line in text.splitlines():
        m = FRAME_LINE_RE.match(line.strip())
        if m:
            pending_t = float(m.group(2))
            continue
        y = YDIF_RE.search(line)
        if y:
            t = pending_t if pending_t is not None else len(samples) / sample_fps
            try:
                val = float(y.group(1))
            except ValueError:
                val = 0.0
            samples.append({"t": round(t, 6), "ydif": val})
            pending_t = None
    return samples


def static_intervals_from_samples(samples, threshold, min_seconds, sample_fps) -> list:
    """YDIF < threshold 连续 >= min_seconds 的区间判为静态。"""
    if not samples:
        return []
    min_count = max(1, int(math.ceil(min_seconds * sample_fps - EPS)))
    intervals = []
    run_start = None
    run_len = 0
    dt = 1.0 / sample_fps
    for i, s in enumerate(samples):
        low = s["ydif"] < threshold
        if low:
            if run_start is None:
                run_start = i
            run_len += 1
        else:
            if run_start is not None and run_len >= min_count:
                intervals.append({
                    "start": round(samples[run_start]["t"], 6),
                    "end": round(samples[i - 1]["t"] + dt, 6),
                })
            run_start, run_len = None, 0
    if run_start is not None and run_len >= min_count:
        intervals.append({
            "start": round(samples[run_start]["t"], 6),
            "end": round(samples[-1]["t"] + dt, 6),
        })
    return merge_intervals(intervals)


def merge_intervals(intervals, gap=1e-6) -> list:
    ordered = sorted(
        ({"start": float(s["start"]), "end": float(s["end"])}
         for s in intervals if float(s["end"]) > float(s["start"])),
        key=lambda s: s["start"])
    merged = []
    for span in ordered:
        if merged and span["start"] <= merged[-1]["end"] + gap:
            merged[-1]["end"] = max(merged[-1]["end"], span["end"])
        else:
            merged.append(dict(span))
    return merged


def complement_intervals(spans, duration) -> list:
    merged = merge_intervals(spans)
    out = []
    cursor = 0.0
    for span in merged:
        if span["start"] > cursor + EPS:
            out.append({"start": round(cursor, 6), "end": round(span["start"], 6)})
        cursor = max(cursor, span["end"])
    if duration > cursor + EPS:
        out.append({"start": round(cursor, 6), "end": round(float(duration), 6)})
    return out


def in_intervals(t, intervals) -> bool:
    for span in intervals:
        if span["start"] - EPS <= t <= span["end"] + EPS:
            return True
    return False


# ---------------------------------------------------------------------------
# 输入：单元 manifest 与 VAD 区间
# ---------------------------------------------------------------------------


def load_manifest(path, source_duration) -> dict:
    with open(path, "r", encoding="utf-8-sig") as f:
        data = json.load(f)
    units = data.get("units")
    if not isinstance(units, list) or not units:
        raise CompressError(f"unit_manifest.json 没有 units：{path}")
    normalized = []
    for i, u in enumerate(units, 1):
        try:
            s0 = float(u["source_start"])
            s1 = float(u["source_end"])
            n0 = float(u["natural_start"])
            n1 = float(u["natural_end"])
        except (KeyError, TypeError, ValueError) as exc:
            raise CompressError(f"manifest 单元 #{i} 缺源起止/自然起止：{exc}")
        if s1 <= s0 or n1 <= n0:
            # 0.1.7：0 时长源区间条目（0.1.5 旧 manifest 遗留，如「。」单元）不再
            # 杀作业——跳过并告警，与 TTS 侧剔除策略一致（stage1 units.json 实证
            # start==end=1391.968）。正常单元不受影响。
            print(f"WARN: manifest 单元 #{i} 起止非法，跳过："
                  f"source {s0}-{s1}, natural {n0}-{n1}", flush=True)
            continue
        s0, s1 = max(0.0, s0), min(source_duration, s1)
        if s1 - s0 <= EPS:
            continue
        normalized.append({
            "unit_id": str(u.get("unit_id") or f"unit_{i:04d}"),
            "unit_index": int(u.get("unit_index", i)),
            "source_start": s0,
            "source_end": s1,
            "natural_start": n0,
            "natural_end": n1,
            "natural_duration": float(u.get("natural_duration", n1 - n0)),
            "text_zh": str(u.get("text_zh") or ""),
            "text_en": str(u.get("text_en") or ""),
        })
    if not normalized:
        raise CompressError("manifest 单元在源视频范围内全部为空")
    normalized.sort(key=lambda u: u["source_start"])
    for prev, cur in zip(normalized, normalized[1:]):
        if cur["source_start"] < prev["source_end"] - 1e-3:
            raise CompressError(
                f"manifest 单元源区间重叠：{prev['unit_id']} -> {cur['unit_id']}")
        if cur["natural_start"] < prev["natural_end"] - 1e-3:
            raise CompressError(
                f"manifest 单元自然区间重叠：{prev['unit_id']} -> {cur['unit_id']}")
    return {
        "path": os.path.abspath(path),
        "natural_duration": _to_float(data.get("natural_duration")),
        "units": normalized,
    }


def load_vad(path) -> dict:
    """读取 T-008 落盘的 vad_intervals.json（source 侧真实 VAD）。"""
    with open(path, "r", encoding="utf-8-sig") as f:
        data = json.load(f)
    source = data.get("source") if isinstance(data, dict) else None
    warnings = []
    if isinstance(source, dict):
        speech = source.get("speech")
        if not isinstance(speech, list):
            speech = []
            warnings.append("vad_intervals.json 的 source.speech 缺失，按全语音处理")
    elif isinstance(source, list):
        speech = source
        warnings.append("vad_intervals.json 的 source 是列表，按 speech 区间处理")
    else:
        speech = []
        warnings.append("vad_intervals.json 缺 source 段，源侧按全语音处理")
    speech = merge_intervals(
        [{"start": float(s["start"]), "end": float(s["end"])} for s in speech])
    return {
        "path": os.path.abspath(path),
        "method": (source.get("method") if isinstance(source, dict) else None)
        or "silero_vad",
        "speech": speech,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# 时间段判定与压缩图
# ---------------------------------------------------------------------------


def _snap(t, fps, lo=None, hi=None):
    t = round(float(t) * fps) / fps
    if lo is not None:
        t = max(lo, t)
    if hi is not None:
        t = min(hi, t)
    return round(t, 6)


def classify_kind(speech, motion) -> str:
    if not speech:
        return NONSPEECH_MOTION if motion else BLANK
    return SPEECH_MOTION if motion else SPEECH_STATIC


def subdivide_region(rs, re, fps, speech_intervals, motion_intervals, start_index=0) -> list:
    """把 [rs, re] 按 VAD 与运动边界切成同质小段（帧网格对齐）。"""
    rs = _snap(rs, fps)
    re = _snap(re, fps)
    if re - rs < 1.0 / fps - EPS:
        return []
    boundaries = {rs, re}
    for iv in list(speech_intervals) + list(motion_intervals):
        for t in (iv["start"], iv["end"]):
            st = _snap(t, fps, rs, re)
            if rs + 1.0 / fps - EPS < st < re - 1.0 / fps + EPS:
                boundaries.add(st)
    marks = sorted(boundaries)
    pieces = []
    for i in range(len(marks) - 1):
        a, b = marks[i], marks[i + 1]
        if b - a < 1.0 / fps - EPS:
            continue
        mid = (a + b) / 2.0
        speech = in_intervals(mid, speech_intervals)
        motion = in_intervals(mid, motion_intervals)
        pieces.append({
            "src_start": a,
            "src_end": b,
            "duration": round(b - a, 6),
            "kind": classify_kind(speech, motion),
            "speech": speech,
            "motion": motion,
            "index": start_index + len(pieces),
        })
    return pieces


def merge_pieces(pieces) -> list:
    merged = []
    for p in pieces:
        if merged and merged[-1]["kind"] == p["kind"] \
                and abs(merged[-1]["src_end"] - p["src_start"]) < EPS:
            merged[-1]["src_end"] = p["src_end"]
            merged[-1]["duration"] = round(
                merged[-1]["src_end"] - merged[-1]["src_start"], 6)
        else:
            merged.append(dict(p))
    for i, p in enumerate(merged):
        p["index"] = i
    return merged


def apply_long_blank_cuts(pieces, cfg) -> tuple:
    """仅当纯空白 >= 30s 才裁切，裁后残留 <= 2s（保留尾部）。"""
    cut_seconds = cfg["long_blank_cut_seconds"]
    keep = cfg["long_blank_remainder_seconds"]
    out, cuts = [], []
    i = 0
    while i < len(pieces):
        p = pieces[i]
        if p["kind"] != BLANK:
            out.append(dict(p))
            i += 1
            continue
        j = i
        while j + 1 < len(pieces) and pieces[j + 1]["kind"] == BLANK \
                and abs(pieces[j]["src_end"] - pieces[j + 1]["src_start"]) < EPS:
            j += 1
        run_start, run_end = pieces[i]["src_start"], pieces[j]["src_end"]
        run_dur = run_end - run_start
        if run_dur >= cut_seconds - EPS:
            keep_start = round(run_end - keep, 6)
            if run_end - keep_start > EPS:
                out.append({
                    **{k: v for k, v in pieces[j].items() if k != "index"},
                    "src_start": keep_start,
                    "src_end": run_end,
                    "duration": round(run_end - keep_start, 6),
                    "index": len(out),
                })
            cuts.append({
                "kind": "long_blank_cut",
                "src_start": round(run_start, 6),
                "src_end": round(keep_start, 6),
                "removed_seconds": round(keep_start - run_start, 6),
                "blank_run_seconds": round(run_dur, 6),
                "kept_seconds": round(run_end - keep_start, 6),
            })
        else:
            for k in range(i, j + 1):
                out.append({**pieces[k], "index": len(out)})
        i = j + 1
    return out, cuts


def _sum(pieces, kind) -> float:
    return sum(p["duration"] for p in pieces if p["kind"] == kind)


def _segment_speed_limit(piece, cfg):
    """段/片段的变速上限；冻结帧不消耗源时间，返回 None（不受限速约束）。"""
    if piece.get("frozen"):
        return None
    if piece.get("motion"):
        return cfg["motion_max_speed"]
    if piece.get("kind") == BLANK:
        return cfg["blank_speed"]
    return cfg["static_max_speed"]


def _round_seg_end(seg_start, d_out, src_duration, limit):
    """把段输出终点舍入到 6 位小数，舍入若让变速因子越限则向上取整。

    舍入只能朝“记录值不越界”的方向走（最多加 1e-6 s）：绝不为了让数字好看
    而放宽 1.2x/8x 限速，也不把终点差留在压缩图里。
    """
    end = round(seg_start + d_out, 6)
    dur = end - seg_start
    if limit and dur > EPS and src_duration / dur > limit + 1e-9:
        need = src_duration / float(limit)
        end = math.ceil((seg_start + need) * 1e6 - 1e-9) / 1e6
        dur = end - seg_start
        if round(dur, 6) < need:
            end = round(end + 1e-6, 6)
            dur = end - seg_start
    return end, dur


def _segment_slack(seg, cfg) -> float:
    """该段还能缩短多少输出时长而不越速（运动段已在上限时余量为 0）。"""
    dur = float(seg.get("out_duration") or 0.0)
    if dur <= EPS:
        return 0.0
    limit = _segment_speed_limit(seg, cfg)
    if limit is None:
        return max(0.0, dur - EPS)
    return max(0.0, dur - float(seg.get("src_duration") or 0.0) / limit)


def allocate_region(pieces, budget, cfg) -> dict:
    """在固定音频预算内分配每类时间段的输出时长；不够时给单元边界余量停顿。"""
    blank = _sum(pieces, BLANK)
    static = _sum(pieces, SPEECH_STATIC)
    motion = _sum(pieces, SPEECH_MOTION) + _sum(pieces, NONSPEECH_MOTION)
    blank_speed = cfg["blank_speed"]
    static_max = cfg["static_max_speed"]
    motion_max = cfg["motion_max_speed"]

    blank_min = blank / blank_speed if blank else 0.0
    static_min = static / static_max if static else 0.0
    motion_min = motion / motion_max if motion else 0.0
    min_out = blank_min + static_min + motion_min
    budget = max(0.0, float(budget))

    pause = 0.0
    note = None
    if min_out > budget + EPS:
        pause = min_out - budget
        blank_out, static_out, motion_out = blank_min, static_min, motion_min
        if motion_min > 0 and motion_min - (min_out - budget) > 0:
            note = "motion_speed_limit"
        else:
            note = "speed_limit"
    else:
        blank_out = blank_min
        remaining = budget - blank_out
        if motion <= remaining + EPS:
            motion_out = motion
            static_out = max(0.0, remaining - motion_out)
        else:
            static_out = static_min
            motion_out = max(0.0, remaining - static_out)
            if motion_out > motion:
                motion_out = motion
                static_out = max(0.0, remaining - motion_out)
        # 单一类别区域（例如单元间隙只有空白）：吸收剩余预算，保持音频主轴
        leftover = budget - (blank_out + static_out + motion_out)
        if leftover > EPS:
            if static > EPS:
                static_out += leftover
            elif motion > EPS:
                motion_out += leftover
            else:
                blank_out += leftover
                note = "blank_speed_adjusted_for_audio_gap"

    region_out = blank_out + static_out + motion_out
    speeds = {
        BLANK: (blank / blank_out) if blank_out > EPS else None,
        SPEECH_STATIC: (static / static_out) if static_out > EPS else None,
        SPEECH_MOTION: (motion / motion_out) if motion_out > EPS else None,
    }
    for p in pieces:
        if p["kind"] == BLANK:
            src, out = blank, blank_out
        elif p["kind"] == SPEECH_STATIC:
            src, out = static, static_out
        else:
            src, out = motion, motion_out
        share = (p["duration"] / src) if src > EPS else 0.0
        p["out_duration"] = round(out * share, 6)
    # 浮点舍入后补齐到 region_out
    diff = round(region_out - sum(p["out_duration"] for p in pieces), 6)
    if pieces and abs(diff) > EPS:
        pieces[-1]["out_duration"] = round(pieces[-1]["out_duration"] + diff, 6)
    return {
        "budget": round(budget, 6),
        "region_out": round(region_out, 6),
        "pause": round(pause, 6),
        "pause_reason": note,
        "speeds": speeds,
        "min_out": round(min_out, 6),
        "sources": {"blank": round(blank, 6), "static": round(static, 6),
                    "motion": round(motion, 6)},
        "outputs": {"blank": round(blank_out, 6), "static": round(static_out, 6),
                    "motion": round(motion_out, 6)},
    }


def build_compression_map(units, source_duration, fps, speech_intervals,
                          motion_intervals, cfg) -> dict:
    """构造连续压缩图：逐段变速因子、裁切、余量停顿与终点。"""
    frame = 1.0 / fps
    source_duration = _snap(source_duration, fps)
    regions = []
    cuts = []

    first = units[0]
    head = _snap(first["source_start"], fps, 0.0, source_duration)
    if head >= frame - EPS:
        cuts.append({
            "kind": "head_trim",
            "src_start": 0.0,
            "src_end": head,
            "removed_seconds": head,
            "reason": "音频主轴从头开始，源片头死时间不进入最终时间轴",
        })

    for i, u in enumerate(units):
        s0 = _snap(u["source_start"], fps, 0.0, source_duration)
        s1 = _snap(u["source_end"], fps, 0.0, source_duration)
        budget = u["natural_end"] - u["natural_start"]
        regions.append({
            "region_kind": "unit",
            "unit_id": u["unit_id"],
            "src_start": s0,
            "src_end": s1,
            "natural_start": u["natural_start"],
            "natural_end": u["natural_end"],
            "budget": budget,
            "unit": u,
        })
        if i + 1 < len(units):
            n0 = _snap(units[i + 1]["source_start"], fps, 0.0, source_duration)
            gap_budget = max(0.0, units[i + 1]["natural_start"] - u["natural_end"])
            if n0 - s1 >= frame - EPS:
                regions.append({
                    "region_kind": "gap",
                    "unit_id": None,
                    "src_start": s1,
                    "src_end": n0,
                    "natural_start": u["natural_end"],
                    "natural_end": units[i + 1]["natural_start"],
                    "budget": gap_budget,
                })
            elif gap_budget > EPS and n0 <= s1 + EPS:
                cuts.append({
                    "kind": "zero_source_gap",
                    "src_start": s1,
                    "src_end": s1,
                    "removed_seconds": 0.0,
                    "kept_natural_gap_seconds": round(gap_budget, 6),
                    "reason": "自然间隙无对应源画面，视频保持上一帧（暂停由音频间隙承担）",
                })
                # 零源间隙不是错误（相邻完整单元首尾相接常见）：追加冻结帧 region，
                # 在压缩图里真正占住这段自然间隙的输出时长，画面冻结在上一帧；
                # 停顿来自 T-008 已落盘的音频间隙，这里不再补静音。
                regions.append({
                    "region_kind": "freeze",
                    "unit_id": None,
                    "src_start": s1,
                    "src_end": s1,
                    "natural_start": u["natural_end"],
                    "natural_end": units[i + 1]["natural_start"],
                    "budget": gap_budget,
                    "frozen": True,
                    "natural_gap_seconds": round(gap_budget, 6),
                })

    last = units[-1]
    tail_start = _snap(last["source_end"], fps, 0.0, source_duration)
    if source_duration - tail_start >= frame - EPS:
        cuts.append({
            "kind": "tail_trim",
            "src_start": tail_start,
            "src_end": source_duration,
            "removed_seconds": round(source_duration - tail_start, 6),
            "reason": "音频主轴在主音频末尾结束，源片尾死时间不进入最终时间轴",
        })

    segments = []
    pauses = []
    unit_rows = []
    region_rows = []
    out_cursor = 0.0
    for region in regions:
        if region.get("frozen"):
            # 冻结帧 region：无源画面，输出时长 = 自然间隙预算；画面停在上一帧。
            # 不补停顿（间隙已在 T-008 主音频内），因此不改变音频样本序列。
            region_out = max(0.0, float(region["budget"]))
            region["out_start"] = out_cursor
            region["out_end"] = out_cursor + region_out
            region["allocation"] = {
                "budget": round(region["budget"], 6),
                "region_out": round(region_out, 6),
                "pause": 0.0,
                "pause_reason": None,
                "speeds": {FROZEN: 0.0},
                "min_out": 0.0,
                "sources": {"frozen": 0.0},
                "outputs": {"frozen": round(region_out, 6)},
            }
            region["pause_seconds"] = 0.0
            region_rows.append(region)
            if region_out > EPS:
                segments.append({
                    "src_start": round(region["src_start"], 6),
                    "src_end": round(region["src_end"], 6),
                    "src_duration": 0.0,
                    "out_start": round(out_cursor, 6),
                    "out_end": round(out_cursor + region_out, 6),
                    "out_duration": round(region_out, 6),
                    # 冻结帧的变速因子：源画面不前进（不消耗源时间），
                    # 输出时长完全由自然间隙决定，故 speed = 0。
                    "speed": 0.0,
                    "kind": FROZEN,
                    "speech": False,
                    "motion": False,
                    "region_kind": region["region_kind"],
                    "unit_id": None,
                    "frozen": True,
                })
            out_cursor += region_out
            continue

        pieces = subdivide_region(
            region["src_start"], region["src_end"], fps,
            speech_intervals, motion_intervals) if region["src_end"] > region["src_start"] else []
        pieces = merge_pieces(pieces)
        pieces, region_cuts = apply_long_blank_cuts(pieces, cfg)
        cuts.extend(region_cuts)
        pieces = merge_pieces(pieces)

        if not pieces:
            region_pause = max(0.0, region["budget"])
            alloc = {"budget": region["budget"], "region_out": region_pause,
                     "pause": region_pause, "pause_reason": "no_source_frames",
                     "speeds": {}, "min_out": 0.0,
                     "sources": {}, "outputs": {}}
            if region_pause > EPS:
                pauses.append({
                    "after": region["unit_id"],
                    "natural_position": round(region["natural_end"], 6),
                    "output_position": round(out_cursor + region_pause, 6),
                    "seconds": round(region_pause, 6),
                    "reason": "no_source_frames",
                })
            region["out_start"] = out_cursor
            region["out_end"] = out_cursor + region_pause
            region["allocation"] = alloc
            region["pause_seconds"] = round(region_pause, 6)
            region_rows.append(region)
            out_cursor += region_pause
            if region["region_kind"] == "unit":
                unit_rows.append(region)
            continue

        alloc = allocate_region(pieces, region["budget"], cfg)
        region_out = alloc["region_out"]
        region["out_start"] = out_cursor
        region["out_end"] = out_cursor + region_out
        region["allocation"] = alloc
        region["pause_seconds"] = round(alloc["pause"], 6)
        region_rows.append(region)
        if region["region_kind"] == "unit":
            unit_rows.append(region)
        if alloc["pause"] > EPS:
            pauses.append({
                "after": region["unit_id"],
                "natural_position": round(region["natural_end"], 6),
                "output_position": round(out_cursor + region_out, 6),
                "seconds": alloc["pause"],
                "reason": alloc["pause_reason"] or "speed_limit",
            })

        seg_start = out_cursor
        for p in pieces:
            d_out = p["out_duration"]
            if d_out <= EPS:
                continue
            src_dur = round(p["src_end"] - p["src_start"], 6)
            # 6 位小数舍入有可能把“刚好卡在限速上限”的段放大到越界
            # （例如 0.4s/1.2 = 0.3333333 -> 0.333333 -> 1.200001x）。
            # 只允许把该段终点向上取整 <=1e-6，绝不让记录精度突破限速。
            seg_end, seg_dur = _round_seg_end(
                seg_start, d_out, src_dur, _segment_speed_limit(p, cfg))
            segments.append({
                "src_start": round(p["src_start"], 6),
                "src_end": round(p["src_end"], 6),
                "src_duration": src_dur,
                "out_start": round(seg_start, 6),
                "out_end": seg_end,
                "out_duration": round(seg_dur, 6),
                "speed": round(src_dur / seg_dur, 6) if seg_dur > EPS else 0.0,
                "kind": p["kind"],
                "speech": bool(p["speech"]),
                "motion": bool(p["motion"]),
                "region_kind": region["region_kind"],
                "unit_id": region["unit_id"],
            })
            seg_start += d_out
        out_cursor += region_out

    return {
        "source_duration": round(source_duration, 6),
        "fps": fps,
        "segments": segments,
        "cuts": cuts,
        "pauses": pauses,
        "regions": region_rows,
        "unit_rows": unit_rows,
        "total_output_duration": round(out_cursor, 6),
    }


# ---------------------------------------------------------------------------
# 帧级分配（保证无声压缩片帧数与压缩图终点一致）
# ---------------------------------------------------------------------------


def assign_output_frames(comp_map, cfg=None) -> list:
    """把每段输出时长映射到整数输出帧（累计取整，总帧=round(终点*fps)）。

    每个有源画面的段至少 1 帧；空白段帧数按 8x 向上取整（实际速度 <= 8x）。
    运动段额外保证帧级变速 <= motion_max_speed：差一帧时从相邻静态/空白段
    转移一帧（静态自由变速；空白转移后仍须 <= blank_speed），总帧数不变。
    若无任何非运动段可募帧（全运动输入），则该运动段自己多占输出帧（更慢），
    宁可总帧数超出终点帧数，也不留下 > motion_max_speed 的帧级速度；
    多出的帧由 compress() 在单元末尾补等长限速余量停顿承载。
    """
    fps = comp_map["fps"]
    cursor = 0.0
    rows = []
    for seg in comp_map["segments"]:
        f0 = int(round(cursor * fps))
        cursor += seg["out_duration"]
        f1 = int(round(cursor * fps))
        s0 = int(round(seg["src_start"] * fps))
        s1 = int(round(seg["src_end"] * fps))
        if seg.get("frozen"):
            # 冻结帧段：不消耗源帧，按压缩图时长占输出帧；素材取 s1 之前的上一帧。
            # 不足 1 输出帧的冻结不落地（与音频的终点差仍在 ≤1 帧容差内）。
            if f1 - f0 <= 0:
                continue
            rows.append({
                **seg,
                "src_start_frame": max(0, s0 - 1),
                "src_end_frame": max(1, s0),
                "input_frames": 0,
                "output_frames": f1 - f0,
                "frozen": True,
                "effective_speed": 0.0,
            })
            continue
        # 每个有源画面的段至少保留 1 输出帧：否则累计取整会整段消失，
        # 压缩图与视频在拼接处出现 1 帧以内的源时间跳空。
        n_out = max(1, f1 - f0)
        n_in = s1 - s0
        if n_in <= 0:
            continue
        if seg["kind"] == BLANK:
            # 空白段按 8x 向上取整帧数，保证实际空白速度不超过 blank_speed
            # （帧整数化只会更慢，不会出现 9x/12x 这类超速）。
            blank_speed = cfg["blank_speed"] if cfg is not None else 8.0
            n_out = max(1, int(math.ceil(n_in / float(blank_speed) - 1e-9)))
        rows.append({
            **seg,
            "src_start_frame": s0,
            "src_end_frame": s1,
            "input_frames": n_in,
            "output_frames": n_out,
            "effective_speed": round(n_in / float(n_out), 6),
        })

    if cfg is not None and rows:
        motion_max = cfg["motion_max_speed"]
        blank_max = cfg["blank_speed"]

        def can_donate(row, frames):
            if row["motion"] or row["output_frames"] - frames < 1:
                return False
            if row["kind"] == BLANK:
                return row["input_frames"] / float(row["output_frames"] - frames) \
                    <= blank_max + 1e-6
            return True

        for i, row in enumerate(rows):
            if not row["motion"]:
                continue
            need = int(math.ceil(row["input_frames"] / motion_max - 1e-9)) \
                - row["output_frames"]
            while need > 0:
                donor = next((r for r in rows[i + 1:] if can_donate(r, 1)), None)
                if donor is None:
                    donor = next((r for r in rows[:i] if can_donate(r, 1)), None)
                if donor is None:
                    break
                donor["output_frames"] -= 1
                row["output_frames"] += 1
                need -= 1
            if need > 0:
                # 全运动输入没有非运动段可募帧：宁可让该段多占输出帧（放慢，
                # 可读性更好），也绝不允许帧级 effective_speed 超过 1.2x。
                # 多出的输出帧由 compress() 在单元末尾补等长的限速余量停顿承载，
                # 从而终点仍与主音频一致。
                row["output_frames"] += need
            row["effective_speed"] = round(
                row["input_frames"] / float(row["output_frames"]), 6)

    # 强制最小 1 帧可能让总帧数超出终点帧数，多退少补（只动非运动段，
    # 空白段除非仍 <= blank_speed 否则不捐帧），总帧数严格等于终点。
    if rows:
        target = int(round(float(comp_map.get("total_output_duration") or cursor) * fps))
        blank_max = cfg["blank_speed"] if cfg is not None else 8.0
        total = sum(r["output_frames"] for r in rows)
        while target > 0 and total > target:
            donors = [
                r for r in rows
                if not r["motion"] and r["output_frames"] > 1
                and (r["kind"] != BLANK
                     or r["input_frames"] / float(r["output_frames"] - 1)
                     <= blank_max + 1e-6)
            ]
            if not donors:
                break
            donors.sort(key=lambda r: (r["kind"] == BLANK, -r["output_frames"]))
            donors[0]["output_frames"] -= 1
            total -= 1
        while target > 0 and total < target:
            receivers = [r for r in rows if not r["motion"]] or rows
            receivers.sort(key=lambda r: (r["kind"] == BLANK, -r["output_frames"]))
            receivers[0]["output_frames"] += 1
            total += 1

    f = 0
    for row in rows:
        row["out_start_frame"] = f
        f += row["output_frames"]
        row["effective_speed"] = round(
            row["input_frames"] / float(row["output_frames"]), 6)
    return rows


def _row_min_frames(row, cfg) -> int:
    """该行在限速内必须保留的最少输出帧（运动段 = ceil(源帧/1.2)）。"""
    if row.get("frozen"):
        return 1
    limit = _segment_speed_limit(row, cfg)
    if not limit:
        return 1
    return max(1, int(math.ceil(row["input_frames"] / float(limit) - 1e-9)))


def _frame_adjust_row(rows, delta, cfg):
    """挑一行吸收 ±1 帧末端微调；缩帧时绝不把任何段压过限速。"""
    if not rows:
        return None
    if delta > 0:
        cands = [r for r in rows if not r["motion"]] or rows
        return cands[-1]
    cands = [r for r in rows
             if r["output_frames"] - 1 >= _row_min_frames(r, cfg)]
    if not cands:
        return None
    cands.sort(key=lambda r: (r["motion"], r["kind"] == BLANK, -r["output_frames"]))
    return cands[0]


def _extend_last_segment(segments, extra, cfg):
    """末段延长 extra 秒（只会让该段更慢，永不越速），返回该段。"""
    last = segments[-1]
    end, dur = _round_seg_end(
        last["out_start"], last["out_duration"] + extra,
        last["src_duration"], _segment_speed_limit(last, cfg))
    last["out_end"] = end
    last["out_duration"] = round(dur, 6)
    if dur > EPS:
        last["speed"] = round(last["src_duration"] / dur, 6)
    return last


def absorb_end_delta(segments, shortfall, cfg) -> float:
    """把“最终 WAV 比压缩图短”的终点差回收进仍有速度余量的段。

    从尾部开始回收并同步平移后续段，保持映射连续；任何段都不会被压到
    > 1.2x（运动）/ > 8x（空白）。返回未能回收的余量（秒），由调用方按
    1 输出帧终点容差保留，绝不放宽限速。
    """
    need = max(0.0, float(shortfall))
    if need <= EPS or not segments:
        return 0.0
    for i in range(len(segments) - 1, -1, -1):
        seg = segments[i]
        slack = _segment_slack(seg, cfg)
        if slack <= EPS:
            continue
        take = min(slack, need)
        end, dur = _round_seg_end(
            seg["out_start"], seg["out_duration"] - take,
            seg["src_duration"], _segment_speed_limit(seg, cfg))
        actual = round(seg["out_end"] - end, 6)
        if actual <= EPS:
            continue
        seg["out_end"] = end
        seg["out_duration"] = round(dur, 6)
        if dur > EPS:
            seg["speed"] = round(seg["src_duration"] / dur, 6)
        for later in segments[i + 1:]:
            later["out_start"] = round(later["out_start"] - actual, 6)
            later["out_end"] = round(later["out_end"] - actual, 6)
        need = round(need - actual, 9)
        if need <= EPS:
            break
    return round(max(0.0, need), 9)


def _segment_filter(idx, row, fps):
    """单段滤镜：trim -> setpts 变速 -> fps 重采样 -> tpad/trim 精确帧数。

    fps 滤镜对非整数缩放会在段尾多/少 1-2 帧；随后 tpad 克隆补齐并用
    trim 截到 output_frames，保证每段输出帧数与压缩图严格一致（≤1 帧的
    画面重复/丢弃只发生在段尾，不改变时间轴）。

    冻结帧段（零源间隙）只取 s1 之前的最后一个源帧，用 tpad clone 撑满
    output_frames：画面不变，时长由自然间隙决定。
    """
    n_out = row["output_frames"]
    if row.get("frozen"):
        frame = row["src_start_frame"]
        hold = n_out / float(fps) + 0.5
        return (f"[b{idx}]trim=start_frame={frame}:end_frame={frame + 1},"
                f"setpts=PTS-STARTPTS,fps={fps:g},"
                f"tpad=stop_mode=clone:stop_duration={hold:.6f},"
                f"trim=start_frame=0:end_frame={n_out}[v{idx}]")
    n_in = row["input_frames"]
    if n_in <= 1:
        ratio = 1.0
    else:
        ratio = (n_out - 0.5) / (n_in - 1)
    chain = (f"[b{idx}]trim=start_frame={row['src_start_frame']}:"
             f"end_frame={row['src_end_frame']},setpts=(PTS-STARTPTS)*{ratio:.9f},"
             f"fps={fps:g},tpad=stop_mode=clone:stop_duration=5.000000,"
             f"trim=start_frame=0:end_frame={n_out}")
    return chain + f"[v{idx}]"


def build_filtergraph(rows, fps) -> str:
    k = len(rows)
    split = "".join(f"[b{i}]" for i in range(k))
    parts = [f"[0:v]split={k}{split}"]
    parts.extend(_segment_filter(i, row, fps) for i, row in enumerate(rows))
    concat_in = "".join(f"[v{i}]" for i in range(k))
    # concat 用“末帧 pts”推断单段时长，n_out=1 的段会被判定为 0 时长，
    # 在拼接处产生 1 帧重叠/微小时基漂移（实测 393 帧只占 15.60s）。
    # 拼接后按序号重排 pts，恢复严格 1/fps 的 CFR 网格（帧数与画面顺序不变）。
    parts.append(
        f"{concat_in}concat=n={k}:v=1:a=0,"
        f"setpts=N/({fps:g}*TB),format=yuv420p[out]")
    return ";".join(parts)


def _run_ffmpeg(cmd, label):
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0:
        raise CompressError(
            f"{label} 失败：\n" + proc.stderr.decode("utf-8", "replace")[-3000:]
            + f"\n命令：{' '.join(cmd)}")
    return proc


def render_silent_video(video, rows, fps, out, cfg, work_dir) -> dict:
    """按压缩图输出无声压缩片（setpts 变速，无音频，保持源分辨率/帧率）。"""
    if not rows:
        raise CompressError("压缩图没有可编码片段")
    out = os.path.abspath(out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    work_dir = os.path.abspath(work_dir)
    tmp_out = out + ".tmp.mp4"
    if os.path.exists(tmp_out):
        os.remove(tmp_out)

    max_seg = cfg["max_filter_segments"]
    groups = [rows[i:i + max_seg] for i in range(0, len(rows), max_seg)]
    chunk_dir = os.path.join(work_dir, "chunks")
    os.makedirs(chunk_dir, exist_ok=True)
    for f in os.listdir(chunk_dir):
        os.remove(os.path.join(chunk_dir, f))

    encode_base = [
        "-an", "-sn", "-dn", "-c:v", cfg["silent_video_codec"],
        "-crf", str(cfg["silent_video_crf"]), "-preset", cfg["silent_video_preset"],
        "-pix_fmt", "yuv420p",
    ]
    outputs = []
    for gi, group in enumerate(groups):
        graph = build_filtergraph(group, fps)
        chunk = os.path.abspath(os.path.join(chunk_dir, f"chunk_{gi:04d}.mp4"))
        cmd = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error", "-nostdin",
               "-i", os.path.abspath(video), "-filter_complex", graph,
               "-map", "[out]", *encode_base, chunk]
        _run_ffmpeg(cmd, f"无声压缩片编码（第 {gi + 1}/{len(groups)} 块）")
        outputs.append(chunk)

    if len(outputs) == 1:
        os.replace(outputs[0], tmp_out)
    else:
        list_path = os.path.join(chunk_dir, "concat.txt")
        with open(list_path, "w", encoding="utf-8") as f:
            for path in outputs:
                f.write("file '{}'\n".format(path.replace("\\", "/").replace("'", "'\\''")))
        cmd = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error", "-nostdin",
               "-f", "concat", "-safe", "0", "-i", list_path, "-c", "copy", tmp_out]
        _run_ffmpeg(cmd, "无声压缩片分块拼接")

    probe = probe_media(tmp_out)
    expected_frames = sum(int(r["output_frames"]) for r in rows)
    actual_frames = (probe.get("video") or {}).get("nb_frames")
    if actual_frames is not None and actual_frames != expected_frames:
        raise CompressError(
            f"无声压缩片帧数不符：期望 {expected_frames}，实际 {actual_frames}")
    os.replace(tmp_out, out)
    return {
        "output": out,
        "probe": probe,
        "expected_frames": expected_frames,
        "actual_frames": actual_frames,
        "chunks": len(groups),
    }


# ---------------------------------------------------------------------------
# 音频：主音频 + 仅运动限速余量停顿
# ---------------------------------------------------------------------------


def read_wav(path):
    """读取 WAV（float32 或 PCM），返回 float32 ndarray（samples, channels）与采样率。"""
    try:
        import soundfile as sf

        data, sr = sf.read(path, dtype="float32", always_2d=True)
        return data, int(sr)
    except Exception:
        cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin",
               "-i", os.path.abspath(path), "-f", "f32le", "-acodec", "pcm_f32le", "-"]
        proc = subprocess.run(cmd, capture_output=True)
        if proc.returncode != 0:
            raise CompressError(
                f"读取主音频失败（{path}）："
                + proc.stderr.decode("utf-8", "replace")[-1500:])
        probe = probe_media(path)
        if not probe.get("audio"):
            raise CompressError(f"主音频没有音频流：{path}")
        channels = int(probe["audio"]["channels"] or 1)
        sr = int(round(probe["audio"]["sample_rate"] or 0))
        if sr <= 0:
            raise CompressError(f"主音频采样率不可用：{path}")
        data = np.frombuffer(proc.stdout, dtype="<f4")
        if channels > 1:
            data = data.reshape(-1, channels)
        else:
            data = data.reshape(-1, 1)
        return np.ascontiguousarray(data, dtype=np.float32), sr


def write_wav_pcm16(path, data, sample_rate) -> None:
    """写 PCM16 WAV（保持原生采样率，不重采样）。"""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = f"{path}.tmp"
    pcm = np.clip(np.asarray(data, dtype=np.float32), -1.0, 1.0)
    pcm = np.round(pcm * 32767.0).astype("<i2")
    channels = 1 if pcm.ndim == 1 else pcm.shape[1]
    if pcm.ndim == 1:
        pcm = pcm.reshape(-1, 1)
    with wave.open(tmp, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(int(sample_rate))
        w.writeframes(pcm.tobytes())
    os.replace(tmp, path)


def assemble_final_audio(natural, sample_rate, regions_audio) -> tuple:
    """按区域顺序拼接主音频并在余量停顿处插入静音（不拉伸音频）。

    regions_audio: [{"natural_start","natural_end","pause_samples"}]，按自然时间升序。
    返回 (final_float32, pauses_seconds, tail_samples)。
    """
    total_samples = natural.shape[0]
    channels = natural.shape[1]
    pieces = []
    cursor = 0
    pauses = []
    for r in regions_audio:
        n0 = int(round(r["natural_start"] * sample_rate))
        n1 = int(round(r["natural_end"] * sample_rate))
        n0 = max(0, min(total_samples, n0))
        n1 = max(n0, min(total_samples, n1))
        if n0 > cursor:
            pieces.append(natural[cursor:n0])
        pieces.append(natural[n0:n1])
        cursor = max(cursor, n1)
        if r["pause_samples"] > 0:
            pieces.append(np.zeros((r["pause_samples"], channels), dtype=np.float32))
            pauses.append(r["pause_samples"] / float(sample_rate))
    tail = 0
    if cursor < total_samples:
        pieces.append(natural[cursor:])
        tail = total_samples - cursor
    if not pieces:
        return natural.copy(), pauses, tail
    return np.concatenate(pieces, axis=0), pauses, tail


# ---------------------------------------------------------------------------
# SRT
# ---------------------------------------------------------------------------


def fmt_ts(t: float) -> str:
    total_ms = int(round(float(t) * 1000))
    h, rem = divmod(total_ms, 3600000)
    m, rem = divmod(rem, 60000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_srt(path, entries, bilingual=False) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    lines = []
    for i, e in enumerate(entries, 1):
        lines.append(str(i))
        lines.append(f"{fmt_ts(e['start'])} --> {fmt_ts(e['end'])}")
        if bilingual and e.get("text_en"):
            lines.append(e["text_en"])
        if e.get("text_zh"):
            lines.append(e["text_zh"])
        lines.append("")
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# 显示级字幕再切分（只改烧录 SRT 的 cue 粒度，不改音频/时间轴）
# ---------------------------------------------------------------------------

# 兼容旧调用方的常量别名；生产硬门只读取 stage3_compress.subtitle_gate。
SUB_EN_LINE_CHARS = SUBTITLE_GATE_DEFAULTS["en_line_chars"]
SUB_ZH_LINE_CHARS = SUBTITLE_GATE_DEFAULTS["zh_line_chars"]
SUB_MAX_LINES = SUBTITLE_GATE_DEFAULTS["max_lines"]
SUB_MIN_CUE_SECONDS = SUBTITLE_GATE_DEFAULTS["min_duration_seconds"]

_EN_WORD_RE = re.compile(r"\S+")
# 中文行里的连续 ASCII 词（YouTube、Wi-Fi、3.5 等）作为一个整体，切点不得落在其中。
_ZH_ASCII_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9'’._+\-]*")
_EN_ABBREV = {"e.g.", "i.e.", "etc.", "vs.", "mr.", "dr.", "ms.", "u.s.", "fig.", "no.", "st."}
_ZH_SENT_END = "。！？!?…"
_ZH_CLAUSE_END = "，、；：,;:"
_ZH_CLOSERS = "”’」』）)】}>"
_ZH_OPENERS = "（(「『“‘【<{"
_ZH_WEAK_LEAD = "的了着过吗呢吧啊呀嘛"
_EN_WEAK_TAIL = {"the", "a", "an", "of", "to", "and", "in", "on", "at", "for",
                 "with", "that", "is", "are", "was", "were", "as", "by"}


def _normalize_text(text) -> str:
    """只统一换行；不 trim、不折叠空白、不做 Unicode 归一化。"""
    return str(text or "").replace("\r\n", "\n").replace("\r", "\n")


def _text_tokens(text, lang) -> list:
    """返回不可拆词元及其原始空白边界；词元本身绝不被切开。"""
    text = _normalize_text(text)
    tokens = []
    if lang == "en":
        for match in _EN_WORD_RE.finditer(text):
            tokens.append({"value": match.group(0), "start": match.start(),
                           "end": match.end(), "gap": text[match.start():match.start()]})
    else:
        i = 0
        while i < len(text):
            if text[i].isspace():
                i += 1
                continue
            match = _ZH_ASCII_RE.match(text, i)
            end = match.end() if match else i + 1
            tokens.append({"value": text[i:end], "start": i, "end": end,
                           "gap": text[:i]})
            i = end
    previous = 0
    for token in tokens:
        token["gap"] = text[previous:token["start"]]
        previous = token["end"]
    return tokens


def _text_units(text, lang) -> list:
    """兼容接口：英文按非空白词，中文按字（连续 ASCII 词整体）。"""
    return [token["value"] for token in _text_tokens(text, lang)]


def _unit_join(units, lang) -> str:
    return " ".join(units) if lang == "en" else "".join(units)


def _break_penalty(tokens, i, lang) -> float:
    """在 tokens[i] 之后切开的代价（越小越像自然语言边界）。"""
    if lang == "en":
        cur = tokens[i]["value"]
        if cur.lower() in _EN_ABBREV:
            return 40.0
        if cur[-1:] in "!?….":
            return 0.0
        if cur[-1:] in ",;:":
            return 6.0
        if cur[-1:] in "—–-":
            return 8.0
        if cur.lower() in _EN_WEAK_TAIL:
            return 42.0
        return 30.0
    cur = tokens[i]["value"]
    nxt = tokens[i + 1]["value"] if i + 1 < len(tokens) else ""
    if nxt and nxt in _ZH_CLOSERS:
        return 30.0
    if cur in _ZH_OPENERS:
        return 30.0
    if cur in _ZH_SENT_END:
        return 0.0
    if cur in _ZH_CLAUSE_END:
        return 6.0
    if cur in _ZH_CLOSERS:
        return 3.0
    if nxt and nxt in _ZH_WEAK_LEAD:
        return 30.0
    return 22.0


def _render_token_range(text, tokens, a, b, breaks=()) -> str:
    """渲染 [a,b) 词元；仅在词元边界插换行，边界空白可随切分移动。"""
    if a >= b:
        return ""
    out = tokens[a]["gap"] if a == 0 else ""
    for i in range(a, b):
        if i > a:
            out += "\n" if i in breaks else tokens[i]["gap"]
        out += tokens[i]["value"]
    if b == len(tokens):
        out += text[tokens[-1]["end"]:]
    return out


def _line_metrics(text) -> tuple:
    lines = text.split("\n")
    lengths = [len(line) for line in lines]
    return lines, lengths


def _wrap_token_range(text, tokens, a, b, limit, max_lines, lang) -> tuple:
    """在固定词元区间内找 ≤max_lines 的合法折行；不成功返回 None。"""
    if a >= b:
        return None

    @lru_cache(maxsize=None)
    def solve(start, lines_left):
        if start >= b:
            return (0, 0.0, ())
        best = None
        for end in range(start + 1, b + 1):
            segment = _render_token_range(text, tokens, start, end)
            lines, lengths = _line_metrics(segment)
            if any(not line.strip() for line in lines) or len(lines) > lines_left:
                continue
            if any(length > limit for length in lengths):
                continue
            rest = solve(end, lines_left - len(lines))
            if rest is None:
                continue
            # 平衡行长优先，其次偏好句读；不增加/删除任何非空白字符。
            balance = sum((length - limit) ** 2 for length in lengths)
            penalty = _break_penalty(tokens, end - 1, lang) if end < b else 0.0
            candidate = (len(lines) + rest[0], balance + penalty + rest[1],
                         (end,) + rest[2])
            if best is None or candidate[:2] < best[:2]:
                best = candidate
        return best

    result = solve(a, max_lines)
    if result is None:
        return None
    breaks = set(result[2])
    wrapped = _render_token_range(text, tokens, a, b, breaks)
    lines, lengths = _line_metrics(wrapped)
    if len(lines) > max_lines or any(length > limit for length in lengths):
        return None
    if any(not line.strip() for line in lines):
        return None
    return wrapped, result[1], lengths


def _partition_tokens(text, n, limit, max_lines, lang) -> tuple:
    """把文本恰好分成 n 个可折行片段，返回 (文本, 切点代价, 词元边界)。"""
    tokens = _text_tokens(text, lang)
    total = len(tokens)
    if n < 1 or n > total:
        return None
    capacity = limit * max_lines
    prefix = [0]
    for token in tokens:
        prefix.append(prefix[-1] + len(token["value"]))
    wraps = {}

    def wrap(a, b):
        key = (a, b)
        if key not in wraps:
            wraps[key] = _wrap_token_range(text, tokens, a, b, limit, max_lines, lang)
        return wraps[key]

    inf = float("inf")
    dp = [[inf] * (total + 1) for _ in range(n + 1)]
    back = [[-1] * (total + 1) for _ in range(n + 1)]
    dp[0][0] = 0.0
    for k in range(1, n + 1):
        for end in range(k, total + 1):
            for start in range(k - 1, end):
                if dp[k - 1][start] == inf:
                    continue
                # 非空白字符是行长下界；超出总行容量立即停止扩大片段。
                if prefix[end] - prefix[start] > capacity:
                    continue
                result = wrap(start, end)
                if result is None:
                    continue
                penalty = _break_penalty(tokens, start - 1, lang) if start else 0.0
                cost = dp[k - 1][start] + result[1] + penalty
                if cost < dp[k][end]:
                    dp[k][end], back[k][end] = cost, start
    if dp[n][total] == inf:
        return None
    bounds, end = [total], total
    for k in range(n, 0, -1):
        end = back[k][end]
        bounds.append(end)
    bounds.reverse()
    parts = [wrap(a, b)[0] for a, b in zip(bounds, bounds[1:])]
    return parts, dp[n][total], bounds


def _min_feasible_parts(text, limit, max_lines, lang) -> int:
    tokens = _text_tokens(text, lang)
    if not tokens:
        return 0
    total = len(tokens)
    prefix = [0]
    for token in tokens:
        prefix.append(prefix[-1] + len(token["value"]))
    dp = [0] + [total + 1] * total
    for end in range(1, total + 1):
        for start in range(end - 1, -1, -1):
            if prefix[end] - prefix[start] > limit * max_lines:
                break
            if _wrap_token_range(text, tokens, start, end, limit, max_lines, lang):
                dp[end] = min(dp[end], dp[start] + 1)
    return dp[total] if dp[total] <= total else total + 1


def _partition_detail(text, n, limit, lang) -> tuple:
    """兼容旧接口；limit 为单条总容量，按两行硬门折行。"""
    result = _partition_tokens(_normalize_text(text), n, limit, SUB_MAX_LINES, lang)
    if result is None:
        return [str(text)], float("inf"), max(0, len(str(text)) - limit)
    parts, penalty, _ = result
    return parts, penalty, 0


def _partition_text(text, n, limit, lang) -> list:
    return _partition_detail(text, n, limit, lang)[0]


def _min_pieces(text, limit, lang) -> int:
    return max(1, _min_feasible_parts(text, limit, SUB_MAX_LINES, lang))


def _wrap_lines(text, limit, lang, max_lines=SUB_MAX_LINES):
    """严格折行；不可容纳时原样返回，由硬门显式拒绝而非静默降级。"""
    text = _normalize_text(text)
    tokens = _text_tokens(text, lang)
    if not tokens:
        return text
    result = _wrap_token_range(text, tokens, 0, len(tokens), limit, max_lines, lang)
    return result[0] if result else text


def _readability_stats(cues, rules=None) -> dict:
    """统计最终 SRT；空行也计数，绝不过滤后伪装合格。"""
    rules = rules or SUBTITLE_GATE_DEFAULTS
    en_lines, zh_lines, over = [], [], []
    min_ms = int(math.ceil(rules["min_duration_seconds"] * 1000))
    for index, cue in enumerate(cues):
        e, el = _line_metrics(_normalize_text(cue.get("text_en")))
        z, zl = _line_metrics(_normalize_text(cue.get("text_zh")))
        duration = _timestamp_ms(cue["end"]) - _timestamp_ms(cue["start"])
        en_lines.append((len(e), max(el, default=0)))
        zh_lines.append((len(z), max(zl, default=0)))
        if (len(e) > rules["max_lines"] or len(z) > rules["max_lines"]
                or any(length > rules["en_line_chars"] for length in el)
                or any(length > rules["zh_line_chars"] for length in zl)
                or duration < min_ms or any(not line.strip() for line in e + z)):
            over.append({
                "unit_id": cue.get("unit_id"), "sub_cue_index": index,
                "start": cue.get("start"), "end": cue.get("end"),
                "duration_ms": duration,
                "en_lines": len(e), "en_max_chars": max(el, default=0),
                "zh_lines": len(z), "zh_max_chars": max(zl, default=0),
            })
    return {
        "en_target": f"<={rules['max_lines']} 行 x {rules['en_line_chars']} code points",
        "zh_target": f"<={rules['max_lines']} 行 x {rules['zh_line_chars']} code points",
        "en_max_lines": max((v[0] for v in en_lines), default=0),
        "en_max_line_chars": max((v[1] for v in en_lines), default=0),
        "zh_max_lines": max((v[0] for v in zh_lines), default=0),
        "zh_max_line_chars": max((v[1] for v in zh_lines), default=0),
        "min_duration_ms": min_ms,
        "over_limit_cues": over,
    }


def _wrap_entry(entry, rules=None) -> dict:
    rules = rules or SUBTITLE_GATE_DEFAULTS
    out = dict(entry)
    out["text_en"] = _normalize_text(entry.get("text_en"))
    out["text_zh"] = _normalize_text(entry.get("text_zh"))
    out["text_en"] = _wrap_lines(out["text_en"], rules["en_line_chars"], "en",
                                 rules["max_lines"])
    out["text_zh"] = _wrap_lines(out["text_zh"], rules["zh_line_chars"], "zh",
                                 rules["max_lines"])
    return out


def _choose_cue_parts(en, zh, n_start, n_cap, n_need) -> tuple:
    """兼容旧接口；生产规划使用 _plan_unit_cues 的严格可行性检查。"""
    best = None
    for n in range(max(1, n_start), max(1, n_cap) + 1):
        ep = _partition_tokens(_normalize_text(en), n, SUB_EN_LINE_CHARS,
                               SUB_MAX_LINES, "en")
        zp = _partition_tokens(_normalize_text(zh), n, SUB_ZH_LINE_CHARS,
                               SUB_MAX_LINES, "zh")
        if ep is None or zp is None:
            continue
        score = ep[1] + zp[1] + 6.0 * (n - 1)
        if best is None or score < best[0]:
            best = (score, n, ep[0], zp[0])
    return best[1:] if best else (1, [_normalize_text(en)], [_normalize_text(zh)])


def _timestamp_ms(value) -> int:
    """与 fmt_ts 完全一致，硬门只比较最终 SRT 的整数毫秒。"""
    return int(round(float(value) * 1000))


def _allocate_cue_durations(start_ms, end_ms, weights, min_ms) -> list:
    span = end_ms - start_ms
    count = len(weights)
    if count < 1 or span < count * min_ms:
        raise ValueError("frozen span has insufficient integer millisecond capacity")
    remaining = span - count * min_ms
    total_weight = float(sum(weights)) or float(count)
    raw = [remaining * weight / total_weight for weight in weights]
    extra = [int(math.floor(value)) for value in raw]
    left = remaining - sum(extra)
    order = sorted(range(count), key=lambda i: (-(raw[i] - extra[i]), i))
    for i in order[:left]:
        extra[i] += 1
    durations = [min_ms + value for value in extra]
    bounds, cursor = [start_ms], start_ms
    for duration in durations:
        cursor += duration
        bounds.append(cursor)
    bounds[-1] = end_ms
    return durations, bounds


def _cue_audit_row(cue, index) -> dict:
    en, en_lengths = _line_metrics(_normalize_text(cue.get("text_en")))
    zh, zh_lengths = _line_metrics(_normalize_text(cue.get("text_zh")))
    start_ms, end_ms = _timestamp_ms(cue["start"]), _timestamp_ms(cue["end"])
    return {
        "unit_id": cue.get("unit_id"), "sub_cue_index": index,
        "start": start_ms / 1000.0, "end": end_ms / 1000.0,
        "start_ms": start_ms, "end_ms": end_ms,
        "duration_ms": end_ms - start_ms,
        "en_lines": len(en), "zh_lines": len(zh),
        "en_line_lengths": en_lengths, "zh_line_lengths": zh_lengths,
    }


def _cue_violations(cue, index, rules) -> list:
    row = _cue_audit_row(cue, index)
    violations = []
    min_ms = int(math.ceil(rules["min_duration_seconds"] * 1000))
    if row["duration_ms"] < min_ms:
        violations.append({
            "unit_id": row["unit_id"], "sub_cue_index": index, "language": "cue",
            "actual": row["duration_ms"], "limit": min_ms, "reason": "duration_too_short",
            "start": row["start"], "end": row["end"],
        })
    for lang, line_key, length_key, limit_key in (
            ("en", "en_lines", "en_line_lengths", "en_line_chars"),
            ("zh", "zh_lines", "zh_line_lengths", "zh_line_chars")):
        lines = _line_metrics(_normalize_text(cue.get("text_" + lang)))[0]
        if not lines or any(not line.strip() for line in lines):
            violations.append({
                "unit_id": row["unit_id"], "sub_cue_index": index, "language": lang,
                "actual": lines, "limit": "non-empty lines", "reason": "blank_or_missing_text",
            })
        if row[line_key] > rules["max_lines"]:
            violations.append({
                "unit_id": row["unit_id"], "sub_cue_index": index, "language": lang,
                "actual": row[line_key], "limit": rules["max_lines"], "reason": "too_many_lines",
            })
        for line_index, length in enumerate(row[length_key]):
            if length > rules[limit_key]:
                violations.append({
                    "unit_id": row["unit_id"], "sub_cue_index": index, "language": lang,
                    "actual": length, "limit": rules[limit_key], "reason": "line_too_long",
                    "line_index": line_index,
                })
    return violations


def _nonwhite(text) -> str:
    return "".join(char for char in _normalize_text(text) if not char.isspace())


def _word_sequence(text, lang) -> list:
    if lang == "en":
        return _EN_WORD_RE.findall(_normalize_text(text))
    return _ZH_ASCII_RE.findall(_normalize_text(text))


def _unit_text_invariants(original, cues) -> dict:
    result = {}
    for lang in ("en", "zh"):
        source = _normalize_text(original.get("text_" + lang))
        candidate = "".join(cue.get("text_" + lang, "") for cue in cues)
        source_words = _word_sequence(source, lang)
        candidate_words = []
        for cue in cues:
            candidate_words.extend(_word_sequence(cue.get("text_" + lang, ""), lang))
        result[lang] = {
            "non_whitespace_preserved": _nonwhite(source) == _nonwhite(candidate),
            "word_sequence_preserved": source_words == candidate_words,
        }
    return result


def _validate_planned_unit(entry, cues, rules) -> tuple:
    violations = []
    for index, cue in enumerate(cues):
        violations.extend(_cue_violations(cue, index, rules))
    start_ms, end_ms = _timestamp_ms(entry["start"]), _timestamp_ms(entry["end"])
    if not cues:
        violations.append({"unit_id": entry.get("unit_id"), "language": "cue",
                           "actual": 0, "limit": 1, "reason": "no_candidate_cues"})
        return violations, False, False
    first, last = _timestamp_ms(cues[0]["start"]), _timestamp_ms(cues[-1]["end"])
    span_ok = first == start_ms and last == end_ms
    if first != start_ms or last != end_ms:
        violations.append({
            "unit_id": entry.get("unit_id"), "language": "timing",
            "actual": [first, last], "limit": [start_ms, end_ms],
            "reason": "unit_span_endpoints_changed",
        })
    contiguous = all(_timestamp_ms(a["end"]) == _timestamp_ms(b["start"])
                     for a, b in zip(cues, cues[1:]))
    inside = all(start_ms <= _timestamp_ms(cue["start"]) < _timestamp_ms(cue["end"]) <= end_ms
                 for cue in cues)
    if not contiguous or not inside:
        violations.append({
            "unit_id": entry.get("unit_id"), "language": "timing",
            "actual": "non_contiguous_or_outside_span", "limit": "contiguous_inside_span",
            "reason": "invalid_sub_cue_timing",
        })
        span_ok = False
    text_checks = _unit_text_invariants(entry, cues)
    if not all(item["non_whitespace_preserved"] and item["word_sequence_preserved"]
               for item in text_checks.values()):
        violations.append({
            "unit_id": entry.get("unit_id"), "language": "text",
            "actual": text_checks, "limit": "exact_non_whitespace_and_word_sequence",
            "reason": "text_or_word_sequence_changed",
        })
    return violations, span_ok, all(
        item["non_whitespace_preserved"] and item["word_sequence_preserved"]
        for item in text_checks.values())


def _failure_candidate(entry, en_parts, zh_parts, rules) -> list:
    """保留尽力构造的失败候选；绝不丢文本来让候选过门。"""
    count = max(1, len(en_parts), len(zh_parts))
    en_parts = list(en_parts) or [_normalize_text(entry.get("text_en"))]
    zh_parts = list(zh_parts) or [_normalize_text(entry.get("text_zh"))]
    while len(en_parts) < count:
        en_parts.append("")
    while len(zh_parts) < count:
        zh_parts.append("")
    weights = [max(1, len(_nonwhite(en_parts[i])) + len(_nonwhite(zh_parts[i])))
               for i in range(count)]
    start_ms, end_ms = _timestamp_ms(entry["start"]), _timestamp_ms(entry["end"])
    raw = [end_ms - start_ms if count == 1 else
           int(round((end_ms - start_ms) * weight / sum(weights))) for weight in weights]
    raw[-1] += end_ms - start_ms - sum(raw)
    bounds, cursor = [start_ms], start_ms
    for duration in raw:
        cursor += duration
        bounds.append(cursor)
    return [{
        "start": bounds[i] / 1000.0, "end": bounds[i + 1] / 1000.0,
        "unit_id": entry.get("unit_id"),
        "text_en": _wrap_lines(en_parts[i], rules["en_line_chars"], "en", rules["max_lines"]),
        "text_zh": _wrap_lines(zh_parts[i], rules["zh_line_chars"], "zh", rules["max_lines"]),
    } for i in range(count)]


def _frozen_unit_row(entry) -> dict:
    return {
        "unit_id": entry.get("unit_id"),
        "start": _timestamp_ms(entry["start"]) / 1000.0,
        "end": _timestamp_ms(entry["end"]) / 1000.0,
        "start_ms": _timestamp_ms(entry["start"]), "end_ms": _timestamp_ms(entry["end"]),
        "span_ms": _timestamp_ms(entry["end"]) - _timestamp_ms(entry["start"]),
        "text_en": str(entry.get("text_en") or ""),
        "text_zh": str(entry.get("text_zh") or ""),
    }


def _sentence_boundary(tokens, end, lang) -> bool:
    if end >= len(tokens):
        return True
    value = tokens[end - 1]["value"]
    if lang == "en":
        return value.lower() not in _EN_ABBREV and value[-1:] in "!?…."
    return value in _ZH_SENT_END


def _paired_partition(en, zh, n, rules) -> tuple:
    """英中联合 DP：同一刀对应同一相对语义位置，避免各自最优造成错句配对。"""
    en_tokens, zh_tokens = _text_tokens(en, "en"), _text_tokens(zh, "zh")
    if n < 1 or n > min(len(en_tokens), len(zh_tokens)):
        return None
    # 超长单元用联合 beam 控制状态数；仍共同选择英中切点，不退回各自最优。
    beam_search = len(en_tokens) * len(zh_tokens) > 20000 or n > 32
    beam_width = 128 if n <= 64 else 64

    def candidates(text, tokens, lang):
        limit = rules["en_line_chars" if lang == "en" else "zh_line_chars"]
        prefix = [0]
        for token in tokens:
            prefix.append(prefix[-1] + len(token["value"]))
        rows = [[] for _ in tokens]
        for start in range(len(tokens)):
            for end in range(start + 1, len(tokens) + 1):
                if prefix[end] - prefix[start] > limit * rules["max_lines"]:
                    break
                wrapped = _wrap_token_range(
                    text, tokens, start, end, limit, rules["max_lines"], lang)
                if wrapped:
                    rows[start].append((end, wrapped[0], wrapped[1],
                                        prefix[end] - prefix[start]))
        return rows, prefix

    en_rows, en_prefix = candidates(en, en_tokens, "en")
    zh_rows, zh_prefix = candidates(zh, zh_tokens, "zh")
    en_sentences, zh_sentences = [0], [0]
    for end in range(1, len(en_tokens) + 1):
        en_sentences.append(en_sentences[-1] + int(
            _sentence_boundary(en_tokens, end, "en")))
    for end in range(1, len(zh_tokens) + 1):
        zh_sentences.append(zh_sentences[-1] + int(
            _sentence_boundary(zh_tokens, end, "zh")))
    en_total, zh_total = en_prefix[-1], zh_prefix[-1]
    if not en_total or not zh_total:
        return None
    layers = [{(0, 0): 0.0}]
    backs = []
    for k in range(1, n + 1):
        current, back = {}, {}
        remaining_parts = n - k
        for (a, b), base in layers[-1].items():
            for en_end, en_text, en_wrap, en_len in en_rows[a]:
                if len(en_tokens) - en_end < remaining_parts:
                    continue
                if en_total - en_prefix[en_end] > (
                        rules["en_line_chars"] * rules["max_lines"] * remaining_parts):
                    continue
                for zh_end, zh_text, zh_wrap, zh_len in zh_rows[b]:
                    if len(zh_tokens) - zh_end < remaining_parts:
                        continue
                    if zh_total - zh_prefix[zh_end] > (
                            rules["zh_line_chars"] * rules["max_lines"] * remaining_parts):
                        continue
                    en_pos, zh_pos = en_prefix[en_end] / en_total, zh_prefix[zh_end] / zh_total
                    cost = base + 0.05 * (en_wrap + zh_wrap) + 30.0 * (en_pos - zh_pos) ** 2
                    if en_end < len(en_tokens):
                        cost += _break_penalty(en_tokens, en_end - 1, "en")
                    if zh_end < len(zh_tokens):
                        cost += _break_penalty(zh_tokens, zh_end - 1, "zh")
                    if _sentence_boundary(en_tokens, en_end, "en") != _sentence_boundary(
                            zh_tokens, zh_end, "zh"):
                        cost += 200.0
                    en_completed = en_sentences[en_end] - en_sentences[a]
                    zh_completed = zh_sentences[zh_end] - zh_sentences[b]
                    cost += 80.0 * abs(en_completed - zh_completed)
                    if k < n:
                        en_target, zh_target = en_total / n, zh_total / n
                        cost += 2.0 * ((en_len - en_target) / max(en_target, 1.0)) ** 2
                        cost += 2.0 * ((zh_len - zh_target) / max(zh_target, 1.0)) ** 2
                    key = (en_end, zh_end)
                    if cost < current.get(key, float("inf")):
                        current[key] = cost
                        back[key] = ((a, b), en_text, zh_text)
        if not current:
            return None
        if beam_search and len(current) > beam_width:
            keep = set(sorted(current, key=current.get)[:beam_width])
            current = {key: current[key] for key in keep}
            back = {key: back[key] for key in keep}
        layers.append(current)
        backs.append(back)
    key = (len(en_tokens), len(zh_tokens))
    if key not in layers[-1]:
        return None
    en_parts, zh_parts = [], []
    for k in range(n, 0, -1):
        previous, en_text, zh_text = backs[k - 1][key]
        en_parts.append(en_text)
        zh_parts.append(zh_text)
        key = previous
    en_parts.reverse()
    zh_parts.reverse()
    return en_parts, zh_parts, layers[-1][(len(en_tokens), len(zh_tokens))]


def _plan_unit_cues(entry, rules) -> list:
    """在冻结 unit span 内求共同可行条数，并做整数毫秒精确分配。"""
    en, zh = _normalize_text(entry.get("text_en")), _normalize_text(entry.get("text_zh"))
    blank_langs = [lang for lang, text in (("en", en), ("zh", zh))
                   if any(not line.strip() for line in text.split("\n"))]
    if blank_langs:
        candidate = _failure_candidate(entry, [en], [zh], rules)
        violations, _, _ = _validate_planned_unit(entry, candidate, rules)
        violations.insert(0, {
            "unit_id": entry.get("unit_id"), "language": ",".join(blank_langs),
            "actual": "blank_source_line", "limit": "no_blank_lines",
            "reason": "blank_line_not_folded_or_trimmed",
        })
        raise _SubtitleGateFailure(
            f"SUBTITLE_GATE_FAILED unit={entry.get('unit_id')} 原文含空行",
            violations=violations, rules=rules,
            frozen_units=[_frozen_unit_row(entry)], candidate_cues=candidate,
        )
    start_ms, end_ms = _timestamp_ms(entry["start"]), _timestamp_ms(entry["end"])
    span_ms = end_ms - start_ms
    min_ms = int(math.ceil(rules["min_duration_seconds"] * 1000))
    n_cap = span_ms // min_ms
    n_en = _min_feasible_parts(en, rules["en_line_chars"], rules["max_lines"], "en")
    n_zh = _min_feasible_parts(zh, rules["zh_line_chars"], rules["max_lines"], "zh")
    n_need = max(1, n_en, n_zh)
    selected = None
    if n_cap >= n_need and n_en and n_zh:
        paired = _paired_partition(en, zh, n_need, rules)
        if paired is not None:
            selected = (paired[2], n_need, paired[0], paired[1])
    if selected is None:
        target = max(1, min(n_need, n_cap))
        ep = (_partition_tokens(en, target, rules["en_line_chars"],
                                rules["max_lines"], "en") if n_cap else None)
        zp = (_partition_tokens(zh, target, rules["zh_line_chars"],
                                rules["max_lines"], "zh") if n_cap else None)
        en_parts = ep[0] if ep else [en]
        zh_parts = zp[0] if zp else [zh]
        candidate = _failure_candidate(entry, en_parts, zh_parts, rules)
        violations, _, _ = _validate_planned_unit(entry, candidate, rules)
        if n_cap < 1:
            violations.insert(0, {
                "unit_id": entry.get("unit_id"), "language": "timing",
                "actual": span_ms, "limit": min_ms, "reason": "unit_span_below_min_duration",
            })
        elif n_need > n_cap:
            violations.insert(0, {
                "unit_id": entry.get("unit_id"), "language": "cue",
                "actual": n_need, "limit": n_cap, "reason": "text_capacity_exceeds_time_capacity",
            })
        else:
            violations.insert(0, {
                "unit_id": entry.get("unit_id"), "language": "text",
                "actual": {"en_min_parts": n_en, "zh_min_parts": n_zh},
                "limit": "splittable_words_within_line_capacity",
                "reason": "no_feasible_paired_partition",
            })
        raise _SubtitleGateFailure(
            f"SUBTITLE_GATE_FAILED unit={entry.get('unit_id')} 无法在冻结 span 内满足硬门",
            violations=violations, rules=rules,
            frozen_units=[_frozen_unit_row(entry)], candidate_cues=candidate,
            invariants={"audio_unchanged": True, "map_unchanged": True,
                        "total_duration_unchanged": True},
        )
    _, n, en_parts, zh_parts = selected
    weights = [max(1, len(_nonwhite(pe)) + len(_nonwhite(pz)))
               for pe, pz in zip(en_parts, zh_parts)]
    durations, bounds = _allocate_cue_durations(start_ms, end_ms, weights, min_ms)
    cues = [{
        "start": bounds[i] / 1000.0, "end": bounds[i + 1] / 1000.0,
        "unit_id": entry.get("unit_id"), "text_en": en_parts[i], "text_zh": zh_parts[i],
    } for i in range(n)]
    violations, _, _ = _validate_planned_unit(entry, cues, rules)
    if violations:
        raise _SubtitleGateFailure(
            f"SUBTITLE_GATE_FAILED unit={entry.get('unit_id')} 候选未通过硬门",
            violations=violations, rules=rules,
            frozen_units=[_frozen_unit_row(entry)], candidate_cues=cues,
        )
    return cues


def split_cue_entry(entry, fps, rules=None) -> list:
    """显示层成对拆分；不可满足时抛 CompressError，不返回超限候选。"""
    return _plan_unit_cues(entry, validate_subtitle_gate_config(
        rules if rules is not None else SUBTITLE_GATE_DEFAULTS))


def finalize_subtitles(unit_rows, final_duration, fps, rules=None) -> tuple:
    """先冻结单元 span，再在 span 内执行 T-025 硬门；失败不返回超限字幕。"""
    rules = validate_subtitle_gate_config(
        rules if rules is not None else SUBTITLE_GATE_DEFAULTS)
    frame = 1.0 / fps
    final_duration = max(0.0, float(final_duration))
    rows = sorted(unit_rows, key=lambda r: (float(r["out_start"]), float(r["natural_start"])))
    entries, issues = [], []
    prev_end = 0.0
    for r in rows:
        start = min(max(0.0, float(r["out_start"])), final_duration)
        natural = float(r["natural_end"]) - float(r["natural_start"])
        end = min(start + natural, float(r["out_end"]), final_duration)
        if start < prev_end - EPS:
            # region 输出区间理论上连续；仅在上游舍入造成重叠时后移起点保持单调
            issues.append({
                "unit_id": r.get("unit_id"), "issue": "start_before_prev_end",
                "start": round(start, 6), "prev_end": round(prev_end, 6),
            })
            start = prev_end
        if end < start:
            end = start
        if end <= start + EPS:
            end = min(start + frame, final_duration)
            issues.append({
                "unit_id": r.get("unit_id"), "issue": "zero_length_extended",
                "start": round(start, 6), "end": round(end, 6),
            })
        entries.append({
            "start": round(start, 6),
            "end": round(end, 6),
            "unit_id": r.get("unit_id"),
            "text_zh": r["unit"].get("text_zh") or "",
            "text_en": r["unit"].get("text_en") or "",
        })
        prev_end = max(prev_end, end)

    for cur, nxt in zip(entries, entries[1:]):
        if cur["end"] > nxt["start"] + EPS:
            issues.append({
                "unit_id": cur.get("unit_id"), "issue": "end_after_next_start",
                "end": round(cur["end"], 6), "next_start": round(nxt["start"], 6),
            })
            cur["end"] = nxt["start"]
    if entries and entries[-1]["end"] > final_duration + EPS:
        issues.append({
            "unit_id": entries[-1].get("unit_id"), "issue": "end_after_final_duration",
            "end": round(entries[-1]["end"], 6),
            "final_duration": round(final_duration, 6),
        })
        entries[-1]["end"] = final_duration
    for e in entries:
        if e["end"] <= e["start"] + EPS:
            issues.append({
                "unit_id": e.get("unit_id"), "issue": "non_positive_duration",
                "start": e["start"], "end": e["end"],
            })
        if not e["text_en"]:
            issues.append({"unit_id": e.get("unit_id"), "issue": "missing_text_en"})
        if not e["text_zh"]:
            issues.append({"unit_id": e.get("unit_id"), "issue": "missing_text_zh"})

    frozen_units = [_frozen_unit_row(entry) for entry in entries]
    cues, groups, split_units = [], [], []
    try:
        for entry in entries:
            sub = _plan_unit_cues(entry, rules)
            groups.append(sub)
            if len(sub) > 1:
                split_units.append({
                    "unit_id": entry.get("unit_id"),
                    "start": _timestamp_ms(entry["start"]) / 1000.0,
                    "end": _timestamp_ms(entry["end"]) / 1000.0,
                    "sub_cues": len(sub),
                    "en_chars": len(_nonwhite(entry.get("text_en"))),
                    "zh_chars": len(_nonwhite(entry.get("text_zh"))),
                })
            cues.extend(sub)
    except _SubtitleGateFailure as exc:
        exc.frozen_units = frozen_units
        raise
    if not cues:
        raise _SubtitleGateFailure(
            "SUBTITLE_GATE_FAILED 没有可写入的字幕条目",
            violations=[{"language": "cue", "actual": 0, "limit": 1,
                         "reason": "no_candidate_cues"}],
            rules=rules, frozen_units=frozen_units,
        )

    violations, span_preserved, text_preserved = [], True, True
    cue_rows = []
    for entry, group in zip(entries, groups):
        unit_violations, unit_span_ok, unit_text_ok = _validate_planned_unit(entry, group, rules)
        violations.extend(unit_violations)
        span_preserved = span_preserved and unit_span_ok
        text_preserved = text_preserved and unit_text_ok
        for index, cue in enumerate(group):
            cue_rows.append(_cue_audit_row(cue, index))
    order_preserved = all(
        _timestamp_ms(a["end"]) <= _timestamp_ms(b["start"])
        for a, b in zip(cues, cues[1:]))
    if violations or not order_preserved:
        if not order_preserved:
            violations.append({"language": "timing", "actual": "overlap_or_reorder",
                               "limit": "ordered_non_overlapping_cues",
                               "reason": "invalid_cue_order"})
        raise _SubtitleGateFailure(
            "SUBTITLE_GATE_FAILED 最终候选未通过完整硬门校验",
            violations=violations, rules=rules, frozen_units=frozen_units,
            candidate_cues=cues,
        )

    monotonic = order_preserved and all(
        _timestamp_ms(cue["start"]) < _timestamp_ms(cue["end"]) for cue in cues)
    hard_gate = {
        "status": "passed",
        "counting": {
            "unit": "unicode_code_points", "method": "python_len",
            "spaces_punctuation_digits_counted": True, "newline_not_counted": True,
            "combining_characters_counted_separately": True,
            "newline_normalization": "CRLF/CR -> LF",
            "duration": "integer_milliseconds",
        },
        "rules": dict(rules), "violations": [], "over_limit_cues": [],
        "paired": True, "order_preserved": bool(order_preserved),
        "text_preserved": bool(text_preserved),
        "unit_spans_preserved": bool(span_preserved),
        "audio_unchanged": True, "map_unchanged": True,
        "total_duration_unchanged": True,
        "cue_count": len(cues), "cues": cue_rows,
    }
    audit = {
        "count": len(cues),
        "unit_count": len(entries),
        "sub_cues_added": len(cues) - len(entries),
        "split_units": split_units,
        "unit_spans_preserved": bool(span_preserved),
        "monotonic": bool(monotonic),
        "last_end": _timestamp_ms(cues[-1]["end"]) / 1000.0,
        "final_duration": round(final_duration, 6),
        "last_end_within_final": _timestamp_ms(cues[-1]["end"]) <= _timestamp_ms(final_duration),
        "all_ends_le_next_start": bool(order_preserved),
        "frame_seconds": round(1.0 / fps, 6),
        "readability": _readability_stats(cues, rules),
        "issues": issues,
        "hard_gate": hard_gate,
    }
    return cues, audit


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def _write_json(path, payload) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _sha256_file(path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _subtitle_gate_inputs(video, manifest, vad_intervals, audio) -> dict:
    paths = {"video": video, "manifest": manifest,
             "vad_intervals": vad_intervals, "audio": audio}
    return {key: {"path": os.path.abspath(path), "sha256": _sha256_file(path)}
            for key, path in paths.items()}


def _raise_subtitle_gate_failure(exc, out_dir, video, manifest, vad_intervals, audio,
                                 *, rules=None, frozen_units=None, candidate_cues=None,
                                 invariants=None) -> None:
    """抛错前原子落完整失败审计；该文件不进入 outputs/可下载清单。"""
    audit_path = os.path.abspath(os.path.join(out_dir, "subtitle_gate_failure.json"))
    received_rules = exc.rules if rules is None else rules
    if not isinstance(received_rules, dict):
        received_rules = {"received": repr(received_rules),
                          "required": dict(SUBTITLE_GATE_DEFAULTS)}
    failure_reasons = {item.get("reason") for item in exc.violations}
    failure_langs = {item.get("language") for item in exc.violations}
    payload = {
        "schema_version": 1, "status": "failed", "stage": "compress",
        "error": {"code": "subtitle_gate_failed", "message": str(exc)},
        "inputs": _subtitle_gate_inputs(video, manifest, vad_intervals, audio),
        "rules": copy.deepcopy(received_rules),
        "frozen_units": frozen_units if frozen_units is not None else exc.frozen_units,
        "candidate_cues": candidate_cues if candidate_cues is not None else exc.candidate_cues,
        "violations": exc.violations,
        "invariants": {
            "paired": True,
            "order_preserved": not bool(failure_reasons & {
                "invalid_cue_order", "invalid_sub_cue_timing"}),
            "text_preserved": "text" not in failure_langs and not bool(failure_reasons & {
                "text_or_word_sequence_changed", "blank_line_not_folded_or_trimmed"}),
            "unit_spans_preserved": "unit_span_endpoints_changed" not in failure_reasons,
            "audio_unchanged": True, "map_unchanged": True,
            "total_duration_unchanged": True,
            **(invariants if invariants is not None else exc.invariants),
        },
    }
    _write_json(audit_path, payload)
    violations_json = json.dumps(exc.violations, ensure_ascii=False, separators=(",", ":"))
    raise CompressError(
        f"SUBTITLE_GATE_FAILED violations={violations_json} audit={audit_path}",
        code="subtitle_gate_failed", audit_path=audit_path, violations=exc.violations,
    )


def _frame_tolerance(fps) -> float:
    return 1.0 / fps


def compress(video, manifest, vad_intervals, audio, out_dir, config=None,
             out_video=None, out_audio=None, out_zh_srt=None, out_bilingual_srt=None,
             out_map=None) -> dict:
    """源视频 + T-008 产物 -> 压缩图 + 无声压缩片 + 最终 WAV + 中/双语 SRT。"""
    for label, path in (("video", video), ("manifest", manifest),
                        ("vad-intervals", vad_intervals), ("audio", audio)):
        if not path or not os.path.exists(path):
            raise CompressError(f"--{label} 不存在：{path}")

    out_dir = os.path.abspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    try:
        cfg = validate_compress_config(config) if isinstance(config, dict) \
            else load_compress_config(config)
    except _SubtitleGateFailure as exc:
        _raise_subtitle_gate_failure(
            exc, out_dir, video, manifest, vad_intervals, audio,
            rules=config.get("subtitle_gate") if isinstance(config, dict)
            else getattr(exc, "rules", None),
        )

    work_dir = os.path.join(out_dir, "compress_work")
    os.makedirs(work_dir, exist_ok=True)

    probe = probe_media(video)
    if not probe.get("video"):
        raise CompressError(f"源视频没有视频流：{video}")
    source_duration = probe["video"]["duration"] or probe["format_duration"]
    fps = probe["video"]["fps"] or 25.0
    if not source_duration:
        raise CompressError(f"源视频时长不可用：{video}")

    natural, sample_rate = read_wav(audio)
    natural_duration = natural.shape[0] / float(sample_rate)

    man = load_manifest(manifest, source_duration)
    units = man["units"]
    vad = load_vad(vad_intervals)

    warnings = list(vad["warnings"])
    if abs(units[0]["natural_start"]) > 0.05:
        warnings.append(
            f"首个单元自然起点 {units[0]['natural_start']:.3f}s 非 0，视频片头按 0 对齐")
    audio_tail = natural_duration - units[-1]["natural_end"]
    if audio_tail > _frame_tolerance(fps) + 0.05:
        raise CompressError(
            f"主音频在末单元后仍有 {audio_tail:.3f}s（超过 1 输出帧），"
            "无法在不拉伸音频的前提下保持压缩图终点一致；请检查 T-008 产物")
    if man["natural_duration"] and abs(man["natural_duration"] - natural_duration) > 0.05:
        warnings.append(
            f"manifest.natural_duration={man['natural_duration']:.3f}s 与 WAV "
            f"{natural_duration:.3f}s 不一致，以 WAV 为准")

    motion = analyze_motion(video, cfg, fps=fps)
    if not vad["speech"]:
        warnings.append("源侧 VAD 无语音区间，全部按语音处理（不做空白加速）")

    speech_intervals = vad["speech"] or [{"start": 0.0, "end": source_duration}]
    comp_map = build_compression_map(
        units, source_duration, fps, speech_intervals, motion["motion_intervals"], cfg)

    # 余量停顿量化到采样点：只补限速余量（T-008 已含 0.3s 单元基线，不叠加）
    pause_by_key = {}
    for p in comp_map["pauses"]:
        key = (p["after"], round(p["natural_position"], 6))
        pause_by_key[key] = pause_by_key.get(key, 0.0) + float(p["seconds"])
    seq = []
    pauses_out = []
    for region in sorted(comp_map["regions"], key=lambda r: r["natural_start"]):
        key = (region["unit_id"], round(region["natural_end"], 6))
        pause_seconds = pause_by_key.get(key, 0.0)
        pause_samples = int(round(pause_seconds * sample_rate))
        seq.append({
            "natural_start": region["natural_start"],
            "natural_end": region["natural_end"],
            "pause_samples": pause_samples,
        })
        if pause_samples > 0:
            pauses_out.append({
                "after": region["unit_id"],
                "natural_position": round(region["natural_end"], 6),
                "output_position": round(region["out_end"], 6),
                "seconds": round(pause_samples / float(sample_rate), 6),
                "reason": next((p["reason"] for p in comp_map["pauses"]
                                if (p["after"], round(p["natural_position"], 6)) == key),
                               "speed_limit"),
            })
    final_audio, pause_seconds_list, tail_samples = assemble_final_audio(
        natural, sample_rate, seq)
    final_duration = final_audio.shape[0] / float(sample_rate)

    map_path = os.path.abspath(out_map or os.path.join(out_dir, "compress_map.json"))
    audio_path = os.path.abspath(out_audio or os.path.join(out_dir, "final.wav"))
    video_path = os.path.abspath(out_video or os.path.join(out_dir, "compressed_silent.mp4"))
    zh_path = os.path.abspath(out_zh_srt or os.path.join(out_dir, "zh.srt"))
    bi_path = os.path.abspath(
        out_bilingual_srt or os.path.join(out_dir, "bilingual.srt"))

    old_end = comp_map["segments"][-1]["out_end"] if comp_map["segments"] else 0.0
    delta_end = final_duration - old_end
    if abs(delta_end) > 0.05:
        raise CompressError(
            f"最终 WAV 与压缩图终点差 {delta_end:.3f}s，超过可接受范围")
    # 终点对齐：音频是主轴，但绝不为对齐而放宽运动限速。
    #   delta > 0（音频更长）：末段延长（只会更慢）——任何时候都不越速。
    #   delta < 0（音频更短）：只从仍有速度余量的段回收时长；全部段都卡在
    #   限速上限（全运动输入）时保留 μs 级终点差（远小于 1 输出帧容差），
    #   而不是把运动段压过 1.2x。
    end_residual = 0.0
    if comp_map["segments"] and abs(delta_end) > EPS:
        if delta_end > 0:
            _extend_last_segment(comp_map["segments"], delta_end, cfg)
        else:
            end_residual = absorb_end_delta(comp_map["segments"], -delta_end, cfg)
            if end_residual > EPS:
                warnings.append(
                    f"压缩图终点比最终 WAV 长 {end_residual * 1e6:.1f}μs：各段均已"
                    "贴近限速上限，按要求保留在 1 输出帧终点容差内，不放宽 1.2x")
    comp_map["total_output_duration"] = round(
        comp_map["segments"][-1]["out_end"] if comp_map["segments"] else final_duration, 6)
    # 以最终音频/压缩图终点重排输出帧（累计取整），并做压缩图连续性校验
    rows = assign_output_frames(comp_map, cfg)
    expected_frames = int(round(comp_map["total_output_duration"] * fps))

    total_frames = sum(r["output_frames"] for r in rows)
    if total_frames > expected_frames and comp_map["segments"]:
        # 帧量化余量（全运动输入去掉了取整差）：运动段必须占满 ceil(n_in/1.2)
        # 帧，多出的输出帧由单元末尾的限速余量停顿承载——只补静音，不拉伸
        # 音频、不放宽 1.2x，终点（WAV/压缩图/无声压缩片）仍保持一致。
        extra_frames = total_frames - expected_frames
        extra = extra_frames / float(fps)
        extra_pad = int(round(extra * sample_rate))
        if extra_pad > 0:
            last_seg = _extend_last_segment(comp_map["segments"], extra, cfg)
            comp_map["total_output_duration"] = round(last_seg["out_end"], 6)
            final_audio = np.concatenate(
                [final_audio,
                 np.zeros((extra_pad, final_audio.shape[1]), dtype=np.float32)], axis=0)
            final_duration = final_audio.shape[0] / float(sample_rate)
            pause_seconds_list.append(extra_pad / float(sample_rate))
            last_unit = comp_map["unit_rows"][-1] if comp_map["unit_rows"] else None
            pauses_out.append({
                "after": last_unit["unit_id"] if last_unit else None,
                "natural_position": (round(float(last_unit["natural_end"]), 6)
                                     if last_unit else None),
                "output_position": round(float(last_seg["out_end"]), 6),
                "seconds": round(extra_pad / float(sample_rate), 6),
                "reason": "speed_limit_frame_quantization",
            })
            expected_frames = int(round(comp_map["total_output_duration"] * fps))
            rows = assign_output_frames(comp_map, cfg)
            total_frames = sum(r["output_frames"] for r in rows)
    if total_frames != expected_frames:
        # 仅允许 1 帧以内的末端微调（只调仍有速度余量的段）
        delta = expected_frames - total_frames
        row = _frame_adjust_row(rows, delta, cfg) if abs(delta) <= 1 else None
        if row is None:
            raise CompressError(
                f"输出帧累计误差过大：{total_frames} vs {expected_frames}")
        row["output_frames"] += delta
        row["effective_speed"] = round(
            row["input_frames"] / float(row["output_frames"]), 6)
    comp_map["frame_allocation"] = [
        {"src_start": r["src_start"], "src_end": r["src_end"],
         "output_frames": r["output_frames"],
         "effective_speed": r["effective_speed"],
         "kind": r["kind"], "motion": r["motion"]}
        for r in rows
    ]
    comp_map["total_frames"] = sum(r["output_frames"] for r in rows)

    # 字幕落在最终压缩时间轴：先冻结 unit span，再在写任何 SRT/WAV/视频前过硬门。
    map_before_gate = copy.deepcopy({
        "segments": comp_map["segments"],
        "units": [{key: row[key] for key in (
            "unit_id", "src_start", "src_end", "natural_start", "natural_end",
            "out_start", "out_end")} for row in comp_map["unit_rows"]],
        "total_output_duration": comp_map["total_output_duration"],
    })
    audio_hash_before_gate = hashlib.sha256(final_audio.tobytes()).hexdigest()
    final_duration_before_gate = final_duration
    try:
        srt_entries, srt_audit = finalize_subtitles(
            comp_map["unit_rows"], final_duration, fps, cfg["subtitle_gate"])
    except _SubtitleGateFailure as exc:
        _raise_subtitle_gate_failure(
            exc, out_dir, video, manifest, vad_intervals, audio,
            rules=cfg["subtitle_gate"],
        )
    if not srt_entries:
        raise CompressError("没有可写入的字幕条目")
    map_after_gate = {
        "segments": comp_map["segments"],
        "units": [{key: row[key] for key in (
            "unit_id", "src_start", "src_end", "natural_start", "natural_end",
            "out_start", "out_end")} for row in comp_map["unit_rows"]],
        "total_output_duration": comp_map["total_output_duration"],
    }
    hard_gate = srt_audit["hard_gate"]
    hard_gate["audio_unchanged"] = (
        hashlib.sha256(final_audio.tobytes()).hexdigest() == audio_hash_before_gate)
    hard_gate["map_unchanged"] = map_after_gate == map_before_gate
    hard_gate["total_duration_unchanged"] = final_duration == final_duration_before_gate
    if not all(hard_gate[key] for key in (
            "paired", "order_preserved", "text_preserved", "unit_spans_preserved",
            "audio_unchanged", "map_unchanged", "total_duration_unchanged")):
        failed = [key for key in (
            "paired", "order_preserved", "text_preserved", "unit_spans_preserved",
            "audio_unchanged", "map_unchanged", "total_duration_unchanged")
            if not hard_gate[key]]
        _raise_subtitle_gate_failure(
            _SubtitleGateFailure(
                "SUBTITLE_GATE_FAILED 显示层硬门不变量发生变化",
                violations=[{"language": "invariant", "actual": failed,
                             "limit": "all_true", "reason": "invariant_changed"}],
                rules=cfg["subtitle_gate"],
                frozen_units=[_frozen_unit_row({
                    "unit_id": row["unit_id"], "start": row["output_start"],
                    "end": row["output_end"],
                    "text_en": row["unit"].get("text_en"),
                    "text_zh": row["unit"].get("text_zh"),
                }) for row in comp_map["unit_rows"]],
                candidate_cues=srt_entries,
                invariants={key: hard_gate[key] for key in failed},
            ),
            out_dir, video, manifest, vad_intervals, audio,
            rules=cfg["subtitle_gate"],
        )
    write_srt(zh_path, srt_entries, bilingual=False)
    write_srt(bi_path, srt_entries, bilingual=True)
    write_wav_pcm16(audio_path, final_audio, sample_rate)

    video_info = render_silent_video(video, rows, fps, video_path, cfg, work_dir)

    video_dur = (video_info["probe"].get("video") or {}).get("duration")
    audio_dur = probe_media(audio_path)["format_duration"]
    frame_tol = _frame_tolerance(fps) + 1e-6
    durations = {
        "final_wav": round(audio_dur or 0.0, 6),
        "silent_video": round(video_dur or 0.0, 6),
        "map_end": round(float(comp_map["total_output_duration"]), 6),
        "source": round(float(source_duration), 6),
        "output_frame_seconds": round(1.0 / fps, 6),
        "tolerance_seconds": round(frame_tol, 6),
    }
    checks = []
    for a, b in (("final_wav", "silent_video"), ("final_wav", "map_end"),
                 ("silent_video", "map_end")):
        delta = abs(durations[a] - durations[b])
        checks.append({
            "check": f"{a}_vs_{b}",
            "a": durations[a],
            "b": durations[b],
            "delta": round(delta, 6),
            "limit": round(frame_tol, 6),
            "ok": delta <= frame_tol,
        })
    continuity = []
    prev_end = 0.0
    for seg in comp_map["segments"]:
        continuity.append(abs(seg["out_start"] - prev_end) <= 1e-4)
        prev_end = seg["out_end"]
    speed_checks = []
    for seg in comp_map["segments"]:
        if seg["motion"]:
            limit, ok = cfg["motion_max_speed"], seg["speed"] <= cfg["motion_max_speed"] + 1e-6
        elif seg["kind"] == BLANK:
            limit, ok = cfg["blank_speed"], seg["speed"] <= cfg["blank_speed"] + 1e-6
        else:
            limit, ok = cfg["static_max_speed"], seg["speed"] <= cfg["static_max_speed"] + 1e-6
        if not ok:
            speed_checks.append({"kind": seg["kind"], "speed": seg["speed"],
                                 "limit": limit, "src": [seg["src_start"], seg["src_end"]]})
    for row in rows:
        if row["motion"] and row["effective_speed"] > cfg["motion_max_speed"] + 1e-6:
            speed_checks.append({
                "kind": row["kind"], "speed": row["effective_speed"],
                "limit": cfg["motion_max_speed"],
                "src": [row["src_start"], row["src_end"]], "source": "frames"})

    payload = {
        "schema_version": 1,
        "status": "ok",
        "stage": "compress",
        "inputs": {
            "video": os.path.abspath(video),
            "manifest": os.path.abspath(manifest),
            "vad_intervals": os.path.abspath(vad_intervals),
            "audio": os.path.abspath(audio),
        },
        "outputs": {
            "map": map_path,
            "silent_video": video_path,
            "final_wav": audio_path,
            "zh_srt": zh_path,
            "bilingual_srt": bi_path,
        },
        "config": {
            k: cfg[k] for k in COMPRESS_KEYS
        },
        "subtitle_gate": dict(cfg["subtitle_gate"]),
        "approved_defaults": dict(APPROVED_DEFAULTS),
        "source": {
            "duration": round(float(source_duration), 6),
            "fps": fps,
            "width": probe["video"]["width"],
            "height": probe["video"]["height"],
            "nb_frames": probe["video"].get("nb_frames"),
        },
        "audio": {
            "sample_rate": sample_rate,
            "channels": int(natural.shape[1]),
            "natural_duration": round(natural_duration, 6),
            "natural_samples": int(natural.shape[0]),
            "final_samples": int(final_audio.shape[0]),
            "tail_samples": int(tail_samples),
            "inserted_pause_seconds": round(sum(pause_seconds_list), 6),
            "resampled": False,
        },
        "motion_analysis": motion,
        "vad": {"path": vad["path"], "method": vad["method"],
                "speech_intervals": vad["speech"]},
        "map": {
            "total_source_duration": round(float(source_duration), 6),
            "total_output_duration": round(float(comp_map["total_output_duration"]), 6),
            "expected_output_frames": expected_frames,
            "total_output_frames": comp_map.get("total_frames"),
            "segments": comp_map["segments"],
            "frame_allocation": comp_map.get("frame_allocation", []),
            "cuts": comp_map["cuts"],
            "pauses": pauses_out,
            "units": [
                {
                    "unit_id": u["unit_id"],
                    "source_start": u["src_start"],
                    "source_end": u["src_end"],
                    "natural_start": u["natural_start"],
                    "natural_end": u["natural_end"],
                    "output_start": round(u["out_start"], 6),
                    "output_end": round(u["out_end"], 6),
                    "pause_seconds": round(u["allocation"]["pause"], 6),
                    "allocation": u["allocation"],
                } for u in comp_map["unit_rows"]
            ],
        },
        "durations": durations,
        "checks": {
            "durations": checks,
            "durations_ok": all(c["ok"] for c in checks),
            "map_continuous": all(continuity),
            "speed_violations": speed_checks,
            "speed_ok": not speed_checks,
            "audio_stretched": False,
            # 停顿只有“限速余量”（audio.inserted_pause_seconds），绝不调用 apad/-shortest
            "silence_padding_used": False,
            "apad_used": False,
            "gpu_models_loaded": False,
            "cpu_only": True,
            "subtitles": srt_audit,
            "warnings": warnings,
        },
        "video": {
            "output": video_info["output"],
            "expected_frames": video_info["expected_frames"],
            "actual_frames": video_info["actual_frames"],
            "chunks": video_info["chunks"],
        },
    }
    _write_json(map_path, payload)

    if not payload["checks"]["durations_ok"]:
        raise CompressError(
            "最终时长不变量未通过（≤1 输出帧）："
            + json.dumps(checks, ensure_ascii=False))
    if not payload["checks"]["speed_ok"]:
        raise CompressError(
            "变速因子越界（运动 >1.2x 或空白 >8x）："
            + json.dumps(speed_checks, ensure_ascii=False))
    if not payload["checks"]["map_continuous"]:
        raise CompressError("压缩图输出时间轴不连续")
    if not payload["checks"]["subtitles"]["monotonic"]:
        raise CompressError(
            "字幕时间轴不可单调收敛到最终时间轴："
            + json.dumps(srt_audit, ensure_ascii=False))
    return payload


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Stage3 Compress：CPU 运动分析 + 连续压缩图 + 无声压缩片 + "
                    "最终 WAV + 最终时间轴中/双语 SRT")
    ap.add_argument("--video", required=True, help="源视频")
    ap.add_argument("--manifest", required=True, help="T-008 unit_manifest.json")
    ap.add_argument("--vad-intervals", required=True, help="T-008 vad_intervals.json")
    ap.add_argument("--audio", required=True, help="T-008 natural.wav（主音频）")
    ap.add_argument("--out-dir", required=True, help="产物目录")
    ap.add_argument("--out-video", default=None, help="无声压缩片路径")
    ap.add_argument("--out-audio", default=None, help="最终 WAV 路径")
    ap.add_argument("--out-zh-srt", default=None, help="最终时间轴中文 SRT")
    ap.add_argument("--out-bilingual-srt", default=None, help="最终时间轴双语 SRT")
    ap.add_argument("--out-map", default=None, help="连续压缩图 JSON")
    ap.add_argument("--config", default=DEFAULT_CONFIG, help="pipeline/config.yaml")
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        payload = compress(
            args.video, args.manifest, args.vad_intervals, args.audio, args.out_dir,
            config=args.config, out_video=args.out_video, out_audio=args.out_audio,
            out_zh_srt=args.out_zh_srt, out_bilingual_srt=args.out_bilingual_srt,
            out_map=args.out_map,
        )
    except CompressError as exc:
        if exc.code == "subtitle_gate_failed":
            print("SUBTITLE_GATE_FAILED", file=sys.stderr, flush=True)
            print(json.dumps(exc.violations, ensure_ascii=False, separators=(",", ":")),
                  file=sys.stderr, flush=True)
            print(f"SUBTITLE_GATE_FAILED audit={exc.audit_path}",
                  file=sys.stderr, flush=True)
        else:
            print(f"ERROR: {exc}", file=sys.stderr, flush=True)
        return 1

    speeds = [s["speed"] for s in payload["map"]["segments"]]
    print(json.dumps({
        "status": payload["status"],
        "outputs": payload["outputs"],
        "source_duration": payload["source"]["duration"],
        "final_duration": payload["durations"]["final_wav"],
        "silent_video_duration": payload["durations"]["silent_video"],
        "map_end": payload["durations"]["map_end"],
        "segments": len(payload["map"]["segments"]),
        "speed_range": [min(speeds), max(speeds)] if speeds else None,
        "pauses": len(payload["map"]["pauses"]),
        "cuts": len(payload["map"]["cuts"]),
        "durations_ok": payload["checks"]["durations_ok"],
        "warnings": payload["checks"]["warnings"],
    }, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())