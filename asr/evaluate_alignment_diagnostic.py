import argparse
import json
import os
import re
from dataclasses import dataclass
from typing import List, Tuple, Dict, Any


@dataclass
class SubtitleLine:
    start: float
    end: float
    text: str


def _levenshtein(a: List[str], b: List[str]) -> int:
    m, n = len(a), len(b)
    dp = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(m + 1):
        dp[i][0] = i
    for j in range(n + 1):
        dp[0][j] = j
    for i in range(1, m + 1):
        for j in range(1, n + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            dp[i][j] = min(
                dp[i - 1][j] + 1,
                dp[i][j - 1] + 1,
                dp[i - 1][j - 1] + cost
            )
    return dp[m][n]


def parse_srt(content: str) -> List[SubtitleLine]:
    lines = content.splitlines()
    subs: List[SubtitleLine] = []
    idx = 0
    while idx < len(lines):
        line = lines[idx].strip()
        if not line.isdigit():
            idx += 1
            continue
        idx += 1
        if idx >= len(lines):
            break
        time_line = lines[idx].strip()
        idx += 1
        if "-->" not in time_line:
            continue

        def parse_ts(s: str) -> float:
            s = s.strip()
            hh, mm, ss_ms = s.split(":")
            ss, ms = ss_ms.split(",")
            return int(hh) * 3600 + int(mm) * 60 + int(ss) + int(ms) / 1000

        start_str, end_str = time_line.split("-->")
        t_start = parse_ts(start_str)
        t_end = parse_ts(end_str)
        text_parts = []
        while idx < len(lines) and lines[idx].strip() != "":
            text_parts.append(lines[idx].strip())
            idx += 1
        text = " ".join(text_parts)
        subs.append(SubtitleLine(start=t_start, end=t_end, text=text))
        idx += 1
    return subs


def load_srt(filepath: str) -> List[SubtitleLine]:
    with open(filepath, "r", encoding="utf-8") as f:
        return parse_srt(f.read())


def clip_subtitles(
    subs: List[SubtitleLine],
    clip_start: float,
    clip_duration: float
) -> Tuple[List[SubtitleLine], Dict[str, Any]]:
    window_end = clip_start + clip_duration
    orig_count = len(subs)
    kept = []
    for s in subs:
        if s.end <= clip_start or s.start >= window_end:
            continue
        new_s = max(s.start - clip_start, 0.0)
        new_e = min(s.end - clip_start, clip_duration)
        kept.append(SubtitleLine(start=new_s, end=new_e, text=s.text))
    stat = {
        "original_count": orig_count,
        "kept_count": len(kept),
        "dropped_count": orig_count - len(kept),
        "clip_start_sec": clip_start,
        "clip_duration_sec": clip_duration
    }
    return kept, stat


def load_alignment_words(json_path: str) -> List[Dict[str, Any]]:
    WORD_KEYS = ("word", "text", "token", "word_text", "surface")
    START_KEYS = (
        "global_start_time",
        "start",
        "start_time",
        "st",
        "begin",
    )
    END_KEYS = (
        "global_end_time",
        "end",
        "end_time",
        "et",
    )

    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    words_raw = data.get("words", [])
    out = []
    for w in words_raw:
        txt = None
        for k in WORD_KEYS:
            if k in w:
                txt = w[k]
                break
        s_val = None
        for k in START_KEYS:
            if k in w:
                s_val = float(w[k])
                break
        e_val = None
        for k in END_KEYS:
            if k in w:
                e_val = float(w[k])
                break
        if txt is None or s_val is None or e_val is None:
            continue
        out.append({"text": txt, "start": s_val, "end": e_val})
    return out


def stat_alignment_words(word_list: List[Dict[str, Any]]) -> Dict[str, Any]:
    total = len(word_list)
    normal = 0
    zero_dur = 0
    neg_dur = 0
    zero_word_counter: Dict[str, int] = {}
    for w in word_list:
        s = w["start"]
        e = w["end"]
        if e < s:
            neg_dur += 1
        elif abs(e - s) < 1e-9:
            zero_dur += 1
            wt = w["text"].lower().strip()
            zero_word_counter[wt] = zero_word_counter.get(wt, 0) + 1
        else:
            normal += 1
    zero_sorted = sorted(zero_word_counter.items(), key=lambda x: x[1], reverse=True)
    return {
        "total_words": total,
        "normal": normal,
        "zero_duration": zero_dur,
        "negative_duration": neg_dur,
        "normal_ratio": round(normal / total, 4) if total > 0 else 0.0,
        "zero_duration_ratio": round(zero_dur / total, 4) if total > 0 else 0.0,
        "zero_top_words": zero_sorted[:20]
    }


def load_asr_text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def normalize_english(text: str) -> List[str]:
    text = text.lower()
    text = text.replace("’", "'")
    tokens = re.findall(r"[a-z0-9]+(?:'[a-z0-9]+)*", text)
    return tokens


def calc_wer(hyp_text: str, ref_text: str) -> Dict[str, Any]:
    hyp_tokens = normalize_english(hyp_text)
    ref_tokens = normalize_english(ref_text)
    if not ref_tokens:
        return {"wer": None, "ref_words": 0, "hyp_words": len(hyp_tokens), "skipped": "ref empty"}
    edits = _levenshtein(hyp_tokens, ref_tokens)
    wer = round(edits / len(ref_tokens), 4)
    return {
        "wer": wer,
        "ref_words": len(ref_tokens),
        "hyp_words": len(hyp_tokens),
        "edit_errors": edits
    }


def merge_intervals(subs: List[SubtitleLine]) -> List[Tuple[float, float]]:
    intervals = sorted(
        (s.start, s.end)
        for s in subs
        if s.end > s.start
    )
    merged = []
    for start, end in intervals:
        if not merged or start > merged[-1][1]:
            merged.append([start, end])
        else:
            merged[-1][1] = max(merged[-1][1], end)
    return [(s, e) for s, e in merged]


def interval_subtract(
    source: List[Tuple[float, float]],
    subtract: List[Tuple[float, float]]
) -> List[Tuple[float, float]]:
    res = []
    i = j = 0
    src = [list(x) for x in source]

    while i < len(src):
        s_st, s_ed = src[i]

        # 跳过所有完全在 source 之前的 subtract 区间
        while j < len(subtract) and subtract[j][1] <= s_st:
            j += 1

        if j >= len(subtract):
            res.append((s_st, s_ed))
            i += 1
            continue

        sub_st, sub_ed = subtract[j]

        # subtract 在当前 source 之后，当前 source 完全未覆盖
        if sub_st > s_ed:
            res.append((s_st, s_ed))
            i += 1
            continue

        # 有重叠
        if s_st < sub_st:
            res.append((s_st, sub_st))

        if sub_ed < s_ed:
            src[i] = [sub_ed, s_ed]
            # 当前 subtract 已用完，处理下一个 subtract
            j += 1
        else:
            # subtract 完全覆盖当前 source
            i += 1

    return res


def map_missing_to_context(
    missing_intervals: List[Tuple[float, float]],
    ref_subs: List[SubtitleLine],
    gen_subs: List[SubtitleLine],
    alignment_words: List[Dict[str, Any]],
    margin: float = 2.0,
) -> List[Dict[str, Any]]:
    """为每个参考字幕未覆盖区间收集前后字幕和词级时间戳。"""
    out = []

    for m_st, m_ed in missing_intervals:
        context_start = max(0.0, m_st - margin)
        context_end = m_ed + margin

        def collect_subtitles(subs: List[SubtitleLine]) -> List[Dict[str, Any]]:
            return [
                {
                    "start": round(line.start, 3),
                    "end": round(line.end, 3),
                    "text": line.text,
                }
                for line in subs
                if line.end >= context_start and line.start <= context_end
            ]

        word_context = []
        for word in alignment_words:
            word_start = float(word["start"])
            word_end = float(word["end"])

            # 包含缺口前后 margin 秒内的词；零时长词也会被保留。
            if word_end < context_start or word_start > context_end:
                continue

            is_zero_duration = abs(word_end - word_start) < 1e-9
            overlaps_gap = (
                (word_end > m_st and word_start < m_ed)
                or (is_zero_duration and m_st <= word_start <= m_ed)
            )

            word_context.append({
                "start": round(word_start, 3),
                "end": round(word_end, 3),
                "duration": round(word_end - word_start, 3),
                "text": word["text"],
                "zero_duration": is_zero_duration,
                "overlaps_gap": overlaps_gap,
            })

        word_context.sort(key=lambda item: (item["start"], item["end"]))

        out.append({
            "missing_start": round(m_st, 3),
            "missing_end": round(m_ed, 3),
            "duration": round(m_ed - m_st, 3),
            "reference_context": collect_subtitles(ref_subs),
            "generated_context": collect_subtitles(gen_subs),
            "alignment_context": word_context,
        })

    return out


def eval_temporal_coverage(
    generated: List[SubtitleLine],
    reference: List[SubtitleLine],
    alignment_words: List[Dict[str, Any]] | None = None,
) -> Dict[str, Any]:
    gen_intervals = merge_intervals(generated)
    ref_intervals = merge_intervals(reference)

    gen_duration = sum(end - start for start, end in gen_intervals)
    ref_duration = sum(end - start for start, end in ref_intervals)

    intersection = 0.0
    i = j = 0
    while i < len(gen_intervals) and j < len(ref_intervals):
        gs, ge = gen_intervals[i]
        rs, re = ref_intervals[j]
        overlap_s = max(gs, rs)
        overlap_e = min(ge, re)
        intersection += max(0.0, overlap_e - overlap_s)
        if ge < re:
            i += 1
        else:
            j += 1

    union = gen_duration + ref_duration - intersection
    eps = 1e-9
    temporal_iou = round(intersection / union, 4) if union > eps else 0.0
    temporal_precision = round(intersection / gen_duration, 4) if gen_duration > eps else 0.0
    temporal_recall = round(intersection / ref_duration, 4) if ref_duration > eps else 0.0

    # 计算缺失区间
    missing = interval_subtract(ref_intervals, gen_intervals)
    missing_detail = map_missing_to_context(
        missing, reference, generated, alignment_words or []
    )

    return {
        "generated_covered_seconds": round(gen_duration, 3),
        "reference_covered_seconds": round(ref_duration, 3),
        "intersection_seconds": round(intersection, 3),
        "temporal_iou": temporal_iou,
        "temporal_precision": temporal_precision,
        "temporal_recall": temporal_recall,
        "missing_total_seconds": round(sum(x[1] - x[0] for x in missing), 3),
        "missing_segment_count": len(missing),
        "missing_segments": missing_detail
    }


def build_markdown(report: Dict[str, Any]) -> str:
    lines = []
    lines.append("# 字幕对齐评估报告")
    clip_info = report.get("clip_info", {})
    lines.append("## 切片窗口（参考字幕裁剪）")
    lines.append(
        f"- 切片起点：{clip_info.get('clip_start_sec',0.0)} s ｜ 窗口上限：{clip_info.get('clip_start_sec',0.0)+clip_info.get('clip_duration_sec',0.0):.1f} s")
    lines.append(
        f"- 参考字幕原始 {clip_info.get('original_count')} 条 → 窗口内 {clip_info.get('kept_count')} 条（裁掉 {clip_info.get('dropped_count')} 条）")

    align_stat = report.get("alignment_stat", {})
    lines.append("\n## 1. 对齐零时长统计（Alignment）")
    lines.append(f"- 总词数：**{align_stat.get('total_words')}**")
    lines.append(
        f"- 正常：{align_stat.get('normal')} ｜ 零时长：{align_stat.get('zero_duration')} ｜ 负时长：{align_stat.get('negative_duration')}")
    lines.append(
        f"- 正常比例：**{align_stat.get('normal_ratio'):.2%}** ｜ 零时长比例：**{align_stat.get('zero_duration_ratio'):.2%}**")
    top_words = ", ".join([f"{w}×{cnt}" for w, cnt in align_stat.get("zero_top_words", [])])
    lines.append(f"- 零时长高频词：{top_words}")

    asr_wer = report.get("asr_wer", {})
    gen_srt_wer = report.get("generated_srt_wer", {})
    lines.append("\n## 2. 文本识别质量")
    lines.append(f"- ASR原始转录 WER：**{asr_wer.get('wer'):.2%}**（参考词 {asr_wer.get('ref_words')}，识别词 {asr_wer.get('hyp_words')}）")
    lines.append(f"- 生成SRT全文 WER：**{gen_srt_wer.get('wer'):.2%}**（参考词 {gen_srt_wer.get('ref_words')}，识别词 {gen_srt_wer.get('hyp_words')}）")

    tc = report.get("temporal_coverage", {})
    lines.append("\n## 3. 时间覆盖评估")
    lines.append(f"- 生成字幕总覆盖秒数：{tc.get('generated_covered_seconds')} s")
    lines.append(f"- 参考字幕总覆盖秒数：{tc.get('reference_covered_seconds')} s")
    lines.append(f"- 交集语音秒数：{tc.get('intersection_seconds')} s")
    lines.append(f"- Temporal‑IoU：**{tc.get('temporal_iou'):.4f}**")
    lines.append(f"- Precision（生成字幕有效占比）：{tc.get('temporal_precision'):.4f}")
    lines.append(f"- Recall（参考语音被覆盖占比）：{tc.get('temporal_recall'):.4f}")
    lines.append(f"- 缺失总时长：{tc.get('missing_total_seconds')} s ｜ 缺失片段数：{tc.get('missing_segment_count')}")

    lines.append("\n## 4. 参考字幕未覆盖区间诊断")
    lines.append("以下展示缺口最长的前 20 段；完整 104 段及其上下文保存在 JSON 中。")
    lines.append("Alignment 词条后的 * 表示该词时间区间与缺口重叠。")

    diagnostic_items = sorted(
        tc.get("missing_segments", []),
        key=lambda item: item["duration"],
        reverse=True,
    )[:20]

    for index, item in enumerate(diagnostic_items, 1):
        lines.append(
            f"\n{index}. {item['missing_start']:.3f}s - "
            f"{item['missing_end']:.3f}s "
            f"({item['duration']:.3f}s)"
        )

        lines.append("  参考字幕上下文：")
        for sub in item.get("reference_context", []):
            lines.append(
                f"    [{sub['start']:.3f}-{sub['end']:.3f}] {sub['text']}"
            )

        lines.append("  生成字幕上下文：")
        for sub in item.get("generated_context", []):
            lines.append(
                f"    [{sub['start']:.3f}-{sub['end']:.3f}] {sub['text']}"
            )

        lines.append("  Alignment 词级时间戳（缺口前后 2 秒）：")
        for word in item.get("alignment_context", []):
            marker = "*" if word["overlaps_gap"] else " "
            zero_tag = " [zero]" if word["zero_duration"] else ""
            lines.append(
                f"   {marker} [{word['start']:.3f}-{word['end']:.3f}] "
                f"{word['text']}{zero_tag}"
            )

    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--reference", required=True, help="原始参考SRT路径")
    parser.add_argument("--generated", required=True, help="生成SRT路径")
    parser.add_argument("--asr-text", help="ASR full.txt文本路径")
    parser.add_argument("--alignment", help="alignment full.json路径")
    parser.add_argument("--clip-start", type=float, default=0.0, help="切片在原视频的起点(秒)")
    parser.add_argument("--clip-duration", type=float, default=600.0, help="切片时长(秒)")
    parser.add_argument("--out-dir", required=True, help="输出报告目录")
    args = parser.parse_args()

    os.makedirs(args.out_dir, exist_ok=True)

    ref_subs_raw = load_srt(args.reference)
    ref_subs, clip_stat = clip_subtitles(ref_subs_raw, args.clip_start, args.clip_duration)
    gen_subs = load_srt(args.generated)

    report: Dict[str, Any] = {}
    report["clip_info"] = clip_stat

    alignment_words = []
    if args.alignment and os.path.exists(args.alignment):
        alignment_words = load_alignment_words(args.alignment)
        report["alignment_stat"] = stat_alignment_words(alignment_words)
        print(f"[alignment] 解析到 {len(alignment_words)} 个词级时间戳")
    else:
        report["alignment_stat"] = None

    print(f"[reference] 解析到 {len(ref_subs_raw)} 条字幕（完整时长）")
    print(f"[generated] 解析到 {len(gen_subs)} 条字幕（切片）")
    print(f"[reference] 裁剪到切片窗口后保留 {len(ref_subs)} 条，裁掉 {clip_stat['dropped_count']} 条")

    if args.asr_text and os.path.exists(args.asr_text):
        asr_full = load_asr_text(args.asr_text)
        ref_full_text = " ".join(s.text for s in ref_subs)
        report["asr_wer"] = calc_wer(asr_full, ref_full_text)

    gen_full_text = " ".join(s.text for s in gen_subs)
    ref_full_text = " ".join(s.text for s in ref_subs)
    report["generated_srt_wer"] = calc_wer(gen_full_text, ref_full_text)

    report["temporal_coverage"] = eval_temporal_coverage(
        gen_subs,
        ref_subs,
        alignment_words,
    )

    md_text = build_markdown(report)
    json_out_path = os.path.join(args.out_dir, "eval_report.json")
    md_out_path = os.path.join(args.out_dir, "eval_report.md")

    with open(json_out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    with open(md_out_path, "w", encoding="utf-8") as f:
        f.write(md_text)

    print("\n===== 评估结果 =====")
    print(md_text)
    print(f"\n报告已写出：\n  {json_out_path}\n  {md_out_path}")


if __name__ == "__main__":
    main()
