"""Stage 4: Render —— 压缩时间轴 mux + 双语字幕烧录（SPEC §6 / DESIGN §6）。

唯一职责（T-011 重开后契约）：
  输入：T-012 产物 —— 无声压缩片 + 最终 WAV + 最终时间轴双语 SRT + 连续压缩图
  输出：英上中下双语字幕已烙进画面的成片 mp4 + 抽帧检查图 + 审计 json

契约要点（DESIGN §6，硬要求）：
  - 仅 mux + 烧录：不变速、不裁切、不补停顿、不静音补足；时间轴由 Compress 独占。
  - subtitles 滤镜直接画进像素（英文在上、中文在下）；不使用 mov_text 内封。
  - 视频：libx264 CRF20 / preset medium；保持压缩片（= 源）分辨率与帧率（不加 -s / -r）。
  - 音频：AAC 48kHz / 192kbps；final.wav（24kHz，上游未重采样）在此重采样到 48kHz。
  - 禁止 apad、禁止 -shortest、禁止截断音频。
  - 新时长不变量：成片视频 / 成片音频 / 容器 三时长与最终 WAV、压缩图终点
    两两差 ≤ max_duration_delta_frames 个输出帧；不再比较源时长（成片故意比源短）。
  - 校验失败受控报错并丢弃成片；不删除最终 WAV / bilingual SRT / 压缩图（审计产物）。

参数唯一来源：pipeline/config.yaml 的 stage4_render 段（F-05）。缺键即明确失败，
不在代码里重复硬编码。

Usage:
  python pipeline/stage4_render.py \
      --video   workspace/smoke30/compress_work/compressed_silent.mp4 \
      --audio   workspace/smoke30/compress_work/final.wav \
      --srt     workspace/smoke30/compress_work/bilingual.srt \
      --compress-map workspace/smoke30/compress_work/compress_map.json \
      --out     workspace/smoke30/output/smoke30_dubbed.mp4 \
      --work-dir workspace/smoke30/output/render_work
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_CONFIG = os.path.join(ROOT, "pipeline", "config.yaml")

TIME_RE = re.compile(
    r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})"
)
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]")


def _find(bin_name, fallback):
    return shutil.which(bin_name) or fallback


FFMPEG = _find("ffmpeg", r"D:\ffmpeg-8.0.1-essentials_build\bin\ffmpeg.exe")
FFPROBE = _find("ffprobe", r"D:\ffmpeg-8.0.1-essentials_build\bin\ffprobe.exe")

# stage4_render 段必须给出的键（缺失即失败，不做默认值兜底）
RENDER_KEYS = (
    "subtitle_mode",
    "video_codec",
    "crf",
    "preset",
    "audio_codec",
    "audio_sample_rate",
    "audio_bitrate",
    "max_duration_delta_frames",
    "font_name",
    "font_size",
    "margin_v",
)

# 重开后禁止出现在 render 命令里的旧形态（apad / -shortest / 截断 / 改分辨率帧率）
FORBIDDEN_CMD_TOKENS = ("-shortest", "-s", "-r", "-t", "-af", "apad")


class RenderError(RuntimeError):
    """Render 阶段的受控失败（带审计信息，不吞掉原始 stderr）。"""


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------


def load_render_config(path=None) -> dict:
    """读取并校验 stage4_render 段；缺键或形态不对直接失败（F-05）。"""
    import yaml

    cfg_path = path or DEFAULT_CONFIG
    with open(cfg_path, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    section = cfg.get("stage4_render")
    if not isinstance(section, dict):
        raise RenderError(f"{cfg_path} 缺少 stage4_render 段")
    return validate_render_config(section)


def validate_render_config(section: dict) -> dict:
    missing = [k for k in RENDER_KEYS if k not in section]
    if missing:
        raise RenderError(
            "stage4_render 缺键 {}（F-05：pipeline/config.yaml 是数值唯一来源）".format(missing))
    mode = str(section["subtitle_mode"]).strip().lower()
    if mode != "burn_in":
        raise RenderError(
            f"stage4_render.subtitle_mode 必须是 burn_in（当前 {section['subtitle_mode']!r}）；"
            "SPEC §6 要求 subtitles 滤镜直接烧录")
    cfg = dict(section)
    for key in ("crf", "audio_sample_rate", "max_duration_delta_frames"):
        cfg[key] = int(section[key])
    for key in ("font_size", "margin_v"):
        cfg[key] = int(section[key])
    cfg["audio_bitrate"] = str(section["audio_bitrate"])
    if int(cfg["max_duration_delta_frames"]) < 1:
        raise RenderError("stage4_render.max_duration_delta_frames 必须 >= 1（输出帧）")
    for key in ("font_name",):
        if any(ch in str(section[key]) for ch in "',;"):
            raise RenderError(f"stage4_render.{key} 含滤镜分隔符，无法安全拼进 subtitles 滤镜")
    return cfg


# ---------------------------------------------------------------------------
# SRT 解析 / 双语烧录字幕
# ---------------------------------------------------------------------------


def _cjk_ratio(text: str) -> float:
    text = text.strip()
    if not text:
        return 0.0
    return len(CJK_RE.findall(text)) / len(text)


def parse_srt(path) -> list:
    """解析 SRT：每条给出 start/end 与按语言分组的 en/zh 文本。

    中文行判定用 CJK 字符占比（含 "YouTube" 之类英文词的中文行仍算中文）；
    其余行算英文。T-012 的 bilingual.srt 就是"英上中下"结构。
    """
    with open(path, "r", encoding="utf-8-sig") as f:
        content = f.read()
    entries = []
    for block in re.split(r"\r?\n\r?\n", content.strip()):
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if len(lines) < 2:
            continue
        tc_index = None
        match = None
        for i in range(min(2, len(lines))):
            match = TIME_RE.search(lines[i])
            if match:
                tc_index = i
                break
        if not match:
            continue
        start = parse_ts(*match.groups()[:4])
        end = parse_ts(*match.groups()[4:])
        body = [ln for ln in lines[tc_index + 1:] if ln]
        if not body:
            continue
        zh_lines = [ln for ln in body if _cjk_ratio(ln) >= 0.2]
        en_lines = [ln for ln in body if _cjk_ratio(ln) < 0.2]
        entries.append({
            "start": start,
            "end": end,
            "en": "\n".join(en_lines),
            "zh": "\n".join(zh_lines),
            "body": body,
        })
    return entries


def parse_ts(hh, mm, ss, ms) -> float:
    return int(hh) * 3600 + int(mm) * 60 + int(ss) + int(ms) / 1000.0


def fmt_ts(t: float) -> str:
    total_ms = int(round(float(t) * 1000))
    h, rem = divmod(total_ms, 3600000)
    m, rem = divmod(rem, 60000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_bilingual_srt(path, entries) -> dict:
    """写烧录用双语 SRT：条目内英文行在前、中文行在后（英文在上、中文在下）。

    文本与时间码逐条来自 T-012 的 bilingual.srt；此处只做"英上中下"的行序规范化，
    不改写文本、不改时间轴（时间轴由 Compress 独占）。
    """
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    lines = []
    stats = {"entries": 0, "reordered": 0, "missing_en": 0, "missing_zh": 0}
    for i, e in enumerate(entries, 1):
        en_lines = [ln for ln in e.get("body", []) if _cjk_ratio(ln) < 0.2]
        zh_lines = [ln for ln in e.get("body", []) if _cjk_ratio(ln) >= 0.2]
        if not en_lines:
            stats["missing_en"] += 1
        if not zh_lines:
            stats["missing_zh"] += 1
        if e.get("body") and e["body"] != en_lines + zh_lines:
            stats["reordered"] += 1
        lines.append(str(i))
        lines.append(f"{fmt_ts(e['start'])} --> {fmt_ts(e['end'])}")
        lines.extend(en_lines)
        lines.extend(zh_lines)
        lines.append("")
        stats["entries"] += 1
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    os.replace(tmp, path)
    return stats


def srt_entries_equivalent(a_entries, b_entries) -> dict:
    """逐条比对两份 SRT 的时间码与文本行多重集（行序由 Render 规范化为英上中下）。"""
    detail = {
        "a_count": len(a_entries),
        "b_count": len(b_entries),
        "timecode_mismatch": [],
        "text_mismatch": [],
    }
    if len(a_entries) != len(b_entries):
        detail["ok"] = False
        return detail
    for i, (a, b) in enumerate(zip(a_entries, b_entries)):
        if abs(a["start"] - b["start"]) > 1e-3 or abs(a["end"] - b["end"]) > 1e-3:
            detail["timecode_mismatch"].append(i + 1)
        if sorted(a.get("body", [])) != sorted(b.get("body", [])):
            detail["text_mismatch"].append(i + 1)
    detail["ok"] = not detail["timecode_mismatch"] and not detail["text_mismatch"]
    return detail


# ---------------------------------------------------------------------------
# 连续压缩图（T-012 输入接口）
# ---------------------------------------------------------------------------


def load_compress_map(path) -> dict:
    """读取连续压缩图，取最终时间轴终点与输出帧长（新时长不变量的基准）。"""
    if not path or not os.path.exists(path):
        raise RenderError(
            f"连续压缩图不存在：{path}（T-011 只消费 T-012 的 compress_map.json，"
            "不接受源视频时长作为时间轴基准）")
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    map_block = data.get("map") or {}
    durations = data.get("durations") or {}
    map_end = _to_float(durations.get("map_end"))
    if map_end is None:
        map_end = _to_float(map_block.get("total_output_duration"))
    frame_seconds = _to_float(durations.get("output_frame_seconds"))
    source = data.get("source") or {}
    fps = _to_float(source.get("fps"))
    if fps is None and frame_seconds:
        fps = 1.0 / frame_seconds
    if frame_seconds is None and fps:
        frame_seconds = 1.0 / fps
    if not map_end or not frame_seconds:
        raise RenderError(
            f"连续压缩图缺少终点或输出帧长（durations.map_end / output_frame_seconds）：{path}")
    outputs = data.get("outputs") or {}
    return {
        "path": os.path.abspath(path),
        "map_end": map_end,
        "output_frame_seconds": frame_seconds,
        "fps": fps,
        # 只记录 T-012 产物指针，供审计回溯；Render 不读其中的源时长做任何比较
        "silent_video": outputs.get("silent_video"),
        "final_wav": outputs.get("final_wav"),
        "bilingual_srt": outputs.get("bilingual_srt"),
    }


# ---------------------------------------------------------------------------
# ffprobe / 时长
# ---------------------------------------------------------------------------


def _to_float(value, default=None):
    try:
        f = float(value)
    except (TypeError, ValueError):
        return default
    if f != f or f <= 0:  # NaN / 0 / 负值都不是有效时长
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
        raise RenderError(f"媒体文件不存在：{path}")
    cmd = [
        FFPROBE, "-v", "error", "-show_entries",
        "format=duration:stream=index,codec_type,codec_name,width,height,"
        "r_frame_rate,avg_frame_rate,duration,sample_rate,channels,bit_rate",
        "-of", "json", path,
    ]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0:
        raise RenderError(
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
        } if v else None,
        "audio": {
            "codec": a.get("codec_name"),
            "sample_rate": _to_float(a.get("sample_rate")),
            "channels": a.get("channels"),
            "bit_rate": _to_float(a.get("bit_rate")),
            "duration": _to_float(a.get("duration")),
        } if a else None,
    }


def frame_limit(map_info, max_frames) -> float:
    return float(map_info["output_frame_seconds"]) * int(max_frames)


def check_input_timelines(compressed_probe, wav_probe, map_info, max_frames) -> dict:
    """编码前的输入一致性：压缩片 / 最终 WAV 必须已经落在压缩图终点 ±1 输出帧。

    不满足说明上游时间轴已坏，Render 无法在不截断、不变速的前提下补出成片。
    """
    limit = frame_limit(map_info, max_frames)
    map_end = map_info["map_end"]
    silent = (compressed_probe.get("video") or {}).get("duration") \
        or compressed_probe.get("format_duration")
    wav = wav_probe.get("format_duration")
    if not silent or not wav:
        raise RenderError("ffprobe 未能给出压缩片或最终 WAV 时长，无法进入 mux")
    checks = []
    for name, value in (("compressed_silent_vs_map_end", silent),
                        ("final_wav_vs_map_end", wav)):
        delta = abs(value - map_end)
        checks.append({
            "check": name,
            "a": round(value, 6),
            "b": round(map_end, 6),
            "delta": round(delta, 6),
            "limit": round(limit, 6),
            "ok": delta <= limit + 1e-6,
        })
    return {
        "compressed_silent_duration": round(silent, 6),
        "final_wav_duration": round(wav, 6),
        "compress_map_end": round(map_end, 6),
        "limit_seconds": round(limit, 6),
        "checks": checks,
        "source_duration_compared": False,
        "ok": all(c["ok"] for c in checks),
    }


def check_duration_contract(wav_probe, out_probe, compressed_probe, map_info, cfg) -> dict:
    """新时长不变量（DESIGN §6）：成片视频 / 成片音频 / 容器 / 最终 WAV / 压缩图终点
    两两差 ≤ max_duration_delta_frames 个输出帧；不再比较源时长。
    """
    limit = frame_limit(map_info, cfg["max_duration_delta_frames"])
    out_v = (out_probe.get("video") or {}).get("duration")
    out_a = (out_probe.get("audio") or {}).get("duration")
    out_f = out_probe.get("format_duration")
    wav_dur = wav_probe.get("format_duration")
    missing = [n for n, v in (("output_video", out_v), ("output_audio", out_a),
                              ("container", out_f), ("final_wav", wav_dur)) if not v]
    if missing:
        raise RenderError(
            f"ffprobe 未能给出完整时长（{missing}），无法做新时长不变量校验")

    values = {
        "final_wav": wav_dur,
        "compress_map_end": map_info["map_end"],
        "output_video": out_v,
        "output_audio": out_a,
        "container": out_f,
    }
    names = list(values)
    checks = []
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            delta = abs(values[a] - values[b])
            checks.append({
                "check": f"{a}_vs_{b}",
                "a": round(values[a], 6),
                "b": round(values[b], 6),
                "delta": round(delta, 6),
                "limit": round(limit, 6),
                "ok": delta <= limit + 1e-6,
            })

    comp_v = compressed_probe.get("video") or {}
    out_vid = out_probe.get("video") or {}
    out_aud = out_probe.get("audio") or {}
    in_aud = wav_probe.get("audio") or {}
    format_checks = []

    def addf(name, expected, actual, ok):
        format_checks.append({"check": name, "expected": expected,
                              "actual": actual, "ok": bool(ok)})

    addf("resolution_preserved",
         [comp_v.get("width"), comp_v.get("height")],
         [out_vid.get("width"), out_vid.get("height")],
         (comp_v.get("width"), comp_v.get("height"))
         == (out_vid.get("width"), out_vid.get("height")))
    addf("frame_rate_preserved", comp_v.get("fps"), out_vid.get("fps"),
         bool(comp_v.get("fps") and out_vid.get("fps")
              and abs(comp_v["fps"] - out_vid["fps"]) <= 1e-3))
    addf("audio_codec", cfg["audio_codec"], out_aud.get("codec"),
         out_aud.get("codec") == cfg["audio_codec"])
    addf("audio_sample_rate", cfg["audio_sample_rate"], out_aud.get("sample_rate"),
         out_aud.get("sample_rate") == float(cfg["audio_sample_rate"]))
    addf("channels_preserved", in_aud.get("channels"), out_aud.get("channels"),
         in_aud.get("channels") == out_aud.get("channels"))

    return {
        "fps": round(float(map_info["fps"]), 3) if map_info.get("fps") else None,
        "output_frame_seconds": round(float(map_info["output_frame_seconds"]), 6),
        "max_frames": int(cfg["max_duration_delta_frames"]),
        "limit_seconds": round(limit, 6),
        "compress_map_end": round(map_info["map_end"], 6),
        "final_wav_duration": round(wav_dur, 6),
        "compressed_silent_duration": round(
            (compressed_probe.get("video") or {}).get("duration")
            or compressed_probe.get("format_duration") or 0.0, 6),
        "output_durations": {
            "video": round(out_v, 6),
            "audio": round(out_a, 6),
            "container": round(out_f, 6),
        },
        "checks": checks,
        "format_checks": format_checks,
        "source_duration_compared": False,
        "audio_upsampled": bool(in_aud.get("sample_rate") and out_aud.get("sample_rate")
                                and out_aud["sample_rate"] != in_aud["sample_rate"]),
        "ok": all(c["ok"] for c in checks) and all(c["ok"] for c in format_checks),
    }


# ---------------------------------------------------------------------------
# FFmpeg 命令
# ---------------------------------------------------------------------------


def _ass_style(cfg) -> str:
    return (
        f"FontName={cfg['font_name']},FontSize={cfg['font_size']},"
        "PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,"
        f"BorderStyle=1,Outline=2,Shadow=0,MarginV={cfg['margin_v']},Alignment=2"
    )


def build_ffmpeg_cmd(video, audio, srt_name, out, cfg) -> list:
    """构造 mux + 烧录命令（纯函数，便于审计与测试）。

    - 视频只过 subtitles 滤镜，不加 -s / -r：压缩片分辨率与帧率原样保留；
    - 音频原样映射，用 -ar 把 final.wav（24kHz）重采样到 48kHz；
    - 无 apad / 无 -shortest / 无 -t：既不补静音也不截断；
    - 只映射烧录后的视频与最终 WAV 音频，压缩片本来无声。
    """
    style = _ass_style(cfg)
    video_filter = f"[0:v]subtitles={srt_name}:force_style='{style}'[v]"
    # 滤镜里只出现 SRT 的文件名（调用方 cwd=work_dir），避免 Windows 盘符/空格
    # 在 filtergraph 里的转义问题；普通输入输出统一用绝对路径。
    cmd = [
        FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
        "-i", os.path.abspath(video),
        "-i", os.path.abspath(audio),
        "-filter_complex", video_filter,
        "-map", "[v]", "-map", "1:a:0",
        "-c:v", cfg["video_codec"],
        "-crf", str(cfg["crf"]),
        "-preset", cfg["preset"],
        "-c:a", cfg["audio_codec"],
        "-ar", str(cfg["audio_sample_rate"]),
        "-b:a", cfg["audio_bitrate"],
        os.path.abspath(out),
    ]
    _assert_no_legacy_flags(cmd, video_filter)
    return cmd


def _assert_no_legacy_flags(cmd, filtergraph) -> None:
    """防御性断言：命令里不得出现 apad / -shortest / 截断 / 改分辨率帧率。"""
    for token in FORBIDDEN_CMD_TOKENS:
        if token in cmd:
            raise RenderError(
                f"render 命令不允许 {token}（SPEC §6：仅 mux + 烧录，Compress 独占时间轴）")
    if "apad" in filtergraph or "atempo" in filtergraph or "setpts" in filtergraph:
        raise RenderError(
            "render 滤镜只允许 subtitles 烧录（禁止 apad/atempo/setpts 等时间轴改动）")


def _safe_srt_name(out_path) -> str:
    stem = os.path.splitext(os.path.basename(out_path))[0]
    return f"{SAFE_NAME_RE.sub('_', stem)}.burnin.srt"


# ---------------------------------------------------------------------------
# 抽帧验收
# ---------------------------------------------------------------------------


def _grab_gray(path, t, width, height):
    """抓一帧灰度图（rawvideo 直出，避免额外图像依赖）。"""
    cmd = [
        FFMPEG, "-v", "error", "-ss", f"{max(0.0, float(t)):.3f}", "-i", path,
        "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-",
    ]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0:
        raise RenderError(
            f"抽帧失败（{path}）：{proc.stderr.decode('utf-8', 'replace')[-800:]}")
    need = int(width) * int(height)
    if len(proc.stdout) < need:
        raise RenderError(
            f"抽帧数据不足（{path}）：{len(proc.stdout)} < {need} 字节")
    import numpy as np

    return np.frombuffer(proc.stdout[:need], dtype=np.uint8).reshape(int(height), int(width))


def _row_groups(mask, floor_ratio=0.02):
    """把"字幕像素"的行投影切成文本行组（上→下），用于确认多行结构。

    阈值按行投影峰值自适应（峰值的 40%），否则相邻文本行的描边会把整块字幕
    连成一组，无法区分"英文块在上、中文块在下"的多行结构。
    """
    rows = mask.sum(axis=1) / float(mask.shape[1])
    min_ratio = max(floor_ratio, 0.4 * float(rows.max() if rows.size else 0.0))
    groups = []
    start = None
    for i, ratio in enumerate(rows):
        if ratio >= min_ratio and start is None:
            start = i
        elif ratio < min_ratio and start is not None:
            groups.append((start, i - 1))
            start = None
    if start is not None:
        groups.append((start, len(rows) - 1))
    return groups


def check_frame(out_video, base_video, entries, check_frame_path, out_probe) -> dict:
    """抽帧 + 烧录可见性校验：与同一时刻的无声压缩片对比，
    字幕像素应出现在画面下方区域（英文块在上、中文块在下）。
    """
    dual = [e for e in entries if e["en"] and e["zh"]]
    pool = dual or [e for e in entries if e["zh"]] or entries
    if not pool:
        raise RenderError("没有可抽帧的字幕条目")
    target = max(pool, key=lambda e: e["end"] - e["start"])
    t = (target["start"] + target["end"]) / 2.0

    width = int(out_probe["video"]["width"])
    height = int(out_probe["video"]["height"])
    os.makedirs(os.path.dirname(os.path.abspath(check_frame_path)), exist_ok=True)
    cmd = [
        FFMPEG, "-v", "error", "-y", "-ss", f"{t:.3f}", "-i", out_video,
        "-frames:v", "1", check_frame_path,
    ]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0:
        raise RenderError(
            f"抽帧图生成失败：{proc.stderr.decode('utf-8', 'replace')[-800:]}")

    out_gray = _grab_gray(out_video, t, width, height)
    base_gray = _grab_gray(base_video, t, width, height)
    band_top = int(height * 0.62)
    diff = (out_gray[band_top:].astype("int16") - base_gray[band_top:].astype("int16"))
    mask = abs(diff) > 40
    changed_ratio = float(mask.mean()) if mask.size else 0.0
    groups = _row_groups(mask)
    expected_rows = 2 if (target["en"] and target["zh"]) else 1
    visible = bool(mask.size) and changed_ratio >= 0.002 and len(groups) >= expected_rows
    return {
        "check_frame": os.path.abspath(check_frame_path),
        "timestamp": round(t, 3),
        "entry": {"start": round(target["start"], 3), "end": round(target["end"], 3),
                  "en": target["en"], "zh": target["zh"]},
        "subtitle_band_rows": [band_top, height - 1],
        "expected_text_rows": expected_rows,
        "changed_pixel_ratio": round(changed_ratio, 6),
        "text_row_groups": [[int(a), int(b)] for a, b in groups],
        "line_groups": len(groups),
        "dual_lines_visible": len(groups) >= expected_rows,
        "burn_in_visible": visible,
    }


# ---------------------------------------------------------------------------
# Render 主流程
# ---------------------------------------------------------------------------


def _resolve_compress_map(compress_map, audio, srt) -> str:
    """压缩图默认取最终 WAV 同目录的 compress_map.json（T-012 落盘约定）。"""
    if compress_map:
        return compress_map
    for base in (audio, srt):
        if base:
            candidate = os.path.join(os.path.dirname(os.path.abspath(base)),
                                     "compress_map.json")
            if os.path.exists(candidate):
                return candidate
    return os.path.join(os.path.dirname(os.path.abspath(audio or srt or ".")),
                        "compress_map.json")


def render_video(video, audio, srt, out, compress_map=None, work_dir=None,
                 config=None, check_frame_path=None) -> dict:
    """无声压缩片 + 最终 WAV + 最终时间轴双语 SRT + 压缩图 -> 烧录成片（含校验与审计）。

    `video` 是 T-012 的 compressed_silent.mp4：Render 不再读源视频，也不做任何时间轴改动。
    """
    for label, path in (("video", video), ("audio", audio), ("srt", srt)):
        if not path or not os.path.exists(path):
            raise RenderError(f"--{label} 不存在：{path}")

    cfg = validate_render_config(config) if isinstance(config, dict) else load_render_config(config)
    map_path = _resolve_compress_map(compress_map, audio, srt)
    map_info = load_compress_map(map_path)

    out = os.path.abspath(out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    work_dir = os.path.abspath(work_dir or os.path.dirname(out))
    os.makedirs(work_dir, exist_ok=True)
    tmp_out = out + ".tmp.mp4"
    audit_path = os.path.join(work_dir, "render.audit.json")

    compressed_probe = probe_media(video)
    if not compressed_probe.get("video"):
        raise RenderError(f"无声压缩片没有视频流：{video}")
    wav_probe = probe_media(audio)
    if not wav_probe.get("audio"):
        raise RenderError(f"最终 WAV 没有音频流：{audio}")

    entries = parse_srt(srt)
    if not entries:
        raise RenderError(f"bilingual SRT 没有可解析的字幕条目：{srt}")
    dual = [e for e in entries if e["en"] and e["zh"]]
    if not dual:
        raise RenderError(
            "bilingual SRT 没有同时含英文行与中文行的条目，无法烧录英上中下字幕")

    inputs = {
        "compressed_silent": os.path.abspath(video),
        "final_wav": os.path.abspath(audio),
        "bilingual_srt": os.path.abspath(srt),
        "compress_map": map_path,
    }

    pre = check_input_timelines(
        compressed_probe, wav_probe, map_info, cfg["max_duration_delta_frames"])
    if not pre["ok"]:
        _write_json(audit_path, {
            "schema_version": 1,
            "status": "input_duration_mismatch",
            "stage": "render",
            "ok": False,
            "inputs": inputs,
            "input_checks": pre,
        })
        raise RenderError(
            "输入时间轴与压缩图终点不一致（成片未生成；WAV/SRT/压缩图保留）："
            + json.dumps(pre["checks"], ensure_ascii=False))

    srt_name = _safe_srt_name(out)
    burnin_srt = os.path.join(work_dir, srt_name)
    srt_stats = write_bilingual_srt(burnin_srt, entries)

    cmd = build_ffmpeg_cmd(video, audio, srt_name, tmp_out, cfg)
    proc = subprocess.run(cmd, cwd=work_dir, capture_output=True)
    if proc.returncode != 0:
        # 失败不删 WAV / bilingual SRT / 压缩图（DESIGN §6 审计产物）；
        # 半成品成片不算产物，直接清掉。
        stderr_tail = proc.stderr.decode("utf-8", "replace")[-3000:]
        if os.path.exists(tmp_out):
            os.remove(tmp_out)
        _write_json(audit_path, {
            "schema_version": 1,
            "status": "ffmpeg_failed",
            "stage": "render",
            "inputs": inputs,
            "burnin_srt": burnin_srt,
            "command": cmd,
            "stderr": stderr_tail,
        })
        raise RenderError(
            "ffmpeg 烧录失败：\n" + stderr_tail + f"\n命令：{cmd}")

    out_probe = probe_media(tmp_out)
    durations = check_duration_contract(
        wav_probe, out_probe, compressed_probe, map_info, cfg)
    burnin_check = srt_entries_equivalent(parse_srt(burnin_srt), entries)
    ok = durations["ok"] and burnin_check["ok"]
    if not ok:
        os.remove(tmp_out)
        _write_json(audit_path, {
            "schema_version": 1,
            "status": "duration_check_failed" if not durations["ok"]
            else "burnin_srt_mismatch",
            "stage": "render",
            "ok": False,
            "inputs": inputs,
            "burnin_srt": burnin_srt,
            "command": cmd,
            "durations": durations,
            "burnin_srt_check": burnin_check,
        })
        raise RenderError(
            ("新时长不变量未通过（成片已丢弃，WAV/SRT/压缩图审计产物保留）："
             + json.dumps(durations["checks"], ensure_ascii=False))
            if not durations["ok"] else
            ("烧录 SRT 与 bilingual.srt 不一致（成片已丢弃）："
             + json.dumps(burnin_check, ensure_ascii=False)))
    os.replace(tmp_out, out)
    out_probe = probe_media(out)

    if check_frame_path is None:
        check_frame_path = os.path.join(
            work_dir, os.path.splitext(os.path.basename(out))[0] + "_subtitle_check.png")
    frame = check_frame(out, video, entries, check_frame_path, out_probe)

    audit = {
        "schema_version": 1,
        "status": "ok" if frame["burn_in_visible"] else "frame_check_failed",
        "ok": bool(frame["burn_in_visible"]),
        "stage": "render",
        "timeline_owner": "compress",
        "inputs": inputs,
        "output": out,
        "burnin_srt": burnin_srt,
        "burnin_srt_stats": srt_stats,
        "burnin_srt_check": burnin_check,
        "config": {
            "subtitle_mode": cfg["subtitle_mode"],
            "video_codec": cfg["video_codec"],
            "crf": cfg["crf"],
            "preset": cfg["preset"],
            "audio_codec": cfg["audio_codec"],
            "audio_sample_rate": cfg["audio_sample_rate"],
            "audio_bitrate": cfg["audio_bitrate"],
            "max_duration_delta_frames": cfg["max_duration_delta_frames"],
        },
        "command": cmd,
        "video": {
            "width": out_probe["video"]["width"],
            "height": out_probe["video"]["height"],
            "fps": out_probe["video"]["fps"],
            "compressed_width": compressed_probe["video"]["width"],
            "compressed_height": compressed_probe["video"]["height"],
            "compressed_fps": compressed_probe["video"]["fps"],
        },
        "audio": out_probe["audio"],
        "input_checks": pre,
        "durations": durations,
        "entries": len(entries),
        "legacy_absent": {
            "apad": True,
            "shortest": True,
            "source_duration_compare": True,
            "mov_text": True,
        },
        "frame_check": frame,
    }
    _write_json(audit_path, audit)

    if not frame["burn_in_visible"]:
        raise RenderError(f"抽帧未见烧录字幕，见检查图 {frame['check_frame']} 与审计 {work_dir}")
    return audit


def _write_json(path, payload) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Stage4 Render：压缩时间轴 mux + 双语字幕烧录（英上中下）+ 新时长不变量与抽帧校验")
    ap.add_argument("--video", required=True, help="T-012 无声压缩片 compressed_silent.mp4")
    ap.add_argument("--audio", required=True, help="T-012 最终主音频 final.wav（24kHz）")
    ap.add_argument("--srt", required=True, help="T-012 最终时间轴双语 SRT（英上中下）")
    ap.add_argument("--compress-map", default=None,
                    help="T-012 连续压缩图（默认取 --audio 同目录 compress_map.json）")
    ap.add_argument("--out", required=True, help="输出成片 mp4")
    ap.add_argument("--work-dir", default=None, help="审计产物目录（默认输出目录）")
    ap.add_argument("--config", default=DEFAULT_CONFIG, help="pipeline/config.yaml")
    ap.add_argument("--check-frame", default=None, help="抽帧检查图路径")
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        audit = render_video(
            args.video, args.audio, args.srt, args.out,
            compress_map=args.compress_map, work_dir=args.work_dir,
            config=args.config, check_frame_path=args.check_frame,
        )
    except RenderError as exc:
        print(f"ERROR: {exc}", file=sys.stderr, flush=True)
        return 1

    d = audit["durations"]
    print(json.dumps({
        "status": audit["status"],
        "output": audit["output"],
        "burnin_srt": audit["burnin_srt"],
        "durations": {
            "compress_map_end": d["compress_map_end"],
            "final_wav": d["final_wav_duration"],
            "compressed_silent": d["compressed_silent_duration"],
            "output": d["output_durations"],
            "limit_seconds": d["limit_seconds"],
            "audio_upsampled": d["audio_upsampled"],
        },
        "video": audit["video"],
        "audio": audit["audio"],
        "frame_check": {
            "path": audit["frame_check"]["check_frame"],
            "timestamp": audit["frame_check"]["timestamp"],
            "burn_in_visible": audit["frame_check"]["burn_in_visible"],
            "line_groups": audit["frame_check"]["line_groups"],
            "text_row_groups": audit["frame_check"]["text_row_groups"],
            "changed_pixel_ratio": audit["frame_check"]["changed_pixel_ratio"],
        },
    }, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())