"""完整语义单元自然中文 TTS（唯一生产入口）。

SPEC §6 / DESIGN §5（2026-11-28 修订冻结：音频为主 / 视频压缩）：
  1. 自然合成：按 Stage1 完整语义单元逐单元一次性自然合成，不塞槽、不做时间
     拉伸/压缩、不截断语音。自然时间轴就是最终主音频时间轴；把视频压到配音上
     由 T-012 `pipeline/stage3_compress.py` 负责。C/A/B 塞槽、超槽回退、
     `retimed-to-源槽` 全部废弃。单元间停顿按源间隙等比保留：
     `clamp(下一单元 start − 当前单元 end) × unit_pause_ratio`，夹在
     `unit_pause_min_seconds`~`unit_pause_max_seconds` 之间（逐边界，非全局）。
     单元内停顿（Lead 2026-11-28 方案 a）：在单元内部源 cue 边界处
     `clamp(源 cue 间隙 × intra_pause_ratio, intra_pause_min_seconds,
     intra_pause_max_seconds)`，作为下限落到最近的天然静音（不缩短自然停顿），
     内部静音以 `intra_pause_max_seconds` 为上限（取代旧 “>400ms 压到 150ms”）。
  2. 单元 manifest：`unit_id`（按单元顺序稳定分配）、源起止、自然起止、
     `natural_duration`、中文 text、英文 text（按单元源区间从源双语 SRT 汇集）。
     T-010 不承担 unit_id / 英文汇集。
  3. `vad_intervals.json`：源侧 Silero VAD 语音/非语音区间（`--vad-intervals`，
     由 `pipeline/asr/inference.py` VAD 段落盘）+ 自然音频侧的语音/非语音区间
     （由单元实际放置跨度导出），供 T-012 判定纯空白/语音段。
  4. 峰值：逐单元异常峰值重合成（I-03），最终全片峰值归一 0.7。
  5. 生命周期：TTS 模型在正常/异常路径均释放并清适用缓存（DESIGN §4 / I-08）。
  6. 空输入（空 SRT/空 units）给出受控结果，不泄漏裸 max() 异常（I-12）。

Usage:
  # 生产主路径：Stage1 完整语义单元 + 源双语 SRT（英文汇集）
  python pipeline/subtitle_to_audio.py \
      --units workspace/smoke30/stage1_check/units.json \
      --source-srt resource/subtitle/smoke30.srt \
      --vad-intervals workspace/smoke30/asr_work/smoke30/vad_intervals.json \
      --output workspace/smoke30/tts_work/natural.wav \
      --natural-srt workspace/smoke30/tts_work/natural.srt \
      --manifest workspace/smoke30/tts_work/unit_manifest.json \
      --vad-intervals-json workspace/smoke30/tts_work/vad_intervals.json

  # 只有单元级中文字幕时（每个 cue 视为一个完整单元）
  python pipeline/subtitle_to_audio.py --srt units.srt --output natural.wav

Products (默认与 --output 同目录):
  *.wav                    自然中文主音频（峰值归一 0.7）
  *.natural.srt            自然中文 SRT（与主音频同一份放置跨度）
  *.unit_manifest.json     单元 manifest（T-012 compress 输入）
  vad_intervals.json       VAD 语音/非语音区间（T-012 compress 输入）
  *.tts_decisions.json     峰值/自然时长决策记录（审计）
"""

import argparse
import gc
import hashlib
import json
import logging
import math
import os
import re
import sys

logging.getLogger("numba").setLevel(logging.WARNING)
logging.getLogger("librosa").setLevel(logging.WARNING)
logging.getLogger("modelscope").setLevel(logging.WARNING)
logging.getLogger("urllib3").setLevel(logging.WARNING)
logging.getLogger("requests").setLevel(logging.WARNING)
logging.getLogger("httpx").setLevel(logging.WARNING)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COSYVOICE_DIR = os.path.join(ROOT, "server", "tts", "CosyVoice")
ODETTE_VOICE_DIR = os.path.join(ROOT, "server", "tts", "voice_odette")
STAGE_CONFIG_PATH = os.path.join(ROOT, "pipeline", "config.yaml")

# T-036 冻结契约 2：STUDYHACK_MODELS_DIR 非空即唯一权威；为空才回退 <repo>/models。
MODELS_DIR_ENV = "STUDYHACK_MODELS_DIR"
_repo_models = os.path.join(ROOT, "models")
MODELS_DIR = os.path.expanduser(
    (os.environ.get(MODELS_DIR_ENV) or "").strip() or _repo_models
)
sys.path.insert(0, COSYVOICE_DIR)
sys.path.insert(0, os.path.join(COSYVOICE_DIR, "third_party", "Matcha-TTS"))

import numpy as np
import torch
import torchaudio

from cosyvoice.cli.cosyvoice import AutoModel

TIME_RE = re.compile(
    r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})"
)

# 自然合成只用峰值参数（stage2_dub 段，F-05/I-10）。C/A/B 的拉伸/重定时参数已废弃。
_DUB_KEYS = (
    "peak_fix_threshold",
    "peak_target",
    "peak_fix_retries",
)

# 单元间停顿策略（Lead 批准 B 方案）：停顿 = clamp(源间隙 × ratio, min, max)，
# 源间隙逐边界取 `下一单元 source_start − 当前单元 source_end`。原固定 0.3s 基线
# 降级为下限，不再是全局常量。
_PAUSE_KEYS = (
    "unit_pause_ratio",
    "unit_pause_min_seconds",
    "unit_pause_max_seconds",
)

# 单元内停顿策略（Lead 批准方案 a，2026-11-28）：单元内部源 cue 边界处的停顿
# 目标 = clamp(源 cue 间隙 × ratio, min, max)。源 cue 间隙 = 落在该单元源区间内的
# 相邻 --source-srt cue 的时间轴间隙。目标值作为“停顿下限”落到合成音频内最近的
# 自然静音上（自然度优先：不缩短、不重排语音，只控制停顿时长），同时以 max 值
# 替代旧 `collapse_long_silences` 的“>400ms 一刀压到 150ms”。
_INTRA_PAUSE_KEYS = (
    "intra_pause_ratio",
    "intra_pause_min_seconds",
    "intra_pause_max_seconds",
)

# 实现参数（非契约阈值，同 stage3 的 silent_* 先例）：静音检测与落点搜索。
_INTRA_IMPL_KEYS = (
    "intra_pause_detect_min_ms",
    "intra_pause_silence_threshold",
    "intra_pause_insert_search_seconds",
    "intra_pause_match_tolerance_seconds",
    "intra_pause_side_window_ms",
    "intra_pause_fade_ms",
    "intra_pause_noise_floor",
)

VAD_INTERVALS_FILENAME = "vad_intervals.json"


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------


def load_dub_config(path=None) -> dict:
    """读取 stage2_dub 段的峰值参数（F-05/I-10：config 是数值唯一来源）。

    缺文件 / 缺段 / 缺键一律抛 ValueError，不回落代码内硬编码默认值。
    T-026：三个 peak 键必须在模型加载前完成类型、有限值及范围校验，不强转非法值。
    """
    import yaml

    config_path = path or STAGE_CONFIG_PATH
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except FileNotFoundError as exc:
        raise ValueError(f"缺少阶段配置 {config_path}（F-05）") from exc
    if not isinstance(data, dict):
        raise ValueError(f"阶段配置顶层必须是映射: {config_path}")
    section = data.get("stage2_dub")
    if not isinstance(section, dict):
        raise ValueError("pipeline/config.yaml 缺少 stage2_dub 段（F-05：参数必须来自 config）")
    missing = [key for key in _DUB_KEYS + _PAUSE_KEYS + _INTRA_PAUSE_KEYS
               + _INTRA_IMPL_KEYS if key not in section]
    if missing:
        raise ValueError(f"config stage2_dub 缺键: {missing}（F-05）")
    for key in ("peak_fix_threshold", "peak_target"):
        value = section[key]
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not 0.0 < value <= 1.0 or not math.isfinite(value)):
            raise ValueError(
                f"stage2_dub.{key} 必须是 (0,1] 范围内的有限数值，实际为 {value!r}")
    peak_target = section["peak_target"]
    if peak_target > section["peak_fix_threshold"]:
        raise ValueError("stage2_dub.peak_target 不得大于 peak_fix_threshold")
    peak_retries = section["peak_fix_retries"]
    if isinstance(peak_retries, bool) or not isinstance(peak_retries, int) or peak_retries < 0:
        raise ValueError(
            "stage2_dub.peak_fix_retries 必须是非负整数，"
            f"实际为 {peak_retries!r}")
    ratio = float(section["unit_pause_ratio"])
    min_pause = float(section["unit_pause_min_seconds"])
    max_pause = float(section["unit_pause_max_seconds"])
    if ratio < 0:
        raise ValueError("stage2_dub.unit_pause_ratio 不得为负")
    if min_pause < 0:
        raise ValueError("stage2_dub.unit_pause_min_seconds 不得为负")
    if max_pause < min_pause:
        raise ValueError(
            "stage2_dub.unit_pause_max_seconds 不得小于 unit_pause_min_seconds")
    intra_ratio = float(section["intra_pause_ratio"])
    intra_min = float(section["intra_pause_min_seconds"])
    intra_max = float(section["intra_pause_max_seconds"])
    if intra_ratio < 0:
        raise ValueError("stage2_dub.intra_pause_ratio 不得为负")
    if intra_min < 0:
        raise ValueError("stage2_dub.intra_pause_min_seconds 不得为负")
    if intra_max < intra_min:
        raise ValueError(
            "stage2_dub.intra_pause_max_seconds 不得小于 intra_pause_min_seconds")
    if float(section["intra_pause_silence_threshold"]) <= 0:
        raise ValueError("stage2_dub.intra_pause_silence_threshold 必须为正")
    if int(section["intra_pause_detect_min_ms"]) < 0:
        raise ValueError("stage2_dub.intra_pause_detect_min_ms 不得为负")
    side_window_ms = int(section["intra_pause_side_window_ms"])
    fade_ms = int(section["intra_pause_fade_ms"])
    if side_window_ms <= 0:
        raise ValueError("stage2_dub.intra_pause_side_window_ms 必须为正")
    if not 5 <= fade_ms <= 10:
        raise ValueError("stage2_dub.intra_pause_fade_ms 必须在 5–10ms 之间")
    if float(section["intra_pause_noise_floor"]) <= 0:
        raise ValueError("stage2_dub.intra_pause_noise_floor 必须为正")
    return section


def load_unit_min_duration(path=None) -> float:
    """读取单元自然时长下限（T-031）：复用字幕门 `min_duration_seconds`。

    唯一来源是 `stage3_compress.subtitle_gate.min_duration_seconds`（取值即字幕门
    下限），不新增 `stage2_dub` 第二份下限键，也不在代码内留任何下限常量。缺键、
    类型错误、非有限或 ≤0 一律抛 ValueError，不回落硬编码默认值。
    """
    import yaml

    config_path = path or STAGE_CONFIG_PATH
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except FileNotFoundError as exc:
        raise ValueError(f"缺少阶段配置 {config_path}（F-05）") from exc
    if not isinstance(data, dict):
        raise ValueError(f"阶段配置顶层必须是映射: {config_path}")
    stage3 = data.get("stage3_compress")
    if not isinstance(stage3, dict):
        raise ValueError(
            "pipeline/config.yaml 缺少 stage3_compress 段（T-031：下限只能来自字幕门）")
    gate = stage3.get("subtitle_gate")
    if not isinstance(gate, dict):
        raise ValueError(
            "pipeline/config.yaml 缺少 stage3_compress.subtitle_gate"
            "（T-031：下限只能来自字幕门）")
    if "min_duration_seconds" not in gate:
        raise ValueError(
            "config stage3_compress.subtitle_gate 缺键: min_duration_seconds（T-031）")
    value = gate["min_duration_seconds"]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(
            "stage3_compress.subtitle_gate.min_duration_seconds 必须是数值，"
            f"实际为 {value!r}")
    if not math.isfinite(value) or value <= 0:
        raise ValueError(
            "stage3_compress.subtitle_gate.min_duration_seconds 必须是正的有限数值，"
            f"实际为 {value!r}")
    return float(value)


def pause_policy_from_config(cfg: dict) -> dict:
    """从 stage2_dub 抽出单元间停顿策略（T-008 语义：源间隙等比保留）。"""
    return {
        "ratio": float(cfg["unit_pause_ratio"]),
        "min_seconds": float(cfg["unit_pause_min_seconds"]),
        "max_seconds": float(cfg["unit_pause_max_seconds"]),
    }


def intra_pause_policy_from_config(cfg: dict) -> dict:
    """从 stage2_dub 抽出单元内停顿策略（源 cue 边界处停顿，Lead 方案 a）。"""
    return {
        "ratio": float(cfg["intra_pause_ratio"]),
        "min_seconds": float(cfg["intra_pause_min_seconds"]),
        "max_seconds": float(cfg["intra_pause_max_seconds"]),
        "detect_min_ms": int(cfg["intra_pause_detect_min_ms"]),
        "silence_threshold": float(cfg["intra_pause_silence_threshold"]),
        "insert_search_seconds": float(cfg["intra_pause_insert_search_seconds"]),
        "match_tolerance_seconds": float(cfg["intra_pause_match_tolerance_seconds"]),
        "side_window_ms": int(cfg["intra_pause_side_window_ms"]),
        "fade_ms": int(cfg["intra_pause_fade_ms"]),
        "noise_floor": float(cfg["intra_pause_noise_floor"]),
    }


def audio_splice_policy_from_config(cfg: dict) -> dict:
    """单元间与单元内共用的安全拼接参数（T-022）。"""
    return {
        "fade_ms": int(cfg["intra_pause_fade_ms"]),
        "noise_floor": float(cfg["intra_pause_noise_floor"]),
    }


# ---------------------------------------------------------------------------
# SRT / 单元解析
# ---------------------------------------------------------------------------


def parse_timestamp(h, m, s, ms):
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def _split_blocks(content: str):
    return re.split(r"\r?\n\r?\n", content.strip())


def parse_srt(path, bilingual=False):
    """返回 [(start_sec, end_sec, text)]。

    bilingual=True 时只取每条字幕的最后一个文本行（中文），不拼接英文原文。
    """
    with open(path, "r", encoding="utf-8-sig") as f:
        content = f.read()
    items = []
    for block in _split_blocks(content):
        lines = [ln for ln in block.splitlines() if ln.strip()]
        if len(lines) < 2:
            continue
        m = TIME_RE.search(lines[0]) or TIME_RE.search(lines[1])
        if not m:
            continue
        start = parse_timestamp(*m.groups()[:4])
        end = parse_timestamp(*m.groups()[4:])
        text_lines = [ln for ln in lines if not TIME_RE.search(ln)]
        if not text_lines:
            continue
        if text_lines[0].strip().isdigit():
            text_lines = text_lines[1:]  # 去掉 cue 序号
        if not text_lines:
            continue
        if bilingual:
            text = text_lines[-1].strip()
        else:
            text = "".join(text_lines).strip()
        if text:
            items.append((start, end, text))
    return items


def parse_srt_cues(path):
    """解析双语 SRT 为 cue 列表：{start, end, text_zh, text_en}。

    英上中下的双语 SRT：最后一个文本行是中文，其余行是英文原文。
    单语（只有一行文本）的 cue 英文为空。
    """
    with open(path, "r", encoding="utf-8-sig") as f:
        content = f.read()
    cues = []
    for block in _split_blocks(content):
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if len(lines) < 2:
            continue
        m = TIME_RE.search(lines[0]) or TIME_RE.search(lines[1])
        if not m:
            continue
        start = parse_timestamp(*m.groups()[:4])
        end = parse_timestamp(*m.groups()[4:])
        text_lines = [ln for ln in lines if not TIME_RE.search(ln)]
        if text_lines and text_lines[0].isdigit():
            text_lines = text_lines[1:]
        if not text_lines:
            continue
        text_zh = text_lines[-1]
        text_en = " ".join(t for t in text_lines[:-1] if t)
        cues.append({
            "start": start,
            "end": end,
            "text_zh": text_zh,
            "text_en": _normalize_space(text_en),
        })
    return cues


def _normalize_space(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def load_units(path):
    """读取 Stage1 完整语义单元（units.json）。

    冻结字段：start / end（源视频秒）+ text（中文，Stage1 是唯一改写 owner）。
    按源起点稳定排序；缺字段或空文本直接报错，不做静默跳过。
    """
    with open(path, "r", encoding="utf-8-sig") as f:
        data = json.load(f)
    if isinstance(data, dict):
        data = data.get("units")
    if not isinstance(data, list):
        raise ValueError(f"units 输入必须是数组: {path}")
    units = []
    for idx, item in enumerate(data, 1):
        if not isinstance(item, dict):
            raise ValueError(f"units[{idx}] 不是对象: {path}")
        missing = [k for k in ("start", "end", "text") if k not in item]
        if missing:
            raise ValueError(f"units[{idx}] 缺字段 {missing}: {path}")
        start = float(item["start"])
        end = float(item["end"])
        text = str(item["text"]).strip()
        if not text:
            raise ValueError(f"units[{idx}] 文本为空: {path}")
        if end <= start:
            raise ValueError(f"units[{idx}] 源区间非法（end<=start）: {path}")
        units.append({"source_start": start, "source_end": end, "text_zh": text})
    if not units:
        return []
    units.sort(key=lambda u: (u["source_start"], u["source_end"]))
    for prev, cur in zip(units, units[1:]):
        if cur["source_start"] < prev["source_end"] - 1e-6:
            print(
                "警告：单元源区间重叠 "
                f"[{prev['source_start']:.3f},{prev['source_end']:.3f}] 与 "
                f"[{cur['source_start']:.3f},{cur['source_end']:.3f}]；"
                "英文汇集按区间重叠归属，不合并单元", flush=True)
    return units


def units_from_srt(path, bilingual=False):
    """把单元级 SRT 当作完整单元列表（每个 cue 一个单元）。"""
    return [
        {"source_start": start, "source_end": end, "text_zh": text}
        for start, end, text in parse_srt(path, bilingual=bilingual)
    ]


def collect_english(units, cues):
    """按单元源区间从源双语 SRT 汇集英文 text。

    归属规则：cue 与单元源区间有正长度重叠（cue.end > unit.start 且
    cue.start < unit.end）即归属于该单元，保持 cue 顺序以空格拼接。
    """
    collected = []
    for unit in units:
        parts = []
        for cue in cues or []:
            if cue["end"] <= unit["source_start"] + 1e-9:
                continue
            if cue["start"] >= unit["source_end"] - 1e-9:
                continue
            if cue["text_en"]:
                parts.append(cue["text_en"])
        collected.append(_normalize_space(" ".join(parts)))
    return collected


def assign_unit_ids(units):
    """按单元顺序分配稳定 unit_id（unit_0001...），并保留 1 基序号。"""
    for idx, unit in enumerate(units, 1):
        unit["unit_id"] = f"unit_{idx:04d}"
        unit["unit_index"] = idx
    return units


# ---------------------------------------------------------------------------
# 音频基础工具
# ---------------------------------------------------------------------------


def to_mono(audio):
    """Normalize model output to a 1-D float tensor."""
    if isinstance(audio, torch.Tensor):
        a = audio.detach().cpu().float()
    else:
        a = torch.tensor(audio, dtype=torch.float32)
    if a.dim() == 2:
        a = a.mean(dim=0) if a.shape[0] < a.shape[1] else a.mean(dim=1)
    return a.flatten()


def collapse_long_silences(audio, sr, threshold_ratio=0.02, max_silence_ms=400, keep_ms=150):
    """旧策略：把单元内 >400ms 停顿一刀压到 150ms。

    2026-11-28 Lead 批准“单元内停顿恢复”后本函数仅作**回退路径**：没有源 cue
    信息（未提供 `--source-srt`）时维持既有行为（约束 4：`--srt` 每 cue 一单元、
    无单元内间隙 → 行为不变）。有源 cue 时由 `apply_intra_pauses` 取代：
    源 cue 边界落 `clamp(源间隙×ratio, 0.15, 1.20)` 下限、内部静音以 1.20s 为上限
    （不再无条件压到 150ms）。
    """
    arr = audio.numpy()
    peak = float(np.abs(arr).max())
    if peak <= 1e-8:
        return audio
    thr = peak * threshold_ratio
    silent = np.abs(arr) <= thr
    padded = np.concatenate(([False], silent, [False]))
    changes = np.diff(padded.astype(np.int8))
    starts = np.where(changes == 1)[0]
    ends = np.where(changes == -1)[0]
    max_len = int(sr * max_silence_ms / 1000)
    keep_len = int(sr * keep_ms / 1000)
    pieces = []
    prev = 0
    for s, e in zip(starts, ends):
        if e - s > max_len:
            pieces.append(arr[prev:s])
            pieces.append(arr[e - keep_len:e])
            prev = e
    pieces.append(arr[prev:])
    out = np.concatenate(pieces)
    return torch.tensor(out, dtype=torch.float32)


def trim_silence(audio, sr, threshold_ratio=0.02, keep_ms=30, tail_ms=80):
    """只切掉 CosyVoice 通常带出的句首/句尾静音，不动语音本体。"""
    arr = audio.numpy()
    peak = float(np.abs(arr).max())
    if peak <= 1e-8:
        return audio
    idx = np.flatnonzero(np.abs(arr) > peak * threshold_ratio)
    if len(idx) == 0:
        return audio
    start = max(0, int(idx[0]) - int(sr * keep_ms / 1000))
    stop = min(len(arr), int(idx[-1]) + int(sr * tail_ms / 1000))
    return audio[start:stop]


def peak_of(audio) -> float:
    """音频峰值（绝对值最大值）。空音频峰值记 0。"""
    if not torch.is_tensor(audio):
        audio = torch.as_tensor(audio, dtype=torch.float32)
    if audio.numel() == 0:
        return 0.0
    return float(audio.detach().cpu().abs().max().item())


def normalize_peak(audio, target: float):
    """全片峰值归一：返回 (归一后音频, 线性增益)。最终峰值严格等于 target。"""
    peak = peak_of(audio)
    if peak <= 0.0:
        return audio, 1.0
    gain = float(target) / peak
    return audio * gain, gain


# ---------------------------------------------------------------------------
# 时间戳 / SRT 输出
# ---------------------------------------------------------------------------


def fmt_ts(t: float) -> str:
    total_ms = int(round(float(t) * 1000))
    h, rem = divmod(total_ms, 3600000)
    m, rem = divmod(rem, 60000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_natural_srt(path, entries) -> None:
    """写自然中文 SRT：条目与主音频使用同一份放置跨度。"""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for i, r in enumerate(entries, 1):
            f.write(f"{i}\n{fmt_ts(r['natural_start'])} --> {fmt_ts(r['natural_end'])}\n"
                    f"{r['text_zh']}\n\n")
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# VAD 区间（源侧落盘 + 自然侧导出）
# ---------------------------------------------------------------------------


def _merge_spans(spans, tolerance=1e-6):
    ordered = sorted(
        ({"start": round(float(s["start"]), 3), "end": round(float(s["end"]), 3)}
         for s in spans if float(s["end"]) > float(s["start"])),
        key=lambda s: s["start"])
    merged = []
    for span in ordered:
        if merged and span["start"] <= merged[-1]["end"] + tolerance:
            merged[-1]["end"] = max(merged[-1]["end"], span["end"])
        else:
            merged.append(dict(span))
    return merged


def complement_intervals(spans, duration) -> list:
    """由语音区间导出非语音区间（[0, duration] 内的补集）。"""
    silence = []
    cursor = 0.0
    for span in _merge_spans(spans):
        if span["start"] > cursor + 1e-6:
            silence.append({"start": round(cursor, 3), "end": round(span["start"], 3)})
        cursor = max(cursor, span["end"])
    duration = round(float(duration), 3)
    if duration > cursor + 1e-6:
        silence.append({"start": round(cursor, 3), "end": duration})
    return silence


def load_source_vad(path):
    """读取 ASR 阶段（pipeline/asr/inference.py VAD 段）落盘的源侧 VAD 区间。"""
    with open(path, "r", encoding="utf-8-sig") as f:
        data = json.load(f)
    if not isinstance(data, dict) or "speech" not in data:
        raise ValueError(f"源 VAD 区间文件缺 speech 字段: {path}")
    speech = [s for s in data["speech"] if float(s["end"]) > float(s["start"])]
    duration = data.get("duration_seconds")
    if duration is None:
        duration = max([float(s["end"]) for s in speech], default=0.0)
    return {
        "method": data.get("method", "silero_vad"),
        "audio": data.get("audio"),
        "sample_rate": data.get("sample_rate"),
        "duration_seconds": round(float(duration), 3),
        "speech": _merge_spans(speech),
        "silence": complement_intervals(speech, duration),
    }


def build_vad_intervals(natural_speech, duration, sample_rate, audio_path, source_vad=None):
    """组装 vad_intervals.json：自然侧由单元放置跨度导出，源侧来自 Silero VAD。"""
    speech = _merge_spans(natural_speech)
    return {
        "schema_version": 1,
        "natural": {
            "method": "unit_placement",
            "audio": os.path.abspath(audio_path),
            "sample_rate": sample_rate,
            "duration_seconds": round(float(duration), 3),
            "speech": speech,
            "silence": complement_intervals(speech, duration),
        },
        "source": source_vad,
    }


# ---------------------------------------------------------------------------
# 模型生命周期
# ---------------------------------------------------------------------------


def release_tts_model(holder: dict, key: str = "model") -> dict:
    """显式卸载 TTS 模型并清理适用缓存（DESIGN §4 / F-01 / I-08）。

    正常与异常路径都必须在返回前调用；子进程退出只作为最终资源边界。
    """
    stats = {}
    if torch.cuda.is_available():
        stats["allocated_before"] = torch.cuda.memory_allocated()
        stats["reserved_before"] = torch.cuda.memory_reserved()
    holder.pop(key, None)
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
        stats["allocated_after"] = torch.cuda.memory_allocated()
        stats["reserved_after"] = torch.cuda.memory_reserved()
    return stats


# fp16：LLM/flow 走 torch.cuda.amp.autocast 半精度；flow 估计器是独立
# ONNX（仓库只提供 fp32 版），不受影响。Lead 批准：不开 fp32，开 fp16。
# 该常量同时用于续跑指纹（T-054 修复），保证"请求精度"只有一处来源。
MODEL_FP16 = True


def _effective_fp16(requested) -> bool:
    """实际生效的推理精度：CosyVoice 在无 CUDA 时把 fp16 强制降级为 fp32
    （server/tts/CosyVoice/cosyvoice/cli/cosyvoice.py:209-211）。续跑指纹必须
    反映真实精度，否则显卡可用性变化会让 fp16/fp32 合成的片段混拼。"""
    return bool(requested) and torch.cuda.is_available()


def _load_model(model_dir):
    print(f"Loading model from {model_dir} ...", flush=True)
    model = AutoModel(model_dir=model_dir, fp16=MODEL_FP16)
    print(f"Model ready, sample_rate={model.sample_rate}", flush=True)
    return model


# ---------------------------------------------------------------------------
# 合成
# ---------------------------------------------------------------------------


def _synth_clip(model, text, sr, prompt_text, prompt_wav, use_zero_shot, instruct,
                zero_shot_spk_id=None, collapse_pauses=True):
    """合成一个完整单元；不做任何文本改写（Stage1 是改写唯一 owner）。

    `collapse_pauses=False` 时只做首尾静音修剪，把内部停顿原样交给
    `apply_intra_pauses`（单元内停顿策略）处理；没有源 cue 信息时保持旧行为
    （`collapse_long_silences`）以满足“--srt 每 cue 一单元行为不变”。
    """
    chunks = []
    if zero_shot_spk_id:
        gen = model.inference_zero_shot(
            text, "", "", zero_shot_spk_id=zero_shot_spk_id, stream=False)
    elif use_zero_shot:
        gen = model.inference_zero_shot(text, prompt_text, prompt_wav, stream=False)
    else:
        gen = model.inference_instruct2(text, instruct, prompt_wav, stream=False)
    for result in gen:
        chunks.append(to_mono(result["tts_speech"]))
    if not chunks:
        raise RuntimeError(f"TTS 未产出音频（unit text={text[:20]!r}）")
    raw = torch.cat(chunks)
    trimmed = trim_silence(raw, sr)
    if not collapse_pauses:
        return trimmed
    return collapse_long_silences(trimmed, sr)


def _peak_fix(model, text, sr, synth_kwargs, peak_fix_threshold, peak_fix_retries):
    """峰值异常单元重合成：保留峰值最低的一次结果（I-03）。"""
    clip = _synth_clip(model, text, sr, **synth_kwargs)
    peak = peak_of(clip)
    attempts = 0
    trace = [round(peak, 4)]
    while peak > peak_fix_threshold and attempts < peak_fix_retries:
        attempts += 1
        alt = _synth_clip(model, text, sr, **synth_kwargs)
        alt_peak = peak_of(alt)
        trace.append(round(alt_peak, 4))
        if alt_peak < peak:
            clip, peak = alt, alt_peak
    return clip, attempts, trace


def _has_speech_text(text) -> bool:
    """是否含语音字符（字母/数字，覆盖中英与一切语言文字）。

    仅标点/空白（如 stage1 清洗后的「。」单元）返回 False：
    TTS 无法合成，改为输出目标时长静音，不再 raise 杀整个作业。
    """
    import unicodedata
    return any(unicodedata.category(ch)[:1] in ("L", "N") for ch in text)


def clamp_unit_pause(gap_seconds, ratio, min_seconds, max_seconds) -> float:
    """单元间停顿 = clamp(源间隙 × ratio, min_seconds, max_seconds)。

    源间隙为负（源单元区间重叠）时按 0 处理，即落到下限，行为与旧基线一致。
    """
    gap = max(0.0, float(gap_seconds))
    return min(max(gap * float(ratio), float(min_seconds)), float(max_seconds))


def compute_unit_pauses(units, pause_seconds=None, pause_policy=None) -> list:
    """逐边界计算单元间停顿（逐边界而非全局），供合成与审计共用。

    优先级：显式 `pause_seconds`（固定停顿，兼容旧 --pause）> `pause_policy`
    （源间隙等比 clamp）> 0。停顿只加在相邻单元之间，首单元起点与末单元收尾不变。
    """
    if pause_policy is not None:
        ratio = float(pause_policy["ratio"])
        min_pause = float(pause_policy["min_seconds"])
        max_pause = float(pause_policy["max_seconds"])
    pauses = []
    for prev, cur in zip(units, units[1:]):
        gap = float(cur["source_start"]) - float(prev["source_end"])
        if pause_seconds is not None:
            seconds = max(0.0, float(pause_seconds))
        elif pause_policy is not None:
            seconds = clamp_unit_pause(gap, ratio, min_pause, max_pause)
        else:
            seconds = 0.0
        pauses.append({
            "after_unit": prev.get("unit_id"),
            "next_unit": cur.get("unit_id"),
            "source_gap_seconds": round(gap, 3),
            "pause_seconds": round(seconds, 3),
        })
    return pauses


def detect_internal_silences(audio, sr, threshold_ratio=0.02, min_ms=60) -> list:
    """检测片段内部（不含首尾边缘）的静音区间，返回 [(start_sample, end_sample)]。

    阈值相对本片段峰值；首尾静音由 `trim_silence` 负责，这里不返回，避免把
    片段边界当成“句间停顿”重复处理。只做检测，不改动音频。
    """
    arr = audio.numpy() if torch.is_tensor(audio) else np.asarray(audio, dtype=np.float32)
    size = int(arr.size)
    if size == 0:
        return []
    peak = float(np.abs(arr).max())
    if peak <= 1e-8:
        return []
    silent = np.abs(arr) <= peak * float(threshold_ratio)
    padded = np.concatenate(([False], silent, [False]))
    changes = np.diff(padded.astype(np.int8))
    starts = np.where(changes == 1)[0]
    ends = np.where(changes == -1)[0]
    min_len = max(1, int(round(float(sr) * float(min_ms) / 1000.0)))
    spans = []
    for start, end in zip(starts, ends):
        if end - start < min_len:
            continue
        if start <= 0 or end >= size:
            continue
        spans.append((int(start), int(end)))
    return spans


def compute_intra_pauses(unit, cues, policy) -> list:
    """逐边界计算单元内停顿目标（源 cue 边界落点 + 时长）。

    源 cue 间隙 = 相邻两条落在该单元源区间内的源 cue 的时间轴间隙；
    目标停顿 = clamp(间隙 × ratio, min, max)。`relative_position` 是停顿起点在
    单元源区间内的归一化位置，用于在合成音频里找最近的天然静音。
    """
    if not cues or not policy:
        return []
    ratio = float(policy["ratio"])
    lo = float(policy["min_seconds"])
    hi = float(policy["max_seconds"])
    unit_start = float(unit["source_start"])
    unit_end = float(unit["source_end"])
    span = unit_end - unit_start
    inside = [c for c in cues
              if c["end"] > unit_start + 1e-9 and c["start"] < unit_end - 1e-9]
    pauses = []
    for prev, cur in zip(inside, inside[1:]):
        gap = max(0.0, float(cur["start"]) - float(prev["end"]))
        seconds = min(max(gap * ratio, lo), hi)
        position = 0.5 if span <= 0 else (float(prev["end"]) - unit_start) / span
        pauses.append({
            "source_gap_seconds": round(gap, 3),
            "pause_seconds": round(seconds, 3),
            "relative_position": round(min(max(position, 0.0), 1.0), 4),
        })
    return pauses


def attach_intra_pauses(units, cues, policy) -> None:
    """把每个单元的单元内停顿目标挂到单元上（供合成与审计共用）。"""
    for unit in units:
        unit["intra_pauses"] = compute_intra_pauses(unit, cues, policy)


def _splice_settings(policy) -> dict:
    """安全拼接参数；直接调用旧策略字典时使用 8ms / -80dBFS 兼容默认值。"""
    policy = policy or {}
    return {
        "fade_ms": int(policy.get("fade_ms", 8)),
        "noise_floor": float(policy.get("noise_floor", 0.0001)),
    }


def _low_energy_window(arr, start, stop, threshold) -> dict:
    """同时以窗口峰值和 RMS 证明低能量；单个采样最低点不算静音。"""
    start, stop = max(0, int(start)), min(arr.size, int(stop))
    if stop <= start:
        return {"safe": False, "peak": None, "rms": None}
    window = np.abs(arr[start:stop])
    peak = float(window.max())
    rms = float(np.sqrt(np.mean(np.square(window, dtype=np.float64))))
    return {"safe": bool(peak <= threshold and rms <= threshold),
            "peak": peak, "rms": rms}


def _safe_insertion_point(arr, sr, center, radius_seconds, threshold,
                          side_window_seconds) -> tuple:
    """在连续低能量区内找落点，保证两侧完整窗口均为低能量（T-022）。

    返回 (point, left_metrics, right_metrics)；找不到返回 (None, ..., ...)。
    不再用全窗口的 argmin：语音里的单个零交叉不能成为插入依据。
    """
    side = max(1, int(round(float(sr) * float(side_window_seconds))))
    half = max(0, int(round(float(sr) * float(radius_seconds))))
    lo = max(side, min(int(center) - half, arr.size - side))
    hi = min(arr.size - side, max(int(center) + half, side))
    if hi < lo:
        return None, None, None
    silent = np.abs(arr[lo:hi]) <= threshold
    changes = np.diff(np.r_[False, silent, False].astype(np.int8))
    starts, ends = np.where(changes == 1)[0] + lo, np.where(changes == -1)[0] + lo
    best = None
    for start, end in zip(starts, ends):
        if end - start < 2 * side:
            continue
        point = min(max(int(center), int(start) + side), int(end) - side)
        left = _low_energy_window(arr, point - side, point, threshold)
        right = _low_energy_window(arr, point, point + side, threshold)
        if not left["safe"] or not right["safe"]:
            continue
        distance = abs(point - int(center))
        if best is None or distance < best[0]:
            best = (distance, point, left, right)
    if best is None:
        return None, None, None
    return best[1], best[2], best[3]


def _pause_audio(length, sr, settings) -> np.ndarray:
    """低电平确定性底噪；PCM16 下也不会退化成整段硬零。"""
    length = max(0, int(length))
    if length == 0:
        return np.empty(0, dtype=np.float32)
    rng = np.random.default_rng(24022)
    return (rng.uniform(-1.0, 1.0, length) *
            float(settings["noise_floor"])).astype(np.float32)


def _concat_audio_parts(parts, sr, settings) -> np.ndarray:
    """等长拼接：接缝两侧各 5–10ms 交叉淡化到底噪，不增删采样。

    这不是重叠相加（会改变时长），而是让左尾/右头在同一底噪上互补交接。
    只修改接缝边缘；调用方须先保证落点两侧为低能量窗口。
    """
    pieces = [np.asarray(p, dtype=np.float32).copy() for p in parts if len(p)]
    if not pieces:
        return np.empty(0, dtype=np.float32)
    fade = max(1, int(round(float(sr) * float(settings["fade_ms"]) / 1000.0)))
    for index in range(1, len(pieces)):
        left, right = pieces[index - 1], pieces[index]
        count = min(fade, left.size, right.size)
        if count <= 0:
            continue
        weight = np.sin(np.linspace(0.0, np.pi / 2.0, count)) ** 2
        noise = _pause_audio(2 * count, sr, settings)
        left[-count:] = left[-count:] * (1.0 - weight) + noise[:count] * weight
        right[:count] = noise[count:] * (1.0 - weight) + right[:count] * weight
    return np.concatenate(pieces).astype(np.float32)


def pad_unit_to_min_duration(clip, sr, min_seconds, settings) -> tuple:
    """T-031：单元自然时长不足下限时，只在尾部补低电平/淡化静音。

    下限来自 `load_unit_min_duration`（字幕门同键），本函数不再持任何数值常量。
    未达下限时追加 `_pause_audio` 底噪（非硬零），接缝用 `_concat_audio_parts`
    做 5–10ms 交叉淡化；不拉伸、不压缩、不截断、不改文本。返回
    `(clip, 追加采样数)`；已达下限（或未启用下限）时原样返回，逐字节不变。
    """
    if min_seconds is None:
        return clip, 0
    min_samples = int(math.ceil(float(min_seconds) * float(sr) - 1e-9))
    if min_samples <= 0:
        return clip, 0
    arr = clip.numpy() if torch.is_tensor(clip) else np.asarray(clip, dtype=np.float32)
    if int(arr.size) >= min_samples:
        return clip, 0
    added = min_samples - int(arr.size)
    pad = _pause_audio(added, sr, settings)
    padded = _concat_audio_parts([np.asarray(arr, dtype=np.float32), pad], sr, settings)
    return torch.from_numpy(np.ascontiguousarray(padded)), int(padded.size) - int(arr.size)


def apply_intra_pauses(audio, sr, targets, policy) -> tuple:
    """按源 cue 边界安全调整单元内停顿，保持采样总数与两层 clamp 公式。

    只有 source_gap>0 的目标可以 floor/insert；source_gap=0 只保留 cap，不强制
    下限。天然静音和插入落点都验证两侧低能量窗口。所有被编辑的静音使用低电平
    底噪和 5–10ms 接缝淡化，杜绝单点落零与硬零拼接。返回 (新音频, 逐边界审计)。
    """
    if not policy:
        return audio, []
    arr = audio.numpy().copy() if torch.is_tensor(audio) else np.asarray(audio, dtype=np.float32).copy()
    if arr.size == 0:
        return audio, []
    hi = float(policy["max_seconds"])
    hi_samples = max(0, int(round(hi * sr)))
    tolerance = float(policy["match_tolerance_seconds"])
    search = float(policy["insert_search_seconds"])
    threshold_ratio = float(policy["silence_threshold"])
    peak = float(np.abs(arr).max())
    threshold = peak * threshold_ratio
    settings = _splice_settings(policy)
    side_window = float(policy.get("side_window_ms", 20)) / 1000.0
    duration = arr.size / float(sr)
    silences = detect_internal_silences(
        audio, sr, threshold_ratio, policy["detect_min_ms"])

    # 静音一律以 max 为上限（cap），匹配到的正源间隙边界再抬到目标下限（floor）。
    plan = []  # (start, end, new_len)；start == end 表示插入点
    cap_len = {i: min(e - s, hi_samples) for i, (s, e) in enumerate(silences)}
    matched = {}
    cursor = 0
    audit = []
    ordered = sorted(targets, key=lambda t: t["relative_position"])
    for target in ordered:
        want = min(max(int(round(float(target["pause_seconds"]) * sr)), 0), hi_samples)
        source_gap = float(target["source_gap_seconds"])
        position = float(target["relative_position"]) * duration
        base = {
            "source_gap_seconds": target["source_gap_seconds"],
            "target_pause_seconds": round(want / sr, 3),
            "position_seconds": round(position, 3),
            "side_window_ms": round(side_window * 1000, 3),
            "fade_ms": settings["fade_ms"],
            "noise_floor": settings["noise_floor"],
        }
        if source_gap <= 0:
            audit.append({**base, "action": "skipped_zero_source_gap",
                          "reason": "source_gap must be positive",
                          "natural_silence_seconds": 0.0,
                          "applied_pause_seconds": 0.0})
            continue

        best_idx, best_dist = None, None
        for idx in range(cursor, len(silences)):
            start, end = silences[idx]
            dist = abs((start + end) / 2.0 / sr - position)
            if best_dist is None or dist < best_dist:
                best_idx, best_dist = idx, dist
        if best_idx is not None and best_dist is not None and best_dist <= tolerance:
            start, end = silences[best_idx]
            side = min(max(1, int(round(side_window * sr))), (end - start) // 2)
            left = _low_energy_window(arr, start, start + side, threshold)
            right = _low_energy_window(arr, end - side, end, threshold)
            if left["safe"] and right["safe"]:
                matched[best_idx] = max(cap_len[best_idx], want)
                cursor = best_idx + 1
                audit.append({
                    **base,
                    "action": "raise_natural" if want > cap_len[best_idx] else "keep_natural",
                    "natural_silence_seconds": round((end - start) / sr, 3),
                    "applied_pause_seconds": round(matched[best_idx] / sr, 3),
                    "position_seconds": round((start + end) / 2.0 / sr, 3),
                    "left_window": left, "right_window": right,
                })
                continue

        point, left, right = _safe_insertion_point(
            arr, sr, int(round(position * sr)), search, threshold, side_window)
        if point is not None and want > 0:
            plan.append((point, point, want))
            audit.append({
                **base, "action": "insert", "natural_silence_seconds": 0.0,
                "applied_pause_seconds": round(want / sr, 3),
                "position_seconds": round(point / sr, 3),
                "left_window": left, "right_window": right,
            })
        else:
            audit.append({
                **base, "action": "skipped_unsafe_insertion",
                "reason": "no contiguous bilateral low-energy window",
                "natural_silence_seconds": 0.0,
                "applied_pause_seconds": 0.0,
            })

    # 即使时长不变也重建静音，清掉历史硬零；接缝淡化不改变任何区间采样数。
    for idx, (start, end) in enumerate(silences):
        plan.append((start, end, matched.get(idx, cap_len[idx])))

    plan.sort(key=lambda item: item[0])
    merged_plan = []
    for start, end, new_len in plan:
        if start == end and merged_plan and merged_plan[-1][0] <= start <= merged_plan[-1][1]:
            prev_start, prev_end, prev_len = merged_plan[-1]
            merged_plan[-1] = (prev_start, prev_end, prev_len + new_len)
        else:
            merged_plan.append((start, end, new_len))
    pieces = []
    prev = 0
    for start, end, new_len in merged_plan:
        if start < prev:
            continue
        pieces.append(arr[prev:start])
        pieces.append(_pause_audio(new_len, sr, settings))
        prev = end if end > start else start
    pieces.append(arr[prev:])
    out = _concat_audio_parts(pieces, sr, settings)
    return torch.tensor(out, dtype=torch.float32), audit


# ---------------------------------------------------------------------------
# T-054：单元级 clip 清单与指纹续跑（DESIGN §5.17）
# ---------------------------------------------------------------------------

CLIPS_MANIFEST_FILENAME = "manifest.json"
CLIPS_MANIFEST_SCHEMA_VERSION = 1
CLIPS_FINGERPRINT_VERSION = 1
CLIPS_MANIFEST_UNAVAILABLE = "clips manifest 不可用，全量重合成"

# record 中随 clip 一起缓存的非时间派生字段（DESIGN §5.17）。natural_start /
# natural_end / natural_samples / natural_duration 不入清单：续跑时按当前 cursor
# 与 clip 采样数重算，避免停顿策略变化导致时间轴漂移。
_CLIP_RECORD_KEYS = (
    "source_start",
    "source_end",
    "text_zh",
    "text_en",
    "min_duration_seconds",
    "padded_tail_seconds",
    "peak_natural",
    "peak_fix_attempts",
    "peak_trace",
    "intra_pause_count",
    "intra_pause_added_seconds",
)


def clips_manifest_path(clips_dir) -> str:
    """清单固定落在 `<clips_dir>/manifest.json`（中间产物，不对外暴露）。"""
    return os.path.join(str(clips_dir), CLIPS_MANIFEST_FILENAME)


def _sha256_file(path):
    """文件内容哈希；文件缺失/不可读返回 None（续跑判定不得抛异常）。"""
    if not path:
        return None
    try:
        digest = hashlib.sha256()
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                digest.update(block)
        return digest.hexdigest()
    except OSError:
        return None


def _voice_identity(prompt_wav) -> dict:
    """音色指纹：参考 wav 的路径 + 字节数 + 内容哈希（换音色/换参考即失效）。"""
    if not prompt_wav:
        return {"path": None, "size": None, "sha256": None}
    try:
        size = int(os.path.getsize(prompt_wav))
    except OSError:
        size = None
    return {
        "path": os.path.abspath(str(prompt_wav)),
        "size": size,
        "sha256": _sha256_file(prompt_wav),
    }


def _clip_fingerprint(unit, unit_id, sr, synth_kwargs, voice,
                      peak_fix_threshold, peak_fix_retries, min_unit_seconds,
                      intra_policy, splice_policy, fp16) -> str:
    """单元 clip 指纹（v1）：覆盖所有影响该单元音频的输入。

    **不含**单元间停顿配置（`pause_seconds`/`pause_policy`）——它只决定边界，
    不改变 clip 内容；也不含 `natural_*` 时间派生字段（由 cursor 重算）。
    `fp16` 必须是**实际生效**精度（见 `_effective_fp16`）：精度不同即同一单元
    音频不同，指纹不命中才能避免 fp16/fp32 片段混拼。
    """
    payload = {
        "unit_id": unit_id,
        "text_zh": unit.get("text_zh"),
        "sr": int(sr),
        "fp16": bool(fp16),
        "synth_kwargs": {
            "instruct": synth_kwargs.get("instruct"),
            "prompt_text": synth_kwargs.get("prompt_text"),
            "use_zero_shot": synth_kwargs.get("use_zero_shot"),
            "collapse_pauses": synth_kwargs.get("collapse_pauses", True),
        },
        "voice": voice,
        "peak_fix_threshold": float(peak_fix_threshold),
        "peak_fix_retries": int(peak_fix_retries),
        "min_unit_seconds": (
            None if min_unit_seconds is None else float(min_unit_seconds)),
        "intra_pauses": unit.get("intra_pauses") or [],
        "intra_policy": intra_policy,
        "splice_policy": splice_policy,
    }
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def load_clips_manifest(clips_dir):
    """读取 clip 清单；缺失/非法 JSON/schema 或指纹版本不符 → None + 一行 warning。"""
    path = clips_manifest_path(clips_dir)
    if not os.path.isfile(path):
        print(f"警告: {CLIPS_MANIFEST_UNAVAILABLE}（{path} 不存在）", flush=True)
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            payload = json.load(f)
    except (OSError, ValueError) as exc:
        print(f"警告: {CLIPS_MANIFEST_UNAVAILABLE}（{path} 解析失败：{exc}）",
              flush=True)
        return None
    if (not isinstance(payload, dict)
            or payload.get("schema_version") != CLIPS_MANIFEST_SCHEMA_VERSION
            or payload.get("fingerprint_version") != CLIPS_FINGERPRINT_VERSION
            or not isinstance(payload.get("units"), dict)):
        print(f"警告: {CLIPS_MANIFEST_UNAVAILABLE}（{path} schema/指纹版本不符）",
              flush=True)
        return None
    return payload


def _load_cached_clip(clips_dir, entry, sr):
    """命中条目 → 可复用的 float32 clip；缺失/损坏/空/非有限/采样率不符 → None。

    clip 以 float32 无损保存，加载后必须与首次合成逐采样相同（DESIGN §5.17）；
    任何不可信情形一律判未命中重合成，禁止用截断/空音频拼接。
    """
    clip_name = entry.get("clip")
    if not clip_name:
        return None
    path = os.path.join(str(clips_dir), clip_name)
    if not os.path.isfile(path):
        return None
    try:
        audio, file_sr = torchaudio.load(path)
    except (OSError, RuntimeError, ValueError):
        return None
    if int(file_sr) != int(sr):
        return None
    clip = to_mono(audio).to(torch.float32)
    if clip.numel() <= 0 or not bool(torch.isfinite(clip).all()):
        return None
    return clip


def _sync_reordered_clips(clips_dir, units, pending) -> int:
    """T-054 契约 1：clip 必须叫 `{unit_index:06d}.wav`。单元重排后续跑只能按
    `unit_id` 认领旧 clip，此处把文件名与条目里的 `clip` 同步到新序号。

    两阶段改名（旧名 -> 临时名 -> 新序号名）：单阶段会让先处理单元的新序号名
    覆盖尚未读取的另一单元旧 clip，造成串音。返回改名条数。
    """
    staged = []
    for idx, unit in enumerate(units, 1):
        entry = pending.get(unit["unit_id"])
        if not entry:
            continue
        old_name = entry.get("clip")
        new_name = f"{idx:06d}.wav"
        if not old_name or old_name == new_name:
            continue
        old_path = os.path.join(str(clips_dir), old_name)
        if not os.path.isfile(old_path):
            continue
        tmp_path = os.path.join(str(clips_dir), f".reorder_{idx:06d}.wav")
        try:
            os.replace(old_path, tmp_path)
        except OSError:
            continue  # 只读/抢占等异常不得中断续跑，该单元走重合成
        staged.append((unit["unit_id"], idx, tmp_path, new_name))
    for unit_id, idx, tmp_path, new_name in staged:
        try:
            os.replace(tmp_path, os.path.join(str(clips_dir), new_name))
        except OSError:
            continue
        pending[unit_id] = dict(pending[unit_id], clip=new_name, unit_index=idx)
    return len(staged)


def run_natural_units(
    model,
    units,
    sr,
    *,
    synth_kwargs,
    peak_fix_threshold,
    peak_fix_retries,
    pause_seconds=0.3,
    pause_policy=None,
    intra_policy=None,
    splice_policy=None,
    min_unit_seconds=None,
    clips_dir=None,
    fresh_clips=False,
    model_fp16=MODEL_FP16,
) -> dict:
    """按完整语义单元自然合成主音频（不塞槽、不拉伸、不截断）。

    时间轴完全由自然音频决定：单元顺序拼接，单元之间只在边界插入停顿
    （`pause_seconds` 固定停顿，或 `pause_policy` 按源间隙等比保留）。
    单元内部：给 `intra_policy` 且单元带 `intra_pauses` 目标时，由
    `apply_intra_pauses` 按源 cue 边界落点调整停顿（floor + cap），否则沿用
    `_synth_clip` 的旧 collapse 行为。
    T-054：给了 `clips_dir` 时按 `<clips_dir>/manifest.json` 的逐单元指纹续跑，
    命中且 clip 可加载的单元跳过合成；`--fresh-clips` 忽略复用全量重合成。
    指纹含实际生效精度（`model_fp16` 且 CUDA 可用），并随单元重排同步 clip 名。
    未给 `clips_dir` 时不读写清单，行为与旧实现逐字节一致。
    返回 output 与逐单元自然起止记录。
    """
    total = len(units)
    # 0 时长源区间的无语音单元（如 0.00s cue 清洗后的「。」）：不合成、不进
    # manifest，整个从时间线剔除——填静音会造出 source 起止相同的 manifest 条目，
    # compress 阶段判起止非法而杀作业（lecture19 #99 实证）。
    dropped = [u for u in units
               if float(u["source_end"]) <= float(u["source_start"])
               and not _has_speech_text(u.get("text_zh") or "")]
    if dropped:
        for u in dropped:
            print(f"{u['unit_id']} dropped (源区间 0 秒且无语音字符，不进时间线)",
                  flush=True)
        units = [u for u in units if u not in dropped]
        total = len(units)
    boundaries = compute_unit_pauses(
        units, pause_seconds=pause_seconds, pause_policy=pause_policy)
    parts = []
    records = []
    intra_audits = []
    cursor = 0  # 采样点游标：所有自然起止都由它导出，避免浮点漂移

    # T-054：清单只随 clips_dir 启用（Runner 固定传 work/tts/clips）。
    manifest_path = clips_manifest_path(clips_dir) if clips_dir else None
    pending = {}
    if manifest_path:
        if fresh_clips:
            print("clips manifest 复用已关闭（--fresh-clips），全量重合成", flush=True)
        else:
            cached_payload = load_clips_manifest(clips_dir)
            if cached_payload:
                current_ids = {unit["unit_id"] for unit in units}
                # 分支 (d)：清单有而本次 units 无的条目直接剔除
                pending = {unit_id: entry
                           for unit_id, entry in cached_payload["units"].items()
                           if unit_id in current_ids}
    voice = _voice_identity(synth_kwargs.get("prompt_wav"))
    reused_units = 0  # 复用命中的单元数（仅收尾日志，不当进度百分比）
    # 实际生效推理精度：CUDA 缺失时请求的 fp16 会被模型降级成 fp32，
    # 指纹必须按降级后的真实精度计算（否则续跑会混拼不同精度的片段）。
    fp16_effective = _effective_fp16(model_fp16)

    def _persist_manifest():
        _write_json(manifest_path, {
            "schema_version": CLIPS_MANIFEST_SCHEMA_VERSION,
            "sr": int(sr),
            "fingerprint_version": CLIPS_FINGERPRINT_VERSION,
            "units": pending,
        })

    if manifest_path and pending:
        moved = _sync_reordered_clips(clips_dir, units, pending)
        if moved:
            print(f"clips 重排：{moved} 个单元 clip 已按新序号改名", flush=True)
            _persist_manifest()

    for idx, unit in enumerate(units, 1):
        text = unit["text_zh"]
        unit_id = unit["unit_id"]
        intra_targets = unit.get("intra_pauses") or []
        fingerprint = _clip_fingerprint(
            unit, unit_id, sr, synth_kwargs, voice, peak_fix_threshold,
            peak_fix_retries, min_unit_seconds, intra_policy, splice_policy,
            fp16_effective)
        entry = pending.get(unit_id) if manifest_path else None
        clip = None
        if entry is not None:
            if entry.get("fingerprint") == fingerprint:
                clip = _load_cached_clip(clips_dir, entry, sr)
                if clip is None:
                    print(f"[{idx}/{total}] {unit_id} resynth (clip unavailable)",
                          flush=True)
            else:
                print(f"[{idx}/{total}] {unit_id} resynth (fingerprint mismatch)",
                      flush=True)

        if clip is not None:
            # 分支 (b)：命中指纹且 clip 可加载 → 跳过合成，直接用落盘音频
            cached_record = entry.get("record") or {}
            attempts = int(cached_record.get("peak_fix_attempts") or 0)
            peak_trace = list(cached_record.get("peak_trace") or [])
            intra_audit = list(entry.get("intra") or [])
            intra_added = float(cached_record.get("intra_pause_added_seconds") or 0.0)
            padded_seconds = float(cached_record.get("padded_tail_seconds") or 0.0)
            reused = True
        else:
            if _has_speech_text(text):
                clip, attempts, peak_trace = _peak_fix(
                    model, text, sr, synth_kwargs, peak_fix_threshold,
                    peak_fix_retries)
                if clip.numel() <= 0:
                    raise RuntimeError(
                        f"单元 {unit['unit_id']} 合成音频为空（禁止截断/空音频）")
            else:
                # 仅标点/空白单元（如「。」）：TTS 合不出音频，输出目标时长静音。
                source_dur = max(
                    0.0, float(unit["source_end"]) - float(unit["source_start"]))
                silence_dur = max(
                    source_dur, float(min_unit_seconds or 0.0), 0.2)
                clip = torch.zeros(int(round(silence_dur * sr)),
                                   dtype=torch.float32)
                attempts, peak_trace = 0, [0.0]
                print(f"[{idx}/{total}] {unit_id} skipped (无语音字符，"
                      f"输出 {silence_dur:.2f}s 静音)", flush=True)

            intra_audit = []
            if intra_policy is not None:
                before_samples = int(clip.numel())
                clip, intra_audit = apply_intra_pauses(
                    clip, sr, intra_targets, intra_policy)
                if clip.numel() <= 0:
                    raise RuntimeError(f"单元 {unit['unit_id']} 单元内停顿处理后音频为空")
                intra_added = (int(clip.numel()) - before_samples) / sr
            else:
                intra_added = 0.0

            # T-031：自然时长不足字幕门下限时，只在尾部补低电平/淡化静音；补足量
            # 计入 natural_duration/natural_samples 与自然起止，后续停顿/归一/拼接
            # 都基于补足后音频。已达下限的单元原样返回（逐字节不变）。
            clip, padded_samples = pad_unit_to_min_duration(
                clip, sr, min_unit_seconds, _splice_settings(splice_policy))
            padded_seconds = padded_samples / sr
            reused = False
        intra_audits.append(intra_audit)

        boundary = None
        if parts:
            boundary = boundaries[idx - 2]
            pause_samples = max(0, int(round(boundary["pause_seconds"] * sr)))
            boundary["pause_samples"] = pause_samples
            if pause_samples > 0:
                parts.append(torch.from_numpy(
                    _pause_audio(pause_samples, sr, _splice_settings(splice_policy))))
                cursor += pause_samples

        natural_start = cursor / sr
        natural_end = (cursor + clip.numel()) / sr
        parts.append(clip)
        cursor += clip.numel()

        record = {
            "unit_id": unit_id,
            "unit_index": idx,
            "source_start": round(float(unit["source_start"]), 3),
            "source_end": round(float(unit["source_end"]), 3),
            "natural_start": round(natural_start, 3),
            "natural_end": round(natural_end, 3),
            "natural_duration": round(clip.numel() / sr, 3),
            "natural_samples": int(clip.numel()),
            "min_duration_seconds": (
                round(float(min_unit_seconds), 3)
                if min_unit_seconds is not None else None),
            "padded_tail_seconds": round(float(padded_seconds), 3),
            "text_zh": text,
            "text_en": unit.get("text_en", ""),
            "peak_natural": round(peak_of(clip), 4),
            "peak_fix_attempts": attempts,
            "peak_trace": peak_trace,
            "intra_pause_count": len(intra_targets),
            "intra_pause_added_seconds": round(float(intra_added), 3),
        }
        records.append(record)

        if reused:
            reused_units += 1
            print(f"[{idx}/{total}] {unit_id} skipped (clip {entry.get('clip')})",
                  flush=True)
        else:
            pause_note = (
                f" pause_before={boundary['pause_seconds']:.2f}s"
                f" (gap {boundary['source_gap_seconds']:.2f}s)"
                if boundary else "")
            intra_note = ""
            if intra_targets:
                raised = sum(1 for a in intra_audit if a["action"] == "raise_natural")
                inserted = sum(1 for a in intra_audit if a["action"] == "insert")
                intra_note = (
                    f" intra[{len(intra_targets)}] raise={raised} insert={inserted}"
                    f" added={intra_added:+.2f}s")
            print(
                f"[{idx}/{total}] {unit['unit_id']} natural {clip.numel() / sr:.2f}s "
                f"(source {unit['source_start']:.2f}-{unit['source_end']:.2f}s)"
                f"{pause_note}{intra_note} "
                f"pad=+{padded_seconds:.2f}s "
                f"peak={record['peak_natural']:.3f} attempts={attempts}",
                flush=True)

        if clips_dir:
            clip_name = f"{idx:06d}.wav"
            if reused:
                # 命中条目保留（clip 不重写；重排已在循环前完成文件改名同步）
                pending[unit_id] = dict(entry, unit_index=idx, clip=clip_name)
            else:
                os.makedirs(clips_dir, exist_ok=True)
                # 覆盖同名文件前作废指向它的旧条目，避免下次误命中他人音频
                for other_id, other in list(pending.items()):
                    if other_id != unit_id and other.get("clip") == clip_name:
                        del pending[other_id]
                torchaudio.save(os.path.join(clips_dir, clip_name),
                                clip.unsqueeze(0), sr)
                pending[unit_id] = {
                    "unit_index": idx,
                    "clip": clip_name,
                    "fingerprint": fingerprint,
                    "record": {key: record[key] for key in _CLIP_RECORD_KEYS},
                    "intra": intra_audit,
                }
            # 原子整写（tmp + os.replace）：中断最多丢失当前单元条目
            _persist_manifest()

    if manifest_path:
        print(f"clips manifest 复用 {reused_units}/{total} 个单元：{manifest_path}",
              flush=True)

    settings = _splice_settings(splice_policy)
    if parts:
        output = torch.from_numpy(_concat_audio_parts(
            [part.numpy() for part in parts], sr, settings))
    else:
        output = torch.zeros(0, dtype=torch.float32)
    return {"output": output, "units": records, "pauses": boundaries,
            "intra": [{"unit_id": u["unit_id"], "boundaries": audit}
                      for u, audit in zip(units, intra_audits)]}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _resolve_voice(args):
    if args.prompt_wav:
        prompt_wav = args.prompt_wav
        lab = prompt_wav[:-4] + ".lab"
        if os.path.exists(lab):
            with open(lab, "r", encoding="utf-8-sig") as f:
                prompt_text = "You are a helpful assistant.<|endofprompt|>" + f.read().strip()
        else:
            prompt_text = None
    elif args.voice == "odette":
        prompt_wav = os.path.join(ODETTE_VOICE_DIR, "prompt.wav")
        with open(os.path.join(ODETTE_VOICE_DIR, "prompt.lab"), "r", encoding="utf-8-sig") as f:
            prompt_text = "You are a helpful assistant.<|endofprompt|>" + f.read().strip()
    else:
        prompt_wav = os.path.join(COSYVOICE_DIR, "asset", "zero_shot_prompt.wav")
        prompt_text = None
    return prompt_wav, prompt_text


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="唯一生产 TTS 入口：Stage1 完整单元自然合成中文 WAV/SRT + 单元 manifest "
                    "+ vad_intervals.json（不塞槽、不拉伸、不截断、不改文本）")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--units", help="Stage1 complete units JSON (start/end/text)")
    src.add_argument("--srt", help="unit-level Chinese SRT (each cue = one complete unit)")
    ap.add_argument(
        "--bilingual",
        action="store_true",
        help="--srt 为英上中下双语 SRT 时只取每个 cue 的中文行作为单元文本",
    )
    ap.add_argument(
        "--source-srt",
        default=None,
        help="源双语 SRT：按单元源区间汇集英文 text 写入 manifest",
    )
    ap.add_argument(
        "--vad-intervals",
        default=None,
        help="ASR 阶段落盘的源侧 VAD 区间 JSON（pipeline/asr/inference.py VAD 段产物）",
    )
    ap.add_argument(
        "--config",
        default=STAGE_CONFIG_PATH,
        help="stage config providing stage2_dub (peak parameters)",
    )
    ap.add_argument(
        "--model-dir",
        default=os.path.join(MODELS_DIR, "Fun-CosyVoice3-0.5B-2512"),
    )
    ap.add_argument(
        "--voice",
        choices=["odette", "default"],
        default="odette",
        help="odette = cloned game voice (default); default = built-in demo voice",
    )
    ap.add_argument(
        "--prompt-wav",
        default=None,
        help="custom reference wav (with a matching .lab file); overrides --voice",
    )
    ap.add_argument(
        "--instruct",
        default="You are a helpful assistant. 请用自然清晰的语气说。<|endofprompt|>",
        help="voice direction for CosyVoice3",
    )
    ap.add_argument(
        "--mode", choices=["units"], default="units",
        help="唯一模式 units：完整单元自然合成（align/concat 的 C/A/B 语义已废弃）",
    )
    ap.add_argument(
        "--pause", type=float, default=None,
        help="显式固定单元间停顿（秒），给定即覆盖 config 等比策略；默认 None 表示按 "
             "stage2_dub.unit_pause_* 逐边界 clamp(源间隙×ratio, min, max)",
    )
    ap.add_argument("--output", default="tts_output.wav", help="natural Chinese WAV")
    ap.add_argument("--natural-srt", default=None,
                    help="natural Chinese SRT matching the audio (default: <output>.natural.srt)")
    ap.add_argument("--manifest", default=None,
                    help="unit manifest JSON for T-012 (default: <output>.unit_manifest.json)")
    ap.add_argument("--vad-intervals-json", default=None,
                    help="vad_intervals.json path for T-012 (default: <output dir>/vad_intervals.json)")
    ap.add_argument("--decisions-json", default=None, help="audit JSON of peak/natural decisions")
    ap.add_argument("--clips-dir", default=None, help="optional dir to dump each natural unit clip")
    ap.add_argument(
        "--fresh-clips",
        action="store_true",
        help="T-054：忽略 clips/manifest.json 的复用命中，全量重合成（仍重写清单）",
    )
    return ap


def _default_decisions_path(output: str) -> str:
    stem, _ = os.path.splitext(output)
    return f"{stem}.tts_decisions.json"


def _default_sibling(output: str, suffix: str) -> str:
    stem, _ = os.path.splitext(output)
    return f"{stem}.{suffix}"


def _resolve_output_paths(args):
    natural_srt = args.natural_srt or _default_sibling(args.output, "natural.srt")
    manifest = args.manifest or _default_sibling(args.output, "unit_manifest.json")
    vad_json = args.vad_intervals_json or os.path.join(
        os.path.dirname(os.path.abspath(args.output)), VAD_INTERVALS_FILENAME)
    decisions = args.decisions_json or _default_decisions_path(args.output)
    return natural_srt, manifest, vad_json, decisions


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    natural_srt_path, manifest_path, vad_json_path, decisions_path = _resolve_output_paths(args)

    cfg = load_dub_config(args.config)
    peak_threshold = float(cfg["peak_fix_threshold"])
    peak_target = float(cfg["peak_target"])
    peak_retries = int(cfg["peak_fix_retries"])
    pause_policy = pause_policy_from_config(cfg)
    splice_policy = audio_splice_policy_from_config(cfg)
    # T-031：单元自然时长下限复用字幕门键；必须在加载模型前完成校验。
    min_unit_seconds = load_unit_min_duration(args.config)

    if args.units:
        units = load_units(args.units)
        units_input = os.path.abspath(args.units)
    else:
        units = units_from_srt(args.srt, bilingual=args.bilingual)
        units_input = os.path.abspath(args.srt)

    if not units:
        # I-12：空输入给出受控结果，不涉及模型加载，不泄漏裸 max() 异常
        payload = {
            "schema_version": 1,
            "status": "empty_input",
            "lines": 0,
            "message": "未找到任何完整语义单元，TTS 未启动（空 SRT/units）",
        }
        _write_json(decisions_path, payload)
        print("ERROR: 未找到任何完整语义单元，TTS 未启动（空 SRT/units）",
              file=sys.stderr, flush=True)
        return 2

    assign_unit_ids(units)
    cues = parse_srt_cues(args.source_srt) if args.source_srt else []
    english = collect_english(units, cues)
    for unit, text_en in zip(units, english):
        unit["text_en"] = text_en
    if not cues:
        print("警告：未提供 --source-srt，manifest 的 text_en 为空", flush=True)

    # 单元内停顿（Lead 方案 a）只在有源 cue 信息时生效：目标停顿落在源 cue 边界。
    # 没有 --source-srt（例如 --srt 每 cue 一单元）时无单元内间隙 → 行为不变。
    intra_policy = intra_pause_policy_from_config(cfg) if cues else None
    if intra_policy is not None:
        attach_intra_pauses(units, cues, intra_policy)
        intra_total = sum(len(u.get("intra_pauses") or []) for u in units)
        print(f"单元内停顿：{intra_total} 个源 cue 边界，"
              f"clamp(源间隙×{intra_policy['ratio']:.2f}, "
              f"{intra_policy['min_seconds']:.2f}s, "
              f"{intra_policy['max_seconds']:.2f}s)", flush=True)
    else:
        print("单元内停顿：未提供 --source-srt，沿用旧 collapse（行为不变）", flush=True)

    source_vad = None
    if args.vad_intervals:
        source_vad = load_source_vad(args.vad_intervals)
    else:
        print("警告：未提供 --vad-intervals，vad_intervals.json 只含自然侧区间", flush=True)

    print(f"Loaded {len(units)} complete units "
          f"(source cues={len(cues)}, source SRT={args.source_srt or '-'})", flush=True)

    prompt_wav, prompt_text = _resolve_voice(args)
    use_zero_shot = prompt_text is not None
    print(f"Voice mode: {'zero-shot clone' if use_zero_shot else 'instruct'} -> {prompt_wav}",
          flush=True)

    synth_kwargs = {
        "prompt_text": prompt_text,
        "prompt_wav": prompt_wav,
        "use_zero_shot": use_zero_shot,
        "instruct": args.instruct,
        # 有单元内停顿策略时，内部静音原样保留交由 apply_intra_pauses 处理
        "collapse_pauses": intra_policy is None,
    }

    holder = {}
    result = None
    try:
        holder["model"] = _load_model(args.model_dir)
        model = holder["model"]
        sr = model.sample_rate
        result = run_natural_units(
            model,
            units,
            sr,
            synth_kwargs=synth_kwargs,
            peak_fix_threshold=peak_threshold,
            peak_fix_retries=peak_retries,
            pause_seconds=args.pause,
            pause_policy=pause_policy,
            intra_policy=intra_policy,
            splice_policy=splice_policy,
            min_unit_seconds=min_unit_seconds,
            clips_dir=args.clips_dir,
            fresh_clips=args.fresh_clips,
            model_fp16=MODEL_FP16,
        )
    finally:
        # DESIGN §4 / F-01 / I-08：正常与异常路径都显式卸载并清缓存
        model = None
        stats = release_tts_model(holder)
        print(
            "TTS 模型已卸载（allocated {} -> {}，reserved {} -> {}）".format(
                stats.get("allocated_before", 0), stats.get("allocated_after", 0),
                stats.get("reserved_before", 0), stats.get("reserved_after", 0)),
            flush=True)

    output = result["output"]
    peak_before_norm = peak_of(output)
    output, gain = normalize_peak(output, peak_target)
    duration = output.numel() / sr

    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    torchaudio.save(args.output, output.unsqueeze(0), sr)

    write_natural_srt(natural_srt_path, result["units"])

    manifest = {
        "schema_version": 1,
        "audio": os.path.abspath(args.output),
        "srt": os.path.abspath(natural_srt_path),
        "sample_rate": sr,
        "unit_count": len(result["units"]),
        "natural_duration": round(duration, 3),
        "unit_min_duration_seconds": min_unit_seconds,
        "source_start": result["units"][0]["source_start"],
        "source_end": max(u["source_end"] for u in result["units"]),
        "units_input": units_input,
        "source_srt": os.path.abspath(args.source_srt) if args.source_srt else None,
        "units": result["units"],
    }
    _write_json(manifest_path, manifest)

    vad_payload = build_vad_intervals(
        [{"start": u["natural_start"], "end": u["natural_end"]} for u in result["units"]],
        duration, sr, args.output, source_vad=source_vad)
    _write_json(vad_json_path, vad_payload)

    decisions = {
        "schema_version": 1,
        "status": "ok",
        "mode": "units",
        "units_input": units_input,
        "source_srt": os.path.abspath(args.source_srt) if args.source_srt else None,
        "output": os.path.abspath(args.output),
        "natural_srt": os.path.abspath(natural_srt_path),
        "manifest": os.path.abspath(manifest_path),
        "vad_intervals": os.path.abspath(vad_json_path),
        "sample_rate": sr,
        "unit_pause_mode": "fixed" if args.pause is not None else "source_gap_ratio",
        "unit_pause_seconds": None if args.pause is None else float(args.pause),
        "unit_pause_policy": pause_policy,
        "unit_pauses": result["pauses"],
        "intra_pause_mode": "source_cue_floor" if intra_policy else "legacy_collapse",
        "intra_pause_policy": intra_policy,
        "audio_splice_policy": splice_policy,
        "intra_pauses": result.get("intra", []),
        "unit_min_duration": {
            "source": "stage3_compress.subtitle_gate.min_duration_seconds",
            "seconds": min_unit_seconds,
            "padded_units": sum(
                1 for u in result["units"] if u["padded_tail_seconds"] > 0),
            "padded_seconds": round(
                sum(u["padded_tail_seconds"] for u in result["units"]), 3),
        },
        "config": {
            "peak_fix_threshold": peak_threshold,
            "peak_target": peak_target,
            "peak_fix_retries": peak_retries,
        },
        "peaks": {
            "before_normalize": round(peak_before_norm, 4),
            "after_normalize": round(peak_of(output), 4),
            "gain": round(gain, 4),
            "gain_db": round(20 * math.log10(gain), 2) if gain > 0 else None,
        },
        "summary": {
            "units": len(result["units"]),
            "peak_fix_attempts": sum(u["peak_fix_attempts"] for u in result["units"]),
            "natural_duration": round(duration, 3),
            "intra_pause_boundaries": sum(
                len(u.get("intra_pauses") or []) for u in units),
            "intra_pause_added_seconds": round(
                sum(u["intra_pause_added_seconds"] for u in result["units"]), 3),
            "intra_pause_actions": _count_actions(result.get("intra", [])),
        },
        "units": [
            {k: v for k, v in u.items() if k != "peak_trace"} for u in result["units"]
        ],
        "peak_trace": {u["unit_id"]: u["peak_trace"] for u in result["units"]},
    }
    _write_json(decisions_path, decisions)

    print(f"Saved {args.output} ({duration:.2f}s natural)", flush=True)
    print(f"Saved natural SRT {natural_srt_path}", flush=True)
    print(f"Saved unit manifest {manifest_path}", flush=True)
    print(f"Saved VAD intervals {vad_json_path}", flush=True)
    print(f"Saved decisions {decisions_path}", flush=True)
    print(f"Peak: {peak_before_norm:.3f} -> {peak_of(output):.3f} (target {peak_target})",
          flush=True)
    return 0


def _count_actions(intra_records) -> dict:
    """统计单元内停顿动作分布（审计用）。"""
    counts = {}
    for record in intra_records or []:
        for boundary in record.get("boundaries") or []:
            action = boundary.get("action", "unknown")
            counts[action] = counts.get(action, 0) + 1
    return counts


def _write_json(path, payload) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


if __name__ == "__main__":
    sys.exit(main())