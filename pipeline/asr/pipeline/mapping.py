"""ASR↔词流映射（M2，ARCHITECTURE §2.2、R5）。

把 chunk transcription 的标点、大小写、撇号、连字符，通过字符区间 asr_span
恢复到对齐词流上：事实层只读，只产出标注（R2/R3），不修改词序列本身，
不实现断句与翻译（NLP-B/M4 起）。

算法规格：
  A. 归一化 _norm(s)：casefold 后仅保留字母与数字；
     ASR 侧为每个保留字符记录其在 transcription 中的原始下标。
  B. ASR 字符流 A（带原始下标映射）；对齐器字符流 B
     （各词 text 归一化后拼接，记录每词边界偏移 [os, oe)）。
  C. 快路径 A == B：词 k 的 B 区间 [os, oe) ->
     asr_span = [A_orig[os], A_orig[oe-1] + 1]，match = "exact"。
  D. 慢路径：difflib.SequenceMatcher(None, A, B, autojunk=False)
     .get_matching_blocks() 构建 B→A 位置映射；词可映射当且仅当其
     B 区间内每个位置都有映射，且映射出的 A 位置连续递增 ->
     asr_span 同 C，match = "fuzzy"；否则 fallback。
  E. fallback：asr_span = null、punct_after 留空、match = "fallback"
     （R5：宁缺勿错，显示回退对齐器文本）。

punct_after（可映射词）：transcription 中本词 span 之后、下一个可映射词
span 之前（无则文末）间隙里的标点字符（非字母数字且非空白），逐字照抄，
不做任何猜测；fallback 词恒为 ""。

产物（refine/<video>/，断点续跑：已存在则跳过，--force 强制重算）：
  chunks/chunk_XXXX.json —— 逐块标注 + stats {exact, fuzzy, fallback}
  annotations.json       —— 全局标注数组，与 full.json.words 等长同序
                             （合并断言：长度 + 逐项 text，失败即报错）

CLI：python -m pipeline.mapping --video <video> [--force]
"""

import argparse
import difflib
import json
import sys
import time
from pathlib import Path

from pipeline.config import ALIGNMENT_DIR, REFINE_DIR, load_config
from pipeline.metrics import write_metrics
from pipeline.schema import Annotation, Word


def _norm(s: str) -> str:
    """casefold 后仅保留字母与数字。"""
    return "".join(ch for ch in s.casefold() if ch.isalnum())


def build_asr_stream(transcription: str) -> tuple[str, list[int]]:
    """ASR 字符流 A 及 原始下标映射。

    返回 (A_str, A_orig)：A_orig[i] 是 A_str[i] 在 transcription 中的原始下标。
    casefold 展开的多个字符共享同一原始下标（如 ß -> ss）。
    """
    chars: list[str] = []
    indices: list[int] = []
    for pos, ch in enumerate(transcription):
        for folded in ch.casefold():
            if folded.isalnum():
                chars.append(folded)
                indices.append(pos)
    return "".join(chars), indices


def build_word_stream(words: list[Word]) -> tuple[str, list[tuple[int, int]]]:
    """对齐器字符流 B 及每词 B 区间 [os, oe)。

    B 由各词 _norm(word.text) 依词序拼接；空归一化词的区间为 [os, os)。
    """
    parts: list[str] = []
    offsets: list[tuple[int, int]] = []
    pos = 0
    for word in words:
        norm_text = _norm(word.text)
        offsets.append((pos, pos + len(norm_text)))
        parts.append(norm_text)
        pos += len(norm_text)
    return "".join(parts), offsets


def fast_path_spans(
    a_str: str,
    a_orig: list[int],
    b_str: str,
    b_offsets: list[tuple[int, int]],
) -> list[tuple[int, int] | None] | None:
    """快路径：A_str == B_str 时返回每词 asr_span（半开区间），否则 None。

    空归一化词在 B 中无锚定字符，返回 None（交给 fallback）。
    """
    if a_str != b_str:
        return None
    spans: list[tuple[int, int] | None] = []
    for os_, oe_ in b_offsets:
        if os_ == oe_:
            spans.append(None)
            continue
        spans.append((a_orig[os_], a_orig[oe_ - 1] + 1))
    return spans


def _matching_blocks_to_map(
    a_str: str, b_str: str
) -> dict[int, int]:
    """difflib 匹配块 -> B 下标到 A 下标的映射（B→A）。"""
    matcher = difflib.SequenceMatcher(None, a_str, b_str, autojunk=False)
    b_to_a: dict[int, int] = {}
    for a_start, b_start, size in matcher.get_matching_blocks():
        for t in range(size):
            b_to_a[b_start + t] = a_start + t
    return b_to_a


def slow_path_spans(
    a_str: str,
    a_orig: list[int],
    b_str: str,
    b_offsets: list[tuple[int, int]],
) -> list[tuple[int, int] | None]:
    """慢路径：按 D 规则逐词判定，返回每词 (asr_span | None)。

    词可映射当且仅当：B 区间内每个位置都有 B→A 映射，
    且映射出的 A 下标连续递增（m(p+1) == m(p) + 1）。
    """
    b_to_a = _matching_blocks_to_map(a_str, b_str)
    spans: list[tuple[int, int] | None] = []
    for os_, oe_ in b_offsets:
        if os_ == oe_ or os_ not in b_to_a:
            spans.append(None)
            continue
        a_pos = b_to_a[os_]
        mappable = True
        for p in range(os_ + 1, oe_):
            a_pos += 1
            if b_to_a.get(p) != a_pos:
                mappable = False
                break
        if not mappable:
            spans.append(None)
            continue
        spans.append((a_orig[b_to_a[os_]], a_orig[b_to_a[oe_ - 1]] + 1))
    return spans


def map_chunk_words(
    transcription: str, words: list[Word]
) -> list[tuple[str, tuple[int, int] | None]]:
    """逐词分类一个 chunk：返回 [(match, asr_span | None), ...]，与 words 等长同序。

    match ∈ {"exact", "fuzzy", "fallback"}（E：fallback 时 asr_span=None）。
    纯函数：不读写任何文件。
    """
    a_str, a_orig = build_asr_stream(transcription)
    b_str, b_offsets = build_word_stream(words)

    fast = fast_path_spans(a_str, a_orig, b_str, b_offsets)
    if fast is not None:
        return [
            ("fallback" if span is None else "exact", span)
            for span in fast
        ]

    slow = slow_path_spans(a_str, a_orig, b_str, b_offsets)
    return [
        ("fallback" if span is None else "fuzzy", span)
        for span in slow
    ]


def annotate_chunk(
    transcription: str, words: list[Word], idx_offset: int = 0
) -> list[Annotation]:
    """为一个 chunk 生成标注层（纯函数，不读写文件）。

    match / asr_span 由 map_chunk_words 判定；可映射词的 punct_after 取
    transcription[span.e : 下一个可映射词 span.s（无则文末）] 中
    非字母数字且非空白的字符；fallback 词 punct_after = ""（R5）。
    """
    classified = map_chunk_words(transcription, words)
    n = len(words)

    punct_afters: list[str] = [""] * n
    next_start = len(transcription)  # 右侧无可映射词时，间隙延伸到文末
    for k in range(n - 1, -1, -1):
        _match, span = classified[k]
        if span is None:
            continue  # fallback：punct_after 保持 ""（R5），间隙边界不变
        s, e = span
        gap = transcription[e:next_start]
        punct_afters[k] = "".join(
            ch for ch in gap if not ch.isalnum() and not ch.isspace()
        )
        next_start = s

    return [
        Annotation(
            idx=idx_offset + k,
            text=words[k].text,
            asr_span=span,
            punct_after=punct_afters[k],
            match=match,
        )
        for k, (match, span) in enumerate(classified)
    ]


def _load_chunk(chunk_path: Path) -> dict:
    with chunk_path.open("r", encoding="utf-8") as f:
        return json.load(f)


def process_video(
    video: str,
    force: bool = False,
    alignment_dir: Path | None = None,
    refine_dir: Path | None = None,
) -> dict:
    """处理一个视频：读事实层 chunk -> 标注 -> 写 refine 产物。

    alignment_dir / refine_dir 缺省用模块常量（测试注入临时目录用）。
    断点续跑（§12）：annotations.json 已存在且未 --force 时整体跳过；
    单块 chunk 产物已存在时跳过写入（标注仍在内存中重算，用于合并）。
    """
    base_alignment = alignment_dir if alignment_dir is not None else ALIGNMENT_DIR
    base_refine = refine_dir if refine_dir is not None else REFINE_DIR
    video_alignment_dir = base_alignment / video
    video_refine_dir = base_refine / video

    chunk_files = sorted(video_alignment_dir.glob("chunk_*.json"))
    if not chunk_files:
        raise FileNotFoundError(f"找不到 chunk json: {video_alignment_dir}")

    annotations_path = video_refine_dir / "annotations.json"
    if force:
        print(
            "警告: mapping --force 将重建 annotations.json 并清空全部 "
            "sentence_id；执行后必须重跑 nlp_b / arbitrate / split / translate。"
        )
    if annotations_path.exists() and not force:
        print(f"跳过（产物已存在，--force 可强制重算）: {annotations_path}")
        return {}

    started = time.perf_counter()
    full_path = video_alignment_dir / "full.json"
    with full_path.open("r", encoding="utf-8") as f:
        full_words = json.load(f)["words"]

    warn_ratio = float(load_config()["mapping"]["fallback_warn_ratio"])
    chunks_out_dir = video_refine_dir / "chunks"

    all_annotations: list[Annotation] = []
    totals = {"exact": 0, "fuzzy": 0, "fallback": 0}
    idx_offset = 0

    for chunk_file in chunk_files:
        data = _load_chunk(chunk_file)
        transcription = data["transcription"]
        words = [Word.from_dict(item) for item in data.get("words", [])]

        annotations = annotate_chunk(transcription, words, idx_offset)
        stats = {"exact": 0, "fuzzy": 0, "fallback": 0}
        for annotation in annotations:
            stats[annotation.match] += 1

        chunk_out = chunks_out_dir / chunk_file.name
        if chunk_out.exists() and not force:
            print(f"  跳过已存在: {chunk_out.name}")
        else:
            chunks_out_dir.mkdir(parents=True, exist_ok=True)
            payload = {
                "video_name": data.get("video_name", video),
                "chunk_name": data.get("chunk_name", chunk_file.stem),
                "annotations": [a.to_dict() for a in annotations],
                "stats": stats,
            }
            with chunk_out.open("w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)

        word_total = len(words)
        if word_total and stats["fallback"] / word_total > warn_ratio:
            print(
                f"警告: {chunk_file.name} fallback 占比 "
                f"{stats['fallback'] / word_total:.2%} 超过 "
                f"fallback_warn_ratio={warn_ratio}（R12 仅警告不中止）"
            )

        all_annotations.extend(annotations)
        for key in totals:
            totals[key] += stats[key]
        idx_offset += word_total
        print(
            f"  {chunk_file.name}: words={word_total} "
            f"exact={stats['exact']} fuzzy={stats['fuzzy']} "
            f"fallback={stats['fallback']}"
        )

    # 合并断言（卡片/R12 唯一例外：失败即报错，不写产物）
    if len(all_annotations) != len(full_words):
        raise ValueError(
            f"合并断言失败: 标注数 {len(all_annotations)} "
            f"!= full.json 词数 {len(full_words)}"
        )
    for annotation, word in zip(all_annotations, full_words):
        if annotation.text != word["text"]:
            raise ValueError(
                f"合并断言失败: idx={annotation.idx} "
                f"标注 text={annotation.text!r} "
                f"!= full.json text={word['text']!r}"
            )

    annotations_path.parent.mkdir(parents=True, exist_ok=True)
    with annotations_path.open("w", encoding="utf-8") as f:
        json.dump(
            [a.to_dict() for a in all_annotations],
            f,
            ensure_ascii=False,
            indent=2,
        )

    word_total = sum(totals.values())
    if word_total and totals["fallback"] / word_total > warn_ratio:
        print(
            f"警告: 全局 fallback 占比 {totals['fallback'] / word_total:.2%} "
            f"超过 fallback_warn_ratio={warn_ratio}"
        )

    elapsed = round(time.perf_counter() - started, 3)
    metrics = {
        "video": video,
        "chunk_total": len(chunk_files),
        "word_total": word_total,
        **totals,
        "annotations_path": str(annotations_path),
        "elapsed_seconds": elapsed,
    }
    metrics_path = video_refine_dir / "mapping" / "metrics.json"
    write_metrics(metrics, metrics_path)

    print(f"标注完成: {annotations_path}（{word_total} 词）")
    print(
        f"stats: exact={totals['exact']} fuzzy={totals['fuzzy']} "
        f"fallback={totals['fallback']}"
    )
    return {
        "chunk_total": len(chunk_files),
        "word_total": word_total,
        **totals,
        "annotations_path": annotations_path,
        "chunks_dir": chunks_out_dir,
        "metrics_path": metrics_path,
        "elapsed_seconds": elapsed,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="M2: ASR↔词流映射，生成标注层（refine/<video>/）")
    parser.add_argument("--video", required=True,
                        help="视频名（不含扩展名，即 alignment 子目录名）")
    parser.add_argument("--force", action="store_true",
                        help="忽略已存在产物，强制重算")
    args = parser.parse_args()

    try:
        process_video(args.video, force=args.force)
    except (FileNotFoundError, ValueError) as exc:
        print(f"错误: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
