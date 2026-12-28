"""NLP-B 断句 + flags（M4，ARCHITECTURE 阶段 3.3、§8.1、R7/R12）。

在"清理后的显示文本"（render_units 切片渲染产物 DisplayUnit 序列，用空格连接，§9.5）上
用 pysbd 检测句子边界，sentence_id 写回 annotations.json；并按 §8.1 产出
5 类疑难标记 flags.json。NLP 只标记不硬修（§8.1）；禁止调用 LLM。

边界对齐（卡片 D 的"稳健边界对齐"）：使用 pysbd 原生 char_span 模式——
Segmenter(clean=False, char_span=True) 返回的 TextSpan 是原文精确子串与
字符偏移（库内部以正则 `句子\\s*` 做非破坏性回贴匹配），即 pysbd 自带的
稳健对齐，优于手工去空格匹配/difflib；本模块在其上仅追加单调性与越界
防御（异常即报错，不静默修正）。

缩写注入（卡片 D）：本版本 pysbd(0.3.x) 语言数据在 pysbd.lang.*；
AbbreviationReplacer 逐条扫描 lang.Abbreviation.ABBREVIATIONS，且仅当
缩写属 PREPOSITIVE_ABBREVIATIONS 时才保护"句点 + 大写继词"。
因此 config nlp.extra_abbreviations 注入规则（幂等、去重）：
  - 全部条目（strip + lower）进 ABBREVIATIONS；
  - 全部条目同时进 PREPOSITIVE_ABBREVIATIONS（保守：缩写后接大写词
    也不切；少切多标，漏切区域由 flags 兜底交 LLM 仲裁）。

sentence_id 分配（卡片 E，R7 防御）：
  - 字符偏移 -> char_to_du_idx -> DisplayUnit 索引区间；
  - 若句界落在已归属单元内部（pysbd 在原子文本内切开），边界向后推移：
    原子单元整体归前句，后句从下一未归属单元开始；纯属原子内部碎片的
    句子不占用任何新单元，直接丢弃；
  - sentence_id 从 0 递增，按 DisplayUnit 连续区间分配。

被删词继承（卡片 F）：被 delete 的词不在任何 DisplayUnit 中，继承
后一个有效词的 sentence_id；句尾被删词（无后继）继承前一个有效词。

flags（卡片 G，§8.1；每条 {"type", "sentence_id", "word_span" 闭区间,
"context", "evidence"}）：
  long_run_on     显示词数 > nlp.long_run_on_words；是否要求"内部无句末
                  标点"由 nlp.long_run_on_require_no_internal_punct 控制
                  （默认 false：pysbd 是句界权威，URL/缩写句点不否决长句
                  flag，§8.1/§13）
  case_conflict   句首显示词 text[0].islower() 且首词 casefold 不在
                  nlp.case_conflict_allowlist（自造句界常见小写句首不产
                  flag）；本轮仲裁自插句界经 skip_case_conflict_at 跳过
                  （§8.1/§13）
  tiny_sentence   显示词数 <= nlp.tiny_sentence_words 且句文本以 . 结尾
  unmapped_region 句内含 match="fallback" 的词
  glossary_ambiguous 由 nlp_a 术语匹配写入（M8 分区合并）；本步不产出该类，

写回（卡片 F）：annotations.json 全量覆盖写回（Annotation.to_dict，
保留其他字段）；full.json 与 edits.json 只读不改（R2/R3/硬约束）。

断点续跑（卡片 H）：annotations.json 已含非空 sentence_id 且
flags.json 存在 -> 跳过；--force 重建。

CLI：python -m pipeline.nlp_b --video <video> [--force]
"""

import argparse
import json
import sys
import time
from pathlib import Path

import pysbd
from pysbd.languages import Language

from pipeline.config import ALIGNMENT_DIR, REFINE_DIR, load_config
from pipeline.metrics import write_metrics
from pipeline.render import render_units
from pipeline.schema import Annotation, Word

FLAG_TYPES = (
    "long_run_on",
    "case_conflict",
    "tiny_sentence",
    "unmapped_region",
    "glossary_ambiguous",
)

_SENTENCE_END_PUNCT = (".", "!", "?")
_TOKEN_STRIP_CHARS = ",.!?;:\"'()[]{}…—–“”‘’"


def _first_token(text: str) -> str:
    """句首显示词（小写、去首尾标点）；空文本返回空串。"""
    for token in text.split():
        word = token.strip(_TOKEN_STRIP_CHARS).casefold()
        if word:
            return word
    return ""


def _nlp_value(cfg: dict, key: str):
    try:
        return cfg["nlp"][key]
    except (KeyError, TypeError) as exc:
        raise ValueError(
            f"config 缺少 nlp.{key}（R9：数值参数必须来自 config.yaml）"
        ) from exc


def build_display_text(units) -> tuple[str, list[int]]:
    """空格连接 DisplayUnit 文本，返回 (display_text, char_to_du_idx)。

    char_to_du_idx[i] 为字符 i 所属 DisplayUnit 的索引，长度与
    display_text 一致；单元间分隔空格归属前一个单元。
    """
    parts: list[str] = []
    char_to_du: list[int] = []
    for idx, unit in enumerate(units):
        if idx > 0:
            char_to_du.append(idx - 1)  # 分隔空格归前一个单元
        for _ in unit.text:
            char_to_du.append(idx)
        parts.append(unit.text)
    return " ".join(parts), char_to_du


def inject_abbreviations(cfg: dict) -> None:
    """把 config nlp.extra_abbreviations 注入 pysbd 英文缩写表（幂等）。

    修改的是 pysbd 语言模块的类属性列表（本版本无 pysbd.abbreviation
    模块，等价物为 pysbd.lang.common.standard.Standard.Abbreviation）；
    去重比较按 strip + lower（pysbd 扫描时大小写不敏感）。
    """
    abbr_cls = Language.get_language_code("en").Abbreviation
    existing_abbr = {a.strip().lower() for a in abbr_cls.ABBREVIATIONS}
    existing_pre = {a.strip().lower() for a in abbr_cls.PREPOSITIVE_ABBREVIATIONS}
    for item in _nlp_value(cfg, "extra_abbreviations"):
        key = str(item).strip().lower()
        if not key:
            continue
        if key not in existing_abbr:
            abbr_cls.ABBREVIATIONS.append(key)
            existing_abbr.add(key)
        if key not in existing_pre:
            abbr_cls.PREPOSITIVE_ABBREVIATIONS.append(key)
            existing_pre.add(key)


# pysbd 的引号状态机遇到 ASR 未配对的直双引号会把 cross-quote 的全部句界
# 吞掉（真实作业曾产出 1573/7869 词巨句）。断句时只对临时文本做等长单引号
# 归一化，char_span 与 char_to_du 仍 1:1，落盘原文与标点审计完全不动。
_PYSBD_QUOTE_CHARS = '"“”'
_PYSBD_QUOTE_REPLACEMENT = "'"
_PYSBD_FALLBACK_MAX_WORDS = 200


def _punctuation_fallback_spans(
    text: str, start: int, end: int, min_words: int,
) -> list[tuple[int, int]]:
    """pysbd 产出极端长句时，按句末标点（. ? ;）确定性兜底切分。"""
    spans: list[tuple[int, int]] = []
    last = start
    words = 0
    for index in range(start, end):
        char = text[index]
        if not char.isspace():
            words += 1
        if char not in ".?;":
            continue
        cut = index + 1
        if cut < end and text[cut] in "'”’)\"":
            cut += 1
        if cut < end and not text[cut].isspace():
            continue
        if words < min_words or cut <= last or cut > end:
            continue
        spans.append((last, cut))
        last = cut
        words = 0
    if last < end:
        spans.append((last, end))
    return spans if len(spans) > 1 else [(start, end)]


def segment_sentences(display_text: str, cfg: dict) -> list[tuple[int, int]]:
    """pysbd 断句并返回句子字符区间 [(start, end_exclusive), ...]。

    clean=False + char_span=True：TextSpan 偏移即原文精确边界（pysbd
    自带的稳健对齐）。送入 pysbd 的临时文本做等长引号归一化，避免未配对
    双引号吞掉句界；极端长句再按句末标点兜底切分。跳过空白/零长句；
    边界非单调或越界一律报错。
    """
    inject_abbreviations(cfg)
    segmenter = pysbd.Segmenter(language="en", clean=False, char_span=True)
    sanitized = display_text.translate(
        {ord(char): ord(_PYSBD_QUOTE_REPLACEMENT) for char in _PYSBD_QUOTE_CHARS})
    min_words = int(_nlp_value(cfg, "min_new_sentence_words"))

    spans: list[tuple[int, int]] = []
    prev_end = 0
    for text_span in segmenter.segment(sanitized):
        start, end = int(text_span.start), int(text_span.end)
        if not sanitized[start:end].strip():
            continue  # 空白/零长句：不占用句子编号
        if start < prev_end or end > len(sanitized) or start >= end:
            raise ValueError(
                f"pysbd 边界异常: [{start}, {end}) 与前句终点 {prev_end} 冲突"
                f"（文本长度 {len(sanitized)}）")
        if len(display_text[start:end].split()) > _PYSBD_FALLBACK_MAX_WORDS:
            for sub_start, sub_end in _punctuation_fallback_spans(
                    display_text, start, end, min_words):
                if not display_text[sub_start:sub_end].strip():
                    continue
                spans.append((sub_start, sub_end))
        else:
            spans.append((start, end))
        prev_end = end
    return spans


def assign_unit_sentence_ids(
    units, char_to_du: list[int], boundaries: list[tuple[int, int]],
) -> tuple[list[int | None], list[dict]]:
    """句子编号分配到 DisplayUnit（R7：句界不切原子 span）。

    返回 (sent_of_unit, sentence_infos)：
    - sent_of_unit[u] 为单元 u 的 sentence_id（未分配为 None）；
    - sentence_infos 为 [{"sentence_id", "du_start", "du_end"}]（du 闭区间）。
    """
    sent_of_unit: list[int | None] = [None] * len(units)
    sentence_infos: list[dict] = []
    du_cursor = 0
    for start, end in boundaries:
        du_start = char_to_du[start]
        du_end = char_to_du[end - 1]
        if du_start < du_cursor:
            # R7：边界落在已归属单元内部（原子单元被 pysbd 切开）->
            # 向后推移到该单元边界，从下一未归属单元开始
            du_start = du_cursor
        if du_end < du_start:
            continue  # 句子字符全部落入已归属区域：不占用新单元（并入前句）
        sentence_id = len(sentence_infos)
        for u in range(du_start, du_end + 1):
            sent_of_unit[u] = sentence_id
        sentence_infos.append(
            {"sentence_id": sentence_id, "du_start": du_start, "du_end": du_end})
        du_cursor = du_end + 1
    return sent_of_unit, sentence_infos


def map_word_sentence_ids(
    units, sent_of_unit: list[int | None], n: int,
) -> list[int | None]:
    """源词 -> sentence_id（卡片 F：被删词继承后一有效词，句尾继承前一）。"""
    word_sent: list[int | None] = [None] * n
    for unit, sid in zip(units, sent_of_unit):
        i, j = unit.word_span
        for k in range(i, j + 1):
            word_sent[k] = sid

    next_valid: list[int | None] = [None] * n
    last: int | None = None
    for k in range(n - 1, -1, -1):
        next_valid[k] = last
        if word_sent[k] is not None:
            last = word_sent[k]

    prev_last: int | None = None
    for k in range(n):
        if word_sent[k] is None:
            if next_valid[k] is not None:
                word_sent[k] = next_valid[k]
            else:
                word_sent[k] = prev_last  # 句尾被删词：继承前一有效词
        else:
            prev_last = word_sent[k]
    return word_sent


def build_flags(
    units,
    sentence_infos: list[dict],
    annotations: list[Annotation],
    cfg: dict,
    *,
    skip_case_conflict_at: set[int] | None = None,
) -> list[dict]:
    """按 §8.1 / 卡片 G 产出 flags（NLP 只标记不硬修）。

    skip_case_conflict_at 为本轮仲裁新插入句界的起始词索引集合（D2：
    自己造的句界不再当成可疑句界；由 arbitrate pass-2 重建时传入）。
    """
    long_limit = int(_nlp_value(cfg, "long_run_on_words"))
    tiny_limit = int(_nlp_value(cfg, "tiny_sentence_words"))
    require_no_internal_punct = bool(
        _nlp_value(cfg, "long_run_on_require_no_internal_punct"))
    case_allowlist = {
        str(item).strip().casefold()
        for item in _nlp_value(cfg, "case_conflict_allowlist")
    }
    skip_case = skip_case_conflict_at or set()

    flags: list[dict] = []
    for info in sentence_infos:
        sid = info["sentence_id"]
        first_unit = units[info["du_start"]]
        last_unit = units[info["du_end"]]
        unit_count = info["du_end"] - info["du_start"] + 1
        word_start = first_unit.word_span[0]
        word_end = last_unit.word_span[1]
        context = " ".join(
            units[u].text for u in range(info["du_start"], info["du_end"] + 1))

        def flag(flag_type: str, evidence: str) -> dict:
            return {
                "type": flag_type,
                "sentence_id": sid,
                "word_span": [word_start, word_end],
                "context": context,
                "evidence": evidence,
            }

        # long_run_on（§8.1：句长超限；是否要求内部无句末标点由 config 控制。
        # C 修正：pysbd 是句界权威，URL/缩写句点（facebook.com,）不应否决）
        core = context[:-1] if context else ""
        internal_punct = any(ch in _SENTENCE_END_PUNCT for ch in core)
        if unit_count > long_limit and (
                not require_no_internal_punct or not internal_punct):
            flags.append(flag(
                "long_run_on",
                f"显示词数 {unit_count} > {long_limit}"
                + ("（要求内部无句末标点）" if require_no_internal_punct else "")))

        # case_conflict（句首显示词小写；allowlist 与自插句界跳过）
        first_word = _first_token(first_unit.text)
        if (first_unit.text and first_unit.text[0].islower()
                and first_word not in case_allowlist
                and word_start not in skip_case):
            flags.append(flag(
                "case_conflict", f"句首词 {first_unit.text!r} 以小写开头"))

        # tiny_sentence（≤ 阈值词且以 . 结尾）
        if unit_count <= tiny_limit and context.endswith("."):
            flags.append(flag(
                "tiny_sentence",
                f"显示词数 {unit_count} <= {tiny_limit} 且以句号结尾"))

        # unmapped_region（句内含 fallback 词）
        fallbacks = [
            (k, annotations[k].text)
            for k in range(word_start, word_end + 1)
            if annotations[k].match == "fallback"
        ]
        if fallbacks:
            evidence = "; ".join(
                f"idx={k} {text!r}" for k, text in fallbacks)
            flags.append(flag("unmapped_region", f"fallback 词: {evidence}"))

    # glossary_ambiguous：M8 由 nlp_a 写入，本步恒不产出（分区合并见下）
    return flags


def process_video(
    video: str,
    force: bool = False,
    *,
    alignment_dir: Path | None = None,
    refine_dir: Path | None = None,
) -> dict:
    """处理一个视频：断句 -> sentence_id 回写 -> flags 产出。

    alignment_dir / refine_dir 缺省用模块常量（测试注入临时目录用）。
    返回诊断摘要 dict；断点续跑命中时返回 {}。
    """
    base_alignment = alignment_dir if alignment_dir is not None else ALIGNMENT_DIR
    base_refine = refine_dir if refine_dir is not None else REFINE_DIR
    video_refine_dir = base_refine / video
    annotations_path = video_refine_dir / "annotations.json"
    flags_path = video_refine_dir / "flags.json"

    with annotations_path.open("r", encoding="utf-8") as f:
        annotations = [Annotation.from_dict(item) for item in json.load(f)]

    # 断点续跑（H）：已有非空 sentence_id 且 flags.json 存在 -> 跳过
    if not force and flags_path.exists() and any(
            a.sentence_id is not None for a in annotations):
        print(f"跳过（产物已存在，--force 可强制重算）: {flags_path}")
        return {}

    started = time.perf_counter()
    full_path = base_alignment / video / "full.json"
    with full_path.open("r", encoding="utf-8") as f:
        words = [Word.from_dict(item) for item in json.load(f)["words"]]
    if len(annotations) != len(words):
        raise ValueError(
            f"annotations.json 与 full.json.words 长度不一致: "
            f"{len(annotations)} != {len(words)}")

    cfg = load_config()
    # M4a：显示文本来自 render_units 切片渲染（§9.5；edits.json 由其只读消费）
    units = render_units(video, alignment_dir=alignment_dir, refine_dir=refine_dir)

    display_text, char_to_du = build_display_text(units)
    boundaries = segment_sentences(display_text, cfg)
    sent_of_unit, sentence_infos = assign_unit_sentence_ids(
        units, char_to_du, boundaries)
    word_sent = map_word_sentence_ids(units, sent_of_unit, len(words))

    # 写回 annotations.json（F：覆盖写回，Annotation.to_dict 保留其他字段）
    for k, annotation in enumerate(annotations):
        annotation.sentence_id = word_sent[k]
    video_refine_dir.mkdir(parents=True, exist_ok=True)
    with annotations_path.open("w", encoding="utf-8") as f:
        json.dump(
            [a.to_dict() for a in annotations],
            f,
            ensure_ascii=False,
            indent=2,
        )

    flags = build_flags(units, sentence_infos, annotations, cfg)

    # 分区合并（与 nlp_a 对称，M8）：保留 nlp_a 写入的 glossary_ambiguous，
    # 本步只重建其余 4 类（R6：禁止整文件覆盖丢失其他阶段成果）
    preserved: list[dict] = []
    if flags_path.exists():
        try:
            with flags_path.open("r", encoding="utf-8") as f:
                existing = json.load(f)
        except json.JSONDecodeError as exc:
            print(f"警告: flags.json 解析失败，忽略既有内容重建: {flags_path} ({exc})")
            existing = None
        if existing is None:
            pass  # 损坏文件按空处理（本步重建全部 4 类，可由重跑恢复）
        elif not isinstance(existing, list):
            raise ValueError(f"flags.json 顶层必须是数组: {flags_path}")
        else:
            preserved = [
                item for item in existing
                if isinstance(item, dict) and item.get("type") == "glossary_ambiguous"
            ]
    flags = preserved + flags
    with flags_path.open("w", encoding="utf-8") as f:
        json.dump(flags, f, ensure_ascii=False, indent=2)

    counts = {flag_type: 0 for flag_type in FLAG_TYPES}
    for flag in flags:
        counts[flag["type"]] += 1

    elapsed = round(time.perf_counter() - started, 3)
    metrics = {
        "video": video,
        "total_units": len(units),
        "total_sentences": len(sentence_infos),
        "total_flags": len(flags),
        "flag_counts": counts,
        "annotations_path": str(annotations_path),
        "flags_path": str(flags_path),
        "elapsed_seconds": elapsed,
    }
    metrics_path = video_refine_dir / "nlp_b" / "metrics.json"
    write_metrics(metrics, metrics_path)

    print(f"NLP-B 完成: {annotations_path}")
    print(
        f"  显示单元={len(units)} 句子总数={len(sentence_infos)} "
        f"flags={len(flags)}"
    )
    for flag_type in FLAG_TYPES:
        print(f"  {flag_type}={counts[flag_type]}")
    return {
        **metrics,
        "annotations_path": annotations_path,
        "flags_path": flags_path,
        "metrics_path": metrics_path,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="M4: NLP-B 断句（pysbd）与疑难标记 flags.json")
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
