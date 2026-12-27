"""T-027 完整语义单元构造、数字/术语锚与确定性 cue 回映射。

源序只来自 cues.json 的词级闭区间；对外审计统一改写为半开
``word_span=[first, last+1]``。cue 的 ``word_span`` 处于 refine 前的
原始词索引空间：显示文本可能因 delete 编辑（如 dedup 去重）少于区间
宽度，因此这里只校验 span 有序、互不重叠（允许间隙），不校验连续，
也不要求显示词数与 span 宽度相等。token 的 ``index`` 是原始词索引空间
中的存活词索引（与 annotations.json 对应，被 delete 的词没有 token），
锚点位置统一用单元内序号。一个 sentence_id 的连续 cue 游程即一个
不可拆分的完整语义单元，预算超限时失败，不拆句、不逐 cue 补译。
单元级审计分别报告单元之间的 ``span_gaps`` 与单元内部 delete 空洞
``internal_gap_width``，避免内部有间隙却显示 span_gaps=0 的误读。

回映射不是模糊匹配：数字按 (值, 次数) 多重集核对（T-030 起不看出现
顺序），术语按 glossary 的规定译名或 keep 原词定位；无可匹配硬锚时以源
cue/token 边界投影定位。术语锚之间的乱序、重叠、与字面锚的冲突一律只记
``level="warning"`` + ``record_only``（与 T-056（C）同口径：形式类锚序问题
不重试、不中止单元/作业，由边界投影兜底）；数字/字面锚只作确定性提示，
破坏源序或重叠时降级为提示并由边界投影兜底。
锚点之间的目标区间按源 token 余量确定性分配；无可用锚点、空隙/切点
非严格递增、空片段一律只记 ``unmappable`` warning + ``record_only``
（T-066），分别退化为 cue 边界投影与 en_text 占位，不再使单元失败。
全过程无 fuzzy 匹配、无 LLM 自报对齐。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from pipeline.config import load_config
from pipeline.nlp_a import _glossary_surfaces
from pipeline.schema import Cue
from pipeline.translate_blocks import (
    _morph_index,
    _scan_term_occurrences,
    _term_meta,
)

SEMANTIC_SCHEMA_VERSION = 2

# 回映射提示锚可靠性口径（仅约束提示锚是否参与硬切分，不改数字/术语门与
# T-025 字幕硬门）：数字提示锚相对源/译位置差超过该阈值视为误配并降级；
# 映射结果若出现「长英文只配到 1～2 个汉字」，一律回退 cue token 比例投影。
_NUMBER_HINT_POSITION_TOLERANCE = 0.30
_IMBALANCE_MIN_ZH_VISIBLE = 20
_IMBALANCE_EN_MIN_VISIBLE = 24
_IMBALANCE_ZH_MAX_VISIBLE = 2


class TranslationError(Exception):
    """翻译硬门失败；故意不继承 RuntimeError/ValueError。

    inference.py 的旧 R12 降级只捕获这两类，若继承会被静默跳过并继续
    发布英文-only 字幕。T-027 要求该异常穿透到 Runner，保留失败审计。
    """

    code = "translation_failed"

    def __init__(self, message: str, *, violations: list[dict] | None = None,
                 audit_path: str | None = None, diagnostics: dict | None = None):
        super().__init__(message)
        self.violations = violations or []
        self.audit_path = audit_path
        self.diagnostics = diagnostics or {}

    def __str__(self) -> str:
        suffix = f"; audit={self.audit_path}" if self.audit_path else ""
        return f"translation_failed: {super().__str__()}{suffix}"


def _violation(unit_id: str | None, check: str, reason: str, **extra) -> dict:
    return {"unit_id": unit_id, "check": check, "reason": reason,
            "level": "error", **extra}


def _record_only(violation: dict) -> dict:
    """T-056（C）：术语命中校验降级为 ``level="warning"`` + ``record_only``。

    降级后的条目经 ``validate_semantic_response`` 的 ``level=="error"`` 过滤，
    不触发重试、不置 ``translation_failed``、不中止发布。
    """
    return {**violation, "level": "warning", "record_only": True}


def _cfg_value(cfg: dict, section: str, key: str):
    try:
        return cfg[section][key]
    except (KeyError, TypeError) as exc:
        raise ValueError(f"config 缺少 {section}.{key}") from exc


def _norm_token(text: str) -> str:
    return "".join(ch for ch in text.casefold() if ch.isalnum() or ch in "'’")


@dataclass
class SemanticUnit:
    unit_id: str
    word_span: tuple[int, int]
    source_cue_ids: list[int]
    en_text: str
    cues: list[Cue]
    tokens: list[dict]
    terms: list[dict] = field(default_factory=list)
    term_occurrences: list[dict] = field(default_factory=list)
    numeric_occurrences: list[dict] = field(default_factory=list)
    payload: dict = field(default_factory=dict)
    prompt: str = ""
    # T-056（B）：嵌套/same-span 命中消解后的 term_conflict warning，只随
    # translate 单元审计落盘，**不参与** audit_dict/contract_fingerprint。
    term_warnings: list[dict] = field(default_factory=list)

    @property
    def terms_by_cue(self) -> dict[int, list[dict]]:
        out: dict[int, list[dict]] = {}
        for occurrence in self.term_occurrences:
            meta = {key: occurrence[key] for key in ("term", "zh", "policy")}
            bucket = out.setdefault(occurrence["cue_id"], [])
            if meta not in bucket:
                bucket.append(meta)
        return out

    def audit_dict(self) -> dict:
        return {
            "unit_id": self.unit_id,
            "word_span": list(self.word_span),
            "source_cue_ids": list(self.source_cue_ids),
            "en_text": self.en_text,
            "terms": list(self.terms),
            "term_occurrences": list(self.term_occurrences),
            "numeric_occurrences": list(self.numeric_occurrences),
            "source_tokens": list(self.tokens),
            "payload": self.payload,
        }


def _align_display_indices(words: list[str], lo: int, hi: int,
                           annotations: list[dict] | None,
                           cue_id: int) -> list[int]:
    """为存在 delete 间隙的 cue 找回每个显示词的原索引。

    refine 的 delete 编辑（如 dedup 去重）让显示词少于 ``word_span``
    宽度。按显示词顺序在 ``annotations[lo:hi+1]`` 内贪心取“游标起第一个
    规范化文本相等的 annotation 索引”，跳过的 annotation 即被删词。
    缺少 annotations 或对不上任何剩余 annotation 时失败，禁止静默回退
    ``lo + offset``。
    """
    if annotations is None:
        raise TranslationError(
            f"cue {cue_id} 显示词少于 word_span 宽度且缺少 annotations",
            violations=[_violation(
                None, "source_coverage",
                f"cue {cue_id} 存在 delete 间隙但 annotations 缺失，无法对齐")])
    indices: list[int] = []
    cursor = lo
    for word in words:
        target = _norm_token(word)
        for position in range(cursor, hi + 1):
            if _norm_token(str(annotations[position].get("text", ""))) == target:
                indices.append(position)
                cursor = position + 1
                break
        else:
            raise TranslationError(
                f"cue {cue_id} 显示词 {word!r} 在 annotations[{cursor}:{hi + 1}] "
                f"内无法对齐",
                violations=[_violation(
                    None, "source_coverage",
                    f"cue {cue_id} 显示词与 annotations 原始索引无法对齐")])
    return indices


def build_source_tokens(cues: list[Cue], annotations: list[dict] | None = None
                        ) -> tuple[list[dict], dict]:
    """校验 cue 词覆盖并返回带 cue 归属的源 token 与覆盖审计。

    cue.word_span 是 refine 前的原始词索引闭区间；显示文本经过 delete
    编辑后可能少于区间宽度，故只要求 span 严格递增且互不重叠（允许
    间隙），不要求连续，也不要求显示词数等于区间宽度。

    token 的 ``index`` 是存活词在原始词索引空间的位置：显示词数等于
    区间宽度时走 ``lo + offset`` 快路径；存在 delete 间隙时由
    annotations 确定性对齐（见 ``_align_display_indices``）。显示词数多于
    区间宽度（replace 扩张未在上游重编号）、间隙缺少 annotations 或对不
    上任何剩余 annotation 时一律失败，不猜、不回退。
    """
    if not cues:
        raise TranslationError("源 cue 为空", violations=[
            _violation(None, "source_coverage", "没有可翻译的源 cue")])
    cue_ids = [cue.cue_id for cue in cues]
    if len(set(cue_ids)) != len(cue_ids):
        raise TranslationError("源 cue_id 重复", violations=[
            _violation(None, "source_coverage", "cue_id 必须唯一")])
    cue_words: list[tuple[Cue, list[str]]] = []
    cue_token_counts: dict[str, int] = {}
    cue_span_widths: dict[str, int] = {}
    previous_end = -1
    for cue in cues:
        words = [word for line in cue.en_lines for word in line.split()]
        lo, hi = cue.word_span
        if lo > hi:
            raise TranslationError(
                f"cue {cue.cue_id} word_span 倒置: {cue.word_span}",
                violations=[_violation(
                    None, "source_coverage",
                    f"cue {cue.cue_id} word_span 倒置")])
        if lo <= previous_end:
            raise TranslationError(
                f"cue {cue.cue_id} word_span 与前序重叠/倒置: {cue.word_span}, "
                f"前序终点 {previous_end}",
                violations=[_violation(
                    None, "source_coverage",
                    f"cue {cue.cue_id} word_span 与前序重叠/倒置")])
        if not words:
            raise TranslationError(
                f"cue {cue.cue_id} 显示文本为空: {cue.word_span}",
                violations=[_violation(
                    None, "source_coverage",
                    f"cue {cue.cue_id} en_lines 展开后没有词")])
        width = hi - lo + 1
        if len(words) > width:
            # replace 扩张必须由上游重编号 word_span；本层带病通过会让索引
            # 越过 hi 撞进下一条 cue。
            raise TranslationError(
                f"cue {cue.cue_id} 显示词数 {len(words)} 超过 word_span 宽度 "
                f"{width}: {cue.word_span}",
                violations=[_violation(
                    None, "source_coverage",
                    f"cue {cue.cue_id} 显示词数超过 word_span 宽度，"
                    f"replace 扩张须上游重编号")])
        cue_words.append((cue, words))
        cue_token_counts[str(cue.cue_id)] = len(words)
        cue_span_widths[str(cue.cue_id)] = width
        previous_end = hi
    if annotations is not None:
        if not isinstance(annotations, list):
            raise TranslationError("annotations 必须是数组", violations=[
                _violation(None, "source_coverage", "词级标注必须是数组")])
        for position, annotation in enumerate(annotations):
            if not isinstance(annotation, dict) or annotation.get("idx") != position:
                raise TranslationError(
                    f"annotations[{position}] 索引错误",
                    violations=[_violation(None, "source_coverage",
                                           "annotations 必须按源序连续")])
        # 末词可能被 delete，覆盖检查按 cue 末词的原索引上界，而不是 token 末位。
        last_index = max(cue.word_span[1] for cue in cues)
        if len(annotations) <= last_index:
            raise TranslationError(
                f"annotations 数量 {len(annotations)} 不足以覆盖源词区间"
                f"（末词索引 {last_index}）",
                violations=[_violation(None, "source_coverage",
                                       "annotations 不足以覆盖源词区间")])
    tokens: list[dict] = []
    for cue, words in cue_words:
        lo, hi = cue.word_span
        width = hi - lo + 1
        if len(words) == width:
            indices = [lo + offset for offset in range(width)]
        else:
            indices = _align_display_indices(words, lo, hi, annotations, cue.cue_id)
        char_pos = 0
        for word, index in zip(words, indices):
            start = char_pos
            char_pos += len(word) + 1
            tokens.append({
                "index": index,
                "text": word,
                "cue_id": cue.cue_id,
                "char_start": start,
                "char_end": start + len(word),
                "punct_after": "",
            })
    if annotations is not None:
        # 按存活词的原索引对齐：被 delete 的源词自然没有 token。
        for token in tokens:
            annotation = annotations[token["index"]]
            token["annotation_text"] = str(annotation.get("text", ""))
            token["punct_after"] = str(annotation.get("punct_after", ""))
            # cue 文本可能已被纠错层改写；词数/源序是硬门，词面另存审计。
            token["annotation_match"] = (
                _norm_token(token["text"]) == _norm_token(token["annotation_text"]))
    # 显示词数 ≤ span 宽度由上方硬门保证，故 span_gaps 恒非负。
    span_gaps = sum(cue_span_widths.values()) - sum(cue_token_counts.values())
    coverage = {
        "word_span_convention": "half_open",
        "source_token_count": len(tokens),
        "source_cue_count": len(cues),
        "covered_token_indices": [token["index"] for token in tokens],
        "cue_token_counts": cue_token_counts,
        "cue_span_widths": cue_span_widths,
        "span_gaps": span_gaps,
        "continuous": True,
        "non_overlapping": True,
        "complete": True,
    }
    return tokens, coverage


# T-056（D）：用户自建表在 glossary→surfaces 构建期失败只跳过术语门，绝不
# 上抛；状态经 ``glossary_build_status()`` 传给 translate 落
# ``glossary_status`` 审计（invalid = 构建失败，等效无表）。
_GLOSSARY_BUILD_STATUS = "loaded"


def glossary_build_status() -> str:
    """最近一次 ``build_semantic_units`` 的术语表构建状态（T-056，只读审计）。

    取值：``loaded``（surfaces 构建成功；无表时保持上一状态）/ ``invalid``
    （构建期形态/长度/策略错误，已跳过术语门）。
    """
    return _GLOSSARY_BUILD_STATUS


def _prepare_glossary(glossary: dict | None, cfg: dict) -> tuple[dict, dict]:
    """T-056 宽容包装：构建失败只记 warning 并返回空 surfaces（等效无表）。"""
    global _GLOSSARY_BUILD_STATUS
    if not glossary:
        return {}, {}
    try:
        surfaces, meta = _prepare_glossary_strict(glossary, cfg)
    except TranslationError as exc:
        _GLOSSARY_BUILD_STATUS = "invalid"
        print(f"警告: 术语表构建失败，跳过术语门（{exc}）")
        return {}, {}
    _GLOSSARY_BUILD_STATUS = "loaded"
    return surfaces, meta


def _prepare_glossary_strict(glossary: dict, cfg: dict) -> tuple[dict, dict]:
    """glossary -> surfaces/meta；形态错误抛 ``TranslationError``（仅内部用）。"""
    raw_terms = glossary.get("terms")
    if not isinstance(raw_terms, list):
        raise TranslationError("glossary.terms 必须是数组", violations=[
            _violation(None, "term_policy", "glossary.terms 形态非法")])
    seen: dict[str, tuple[str, str]] = {}
    for term in raw_terms:
        if not isinstance(term, dict):
            raise TranslationError("glossary 术语条目必须是对象", violations=[
                _violation(None, "term_policy", "术语条目形态非法")])
        name = str(term.get("term", ""))
        policy = str(term.get("policy", ""))
        zh = str(term.get("zh", ""))
        if not name or policy not in ("translate", "keep"):
            raise TranslationError(
                f"术语 {name!r} 策略未知或缺失: {policy!r}",
                violations=[_violation(None, "term_policy",
                                       f"术语 {name!r} policy={policy!r}")])
        required = zh if policy == "translate" else name
        if not required.strip():
            raise TranslationError(
                f"术语 {name!r} 缺少 {policy} 规定值",
                violations=[_violation(None, "term_policy",
                                       f"术语 {name!r} 缺少规定译名/原词")])
        if name in seen and seen[name] != (policy, required):
            raise TranslationError(
                f"术语 {name!r} 存在冲突定义",
                violations=[_violation(None, "term_conflict",
                                       f"术语 {name!r} 定义冲突")])
        seen[name] = (policy, required)
    try:
        surfaces = _glossary_surfaces(
            glossary,
            int(_cfg_value(cfg, "glossary", "acronym_max_len")),
            max_term_words=int(_cfg_value(cfg, "glossary", "max_term_words")),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise TranslationError(f"术语表无法构建: {exc}", violations=[
            _violation(None, "term_policy", str(exc))]) from exc
    return surfaces, _term_meta(glossary)


def _term_conflict_warning(kept: dict, dropped: list[dict]) -> dict:
    """T-056（B）：冲突消解只记 warning + record_only，structure 与 violations 同构。"""
    spans = {(item["start"], item["end"]) for item in dropped}
    kept_span = (kept["start"], kept["end"])
    if spans == {kept_span}:
        reason = f"same-span 冲突保留 {kept['term']}"
    elif all(kept_span[0] <= item["start"] and item["end"] <= kept_span[1]
             for item in dropped):
        reason = (f"术语源区间被 {kept['term']} 包含，保留最长命中"
                  f"（丢弃 {[item['term'] for item in dropped]}）")
    else:
        reason = (f"术语源区间部分重叠，保留最长命中 {kept['term']}"
                  f"（丢弃 {[item['term'] for item in dropped]}）")
    return {
        "check": "term_conflict", "level": "warning", "record_only": True,
        "reason": reason,
        "dropped": [{"term": item["term"], "span": [item["start"], item["end"]]}
                    for item in dropped],
        "level_detail": ("T-056 术语表=可选资源：同点/嵌套/部分重叠命中"
                         "只记 warning，不中止作业"),
    }


def _resolve_term_records(records: list[dict]) -> tuple[list[dict], list[dict]]:
    """T-056（B）：确定性消解术语命中冲突，返回 ``(kept_records, warnings)``。

    规则（同 DESIGN §5.18，**任何情况不抛错**）：
    1. same-span（``(start, end)`` 相同）且 term 集合 >1 -> 保留 term 字典序
       首个；2. 严格包含（含 same-span 外的包含关系）与 3. 部分重叠 -> 保留
       token 跨度 ``end-start`` 最长者（并列取 start 更小者，再并列回规则 1
       的 term 字典序）；被丢弃命中各并入一条 ``term_conflict`` warning。
    实现为“最长优先”贪心：排序键 ``(-跨度, start, term)`` 唯一确定保留集合。
    """
    if not records:
        return [], []
    ordered = sorted(records, key=lambda item: (
        item["start"] - item["end"], item["start"], str(item["term"])))
    kept: list[dict] = []
    conflicts: dict[tuple, list[dict]] = {}
    for record in ordered:
        keeper = next((other for other in kept
                       if record["start"] < other["end"]
                       and other["start"] < record["end"]), None)
        if keeper is None:
            kept.append(record)
            continue
        conflicts.setdefault(
            (keeper["start"], keeper["end"], keeper["term"]), []).append(record)
    kept.sort(key=lambda item: (item["start"], item["end"], str(item["term"])))
    warnings = [_term_conflict_warning(
        item, conflicts[(item["start"], item["end"], item["term"])])
        for item in kept
        if (item["start"], item["end"], item["term"]) in conflicts]
    return kept, warnings


# 旧名别名（T-056 前的 ``_term_conflicts`` 调用/文档仍可解析）。
_term_conflicts = _resolve_term_records


_NUMBER_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40,
    "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
    # T-027 频次副词：once before / at once / twice / thrice 都是数量 1/2/3。
    # 按 token 词面全词匹配（见 _english_numeric_occurrences 的 re.sub），
    # once-over 等复合词归一为 onceover，不会命中，故不误伤。
    "once": 1, "twice": 2, "thrice": 3,
}
_ORDINAL_WORDS = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
    "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10,
    "eleventh": 11, "twelfth": 12, "thirteenth": 13, "fourteenth": 14,
    "fifteenth": 15, "sixteenth": 16, "seventeenth": 17,
    "eighteenth": 18, "nineteenth": 19, "twentieth": 20,
}
_SCALES = {"hundred": 100, "thousand": 1000, "million": 1_000_000,
           "billion": 1_000_000_000}
_ZH_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3,
              "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_ZH_SMALL = {**_ZH_DIGITS, "十": 10, "百": 100, "千": 1000}
_DIGIT_RE = re.compile(
    r"(?<![A-Za-z0-9_])[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?"
    r"(?![A-Za-z0-9_])")
_ZH_NUM_RE = re.compile(r"[零〇一二两三四五六七八九十百千万亿]+")
# 仅裸“一”后接有限量词时视为弱单数项；不能据此放宽其他中文数字。
_ZH_SINGULAR_CLASSIFIERS = frozenset(
    "个台辆张纸条本根支只匹头口件把柄颗粒串滴杯瓶罐盒袋包箱"
    "篮筐碟盘碗筷勺壶锅盆桶缸架部首幅面旗朵束株棵座栋幢间扇门窗"
    "墙段节片块次回遍趟顿场局轮步招式项款种样类等级层楼列排组套"
    "批份名位页句章出双打")


def _canonical_number(value: Decimal | int) -> str:
    number = value if isinstance(value, Decimal) else Decimal(value)
    if number == 0:
        return "0"
    text = format(number, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _parse_scaled(words: list[str]) -> int:
    total = 0
    current = 0
    for word in words:
        if word == "and":
            continue
        if word in _SCALES:
            scale = _SCALES[word]
            if scale == 100:
                current = max(1, current) * 100
            else:
                total += max(1, current) * scale
                current = 0
        else:
            current += _NUMBER_WORDS[word]
    return total + current


def _parse_zh_numeral(text: str) -> int:
    if not text:
        raise ValueError("空中文数字")
    if len(text) == 1:
        if text in _ZH_DIGITS:
            return _ZH_DIGITS[text]
        # 单字十/百/千（十分、十年、数十、百分之五十等）：缺省系数 1。
        # 万/亿单字语义不确定，仍按未知拒绝，不扩权。
        if text in _ZH_SMALL:
            return _ZH_SMALL[text]
        raise ValueError(f"未知中文数字字符: {text}")
    if all(char in _ZH_DIGITS for char in text):
        return int("".join(str(_ZH_DIGITS[char]) for char in text))
    total = 0
    section = 0
    number = 0
    for char in text:
        if char in _ZH_DIGITS:
            number = _ZH_DIGITS[char]
        elif char in _ZH_SMALL:
            unit = _ZH_SMALL[char]
            if unit == 10:
                section += (number or 1) * 10
            else:
                section += (number or 1) * unit
            number = 0
        elif char in ("万", "亿"):
            unit = 10_000 if char == "万" else 100_000_000
            total += (section + number or 1) * unit
            section = 0
            number = 0
        else:
            raise ValueError(f"未知中文数字字符: {char}")
    return total + section + number


def _english_numeric_occurrences(tokens: list[dict]) -> list[dict]:
    out: list[dict] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        raw = token["text"].strip(".,;:!?()[]{}")
        if _DIGIT_RE.fullmatch(raw):
            try:
                value = Decimal(raw.rstrip("%").replace(",", ""))
            except InvalidOperation as exc:
                raise TranslationError(f"数字无法归一: {raw}") from exc
            out.append({"value": _canonical_number(value), "raw": raw,
                        "start": token["char_start"], "end": token["char_end"],
                        "token_start": index, "token_end": index + 1,
                        "cue_id": token["cue_id"], "kind": "digit"})
            index += 1
            continue
        word = re.sub(r"[^A-Za-z]", "", raw).casefold()
        if word not in _NUMBER_WORDS and word not in _ORDINAL_WORDS:
            index += 1
            continue
        start = index
        words = [word]
        index += 1
        while index < len(tokens):
            candidate = re.sub(r"[^A-Za-z]", "", tokens[index]["text"]).casefold()
            if candidate in _NUMBER_WORDS or candidate in _ORDINAL_WORDS \
                    or candidate in _SCALES:
                words.append(candidate)
                index += 1
            elif candidate == "and" and index + 1 < len(tokens):
                following = re.sub(
                    r"[^A-Za-z]", "", tokens[index + 1]["text"]).casefold()
                if following in _NUMBER_WORDS or following in _ORDINAL_WORDS \
                        or following in _SCALES:
                    words.append(candidate)
                    index += 1
                else:
                    break
            else:
                break
        values = [_ORDINAL_WORDS.get(w, _NUMBER_WORDS.get(w)) for w in words
                  if w != "and"]
        if any(w in _SCALES for w in words):
            parsed = [_parse_scaled(words)]
        elif values and values[0] < 20 and any(value >= 20 for value in values):
            # 课程口述数字：five twenty one -> 5 与 21 -> 521。
            tens_at = next(index for index, value in enumerate(values) if value >= 20)
            prefix = "".join(str(value) for value in values[:tens_at])
            tail_words = [word for word in words if word != "and"][tens_at:]
            parsed = [int(prefix + str(_parse_scaled(tail_words)))]
        elif values and values[0] >= 20 and all(value < 10 for value in values[1:]):
            parsed = [_parse_scaled(words)]  # twenty one -> 21
        else:
            parsed = values
        for value in parsed:
            out.append({"value": _canonical_number(value),
                        "raw": " ".join(words),
                        "start": tokens[start]["char_start"],
                        "end": tokens[index - 1]["char_end"],
                        "token_start": start, "token_end": index,
                        "cue_id": tokens[start]["cue_id"], "kind": "word"})
    return out


def numeric_occurrences(text: str) -> list[dict]:
    """提取数字语义值及区间；裸“一+量词”额外标记为弱单数项。"""
    out: list[dict] = []
    for match in _DIGIT_RE.finditer(text):
        raw = match.group(0)
        try:
            value = Decimal(raw.rstrip("%").replace(",", ""))
        except InvalidOperation:
            continue
        out.append({"value": _canonical_number(value), "raw": raw,
                    "start": match.start(), "end": match.end(), "kind": "digit"})
    for match in _ZH_NUM_RE.finditer(text):
        raw = match.group(0)
        # 确定性排除非数量义固定表达，避免把“另一台/一些/一旦/一起/一并/一直”误当数字。
        if raw == "一" and (
                (match.start() > 0 and text[match.start() - 1] in "另同每")
                or text[match.end():match.end() + 1] in (
                    "些", "旦", "时", "向", "起", "并", "直")):
            continue
        try:
            value = _parse_zh_numeral(raw)
        except ValueError:
            continue
        occurrence = {"value": _canonical_number(value), "raw": raw,
                      "start": match.start(), "end": match.end(), "kind": "zh"}
        if raw == "一" and text[match.end():match.end() + 1] in _ZH_SINGULAR_CLASSIFIERS:
            occurrence["weak"] = True
        out.append(occurrence)
    out.sort(key=lambda item: (item["start"], item["end"]))
    return out


def _normalized_with_positions(text: str, *, casefold: bool) -> tuple[str, list[int]]:
    chars: list[str] = []
    positions: list[int] = []
    for index, char in enumerate(text):
        if char.isspace():
            continue
        chars.append(char.casefold() if casefold else char)
        positions.append(index)
    return "".join(chars), positions


def _literal_matches(text: str, literal: str, *, casefold: bool) -> list[tuple[int, int]]:
    if not literal:
        return []
    haystack, positions = _normalized_with_positions(text, casefold=casefold)
    needle, _ = _normalized_with_positions(literal, casefold=casefold)
    if not needle:
        return []
    matches: list[tuple[int, int]] = []
    start = haystack.find(needle)
    while start >= 0:
        end = start + len(needle) - 1
        matches.append((positions[start], positions[end] + 1))
        start = haystack.find(needle, start + 1)
    return matches


def _number_value_key(value: str) -> tuple:
    """告警确定性排序键：先按数值，再按规范化字符串回退。"""
    try:
        return (0, Decimal(value), "")
    except InvalidOperation:
        return (1, Decimal(0), value)


def _occurrence_hits(occurrences: list[dict], start: int = 0) -> list[str]:
    """命中片段原文（规范化值已按出现序分组，取多余/缺失侧）。"""
    return [item["raw"] for item in occurrences[start:]]


def _match_number_occurrences(unit: SemanticUnit, zh_text: str
                              ) -> tuple[list[tuple[dict, dict]], list[dict]]:
    """T-030 多重集口径 + T-033 检测告警、不阻断。

    仍按 (value, count) 多重集比较（不看出现顺序，解析口径与 T-030 一致），
    但结果只生成告警条目，不抛 ``TranslationError``、不置 ``number_sequence``
    失败、不触发重试。三类口径固定：``missing``（源有译无）、``extra``（译文
    多出，含无源数字与“一场”类冠词译法）、``count``（两侧都有但译方次数
    不足），同一 value 只出一条。

    锚仍只对 ``min(源次数, 译次数)`` 配对（同值第 k 次源出现配第 k 次目标
    出现），多余项不产生锚、不参与锚序。``extra`` 命中裸“一+既有量词表”时
    只作信息标注 ``singular_article``，不改变告警是否存在。
    """
    source_numbers = unit.numeric_occurrences
    target_numbers = numeric_occurrences(zh_text)
    source_sequence = [item["value"] for item in source_numbers]
    translated_sequence = [item["value"] for item in target_numbers]
    source_counts = Counter(source_sequence)
    translated_counts = Counter(translated_sequence)
    source_by_value: dict[str, list[dict]] = {}
    for item in source_numbers:
        source_by_value.setdefault(item["value"], []).append(item)
    target_by_value: dict[str, list[dict]] = {}
    for item in target_numbers:
        target_by_value.setdefault(item["value"], []).append(item)
    warnings: list[dict] = []
    for value in sorted(set(source_counts) | set(translated_counts),
                        key=_number_value_key):
        source_count = source_counts.get(value, 0)
        translated_count = translated_counts.get(value, 0)
        if source_count > 0 and translated_count == 0:
            kind = "missing"
        elif translated_count > source_count:
            # 译文多出的数字（含无源数字、冠词译法“一场”）一律记 extra。
            kind = "extra"
        elif source_count > translated_count > 0:
            kind = "count"
        else:
            continue
        paired = min(source_count, translated_count)
        if kind == "missing":
            hits = _occurrence_hits(source_by_value[value])
        elif kind == "extra":
            hits = _occurrence_hits(target_by_value[value], paired)
        else:
            hits = _occurrence_hits(source_by_value[value], paired)
        warning = {
            "type": kind, "value": value,
            "source_count": source_count, "translated_count": translated_count,
            "source_sequence": list(source_sequence),
            "translated_sequence": list(translated_sequence),
            "hits": hits,
        }
        if kind == "extra":
            # 只作信息标注：弱单数不吞告警，也不作放行凭据。
            warning["singular_article"] = any(
                item.get("weak") for item in target_by_value[value][paired:])
        warnings.append(warning)
    matches: list[tuple[dict, dict]] = []
    used: dict[str, int] = {}
    for source in source_numbers:
        value = source["value"]
        ordinal = used.get(value, 0)
        if ordinal >= translated_counts.get(value, 0):
            continue  # 多余源出现不产生锚、不参与锚序
        used[value] = ordinal + 1
        matches.append((source, target_by_value[value][ordinal]))
    return matches, warnings


NUMBER_WARNINGS_SCHEMA_VERSION = 1
NUMBER_WARNING_TYPES = ("missing", "extra", "count")
_TYPE_RANK = {name: rank for rank, name in enumerate(NUMBER_WARNING_TYPES)}


def number_warning_record(unit_id: str, attempt: int, warning: dict) -> dict:
    """把单条数字告警拼成审计条目（结构由 T-033 冻结契约 §3 固定）。"""
    record = {"unit_id": unit_id, "attempt": int(attempt)}
    for key in ("type", "value", "source_count", "translated_count",
                "source_sequence", "translated_sequence", "hits"):
        if key in warning:
            record[key] = warning[key]
    if "singular_article" in warning:
        record["singular_article"] = bool(warning["singular_article"])
    return record


def _warning_sort_key(item: dict) -> tuple:
    return (str(item.get("unit_id")), int(item.get("attempt", 1)),
            _TYPE_RANK.get(str(item.get("type")), len(_TYPE_RANK)),
            _number_value_key(str(item.get("value", "0"))))


def write_number_warnings(path, unit_id: str | None = None, attempt: int = 1,
                          warnings: list[dict] | None = None, *,
                          records: list[dict] | None = None) -> dict:
    """T-033 审计：``<translate>/warnings.json`` 按 attempt 追加、确定性排序。

    同一 (unit_id, attempt) 重放时替换旧记录，保证同输入重跑条目一致。
    """
    path = Path(path)
    pending = list(records or [])
    pending.extend(number_warning_record(unit_id, attempt, warning)
                   for warning in (warnings or []))
    replaced = {(item["unit_id"], item["attempt"]) for item in pending}
    merged: dict[tuple, dict] = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
        for item in (data.get("items") or []) if isinstance(data, dict) else []:
            if not isinstance(item, dict) or "type" not in item:
                continue
            key = (item.get("unit_id"), int(item.get("attempt", 1)))
            if key in replaced:
                continue
            merged[(item.get("unit_id"), key[1], item["type"], item.get("value"))] = item
    for item in pending:
        merged[(item["unit_id"], item["attempt"], item["type"], item["value"])] = item
    items = sorted(merged.values(), key=_warning_sort_key)
    unit_ids = sorted({str(item["unit_id"]) for item in items})
    payload = {
        "schema_version": NUMBER_WARNINGS_SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "unit_id": unit_ids[0] if len(unit_ids) == 1 else None,
        "items": items,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    os.replace(temporary, path)
    return payload


def validate_terms(unit: SemanticUnit, zh_text: str) -> tuple[list[dict], list[dict]]:
    """术语命中校验（T-056：全部降级为 warning + record_only，只记录不中止）。

    次数匹配时术语锚照常产出并参与回映射；次数不一致的术语**不产出锚**，
    该术语的回映射退化为数字/字面/cue 边界投影（DESIGN §5.18 预期宽容行为）。
    """
    violations: list[dict] = []
    anchors: list[dict] = []
    for term in unit.terms:
        source = [item for item in unit.term_occurrences if item["term"] == term["term"]]
        policy = term["policy"]
        if policy == "translate":
            variants = [part.strip() for part in str(term["zh"]).split("/") if part.strip()]
            if not variants:
                violations.append(_record_only(_violation(
                    unit.unit_id, "term_zh",
                    f"术语 {term['term']} 无规定译名")))
                continue
            matches = sorted({match for variant in variants
                              for match in _literal_matches(zh_text, variant, casefold=False)})
        elif policy == "keep":
            matches = _literal_matches(zh_text, str(term["term"]), casefold=True)
        else:
            violations.append(_record_only(_violation(
                unit.unit_id, "term_policy",
                f"术语 {term['term']} policy={policy!r}")))
            continue
        if len(matches) != len(source):
            violations.append(_record_only(_violation(
                unit.unit_id, "term_keep" if policy == "keep" else "term_zh",
                f"术语 {term['term']} 次数不一致: 源 {len(source)}, 译 {len(matches)}",
                term=term["term"], expected=len(source), actual=len(matches))))
            continue
        for occurrence, (start, end) in zip(sorted(source, key=lambda item: item["start"]), matches):
            anchors.append({
                "kind": "term", "term": occurrence["term"], "policy": policy,
                "source_start": occurrence["source_start"],
                "source_end": occurrence["source_end"],
                "token_start": occurrence["token_start"],
                "token_end": occurrence["token_end"],
                "cue_id": occurrence["cue_id"], "target_start": start, "target_end": end,
            })
    return violations, anchors


def _visible_relative_position(text: str, pos: int) -> float:
    """按非空白字符计算的相对位置，用于判断源/译提示锚是否配歪。"""
    total = sum(1 for char in text if not char.isspace())
    if total <= 0:
        return 0.0
    before = sum(1 for char in text[:pos] if not char.isspace())
    return before / total


def _plausible_number_hint(unit: SemanticUnit, hint: dict, zh_text: str) -> bool:
    """数字提示锚的位置常识：源 20% 配译 90% 这类明显错位直接降级。"""
    src_rel = _visible_relative_position(unit.en_text, hint["source_start"])
    tgt_rel = _visible_relative_position(zh_text, hint["target_start"])
    return abs(src_rel - tgt_rel) <= _NUMBER_HINT_POSITION_TOLERANCE


def _severe_english_chinese_imbalance(unit: SemanticUnit, text: str,
                                      boundaries: list[int]) -> bool:
    """检测「长英文只配到 1～2 个汉字」的极端失衡。

    只针对译文总长度足够、且至少一个 cue 英文不短而中文几乎为空的单元；
    这是「113 字符英文只分到 3 个汉字」在压缩侧触发 C07 的直接源头。
    """
    if len(unit.cues) <= 1 or len(boundaries) != len(unit.cues) + 1:
        return False
    visible = [0]
    running = 0
    for char in text:
        if not char.isspace():
            running += 1
        visible.append(running)
    if visible[-1] < _IMBALANCE_MIN_ZH_VISIBLE:
        return False
    for cue, start, end in zip(unit.cues, boundaries, boundaries[1:]):
        en_visible = sum(1 for line in cue.en_lines for char in line
                         if not char.isspace())
        zh_visible = visible[end] - visible[start]
        if (en_visible >= _IMBALANCE_EN_MIN_VISIBLE
                and zh_visible <= _IMBALANCE_ZH_MAX_VISIBLE):
            return True
    return False


def _project_boundary(unit: SemanticUnit, boundary: int, target_len: int) -> int:
    """源 cue/token 余量投影出的确定性切点（T-066 无锚点兜底口径）。"""
    counts = [sum(token["cue_id"] == cue.cue_id for token in unit.tokens)
              for cue in unit.cues]
    total = sum(counts)
    if total <= 0:
        return 0
    used = sum(counts[:boundary + 1])
    return (target_len * used + total // 2) // total


def _allocate_boundary(unit: SemanticUnit, boundary: int, anchors: list[dict],
                       target_len: int,
                       warnings: list[dict] | None = None) -> int:
    """由最近锚点、源 token 余量和目标字符区间唯一计算 cue 切点。

    T-066：两侧都没有可用锚点时不再使单元失败——只追加一条
    ``unmappable`` warning + record_only，切点退化为源 cue/token 边界投影
    （``_project_boundary``，与 ``_ratio_boundaries`` 同口径）。
    """
    cue_end = boundary + 1
    left_ids = {item.cue_id for item in unit.cues[:cue_end]}
    right_ids = {item.cue_id for item in unit.cues[cue_end:]}
    left = [anchor for anchor in anchors if anchor["cue_id"] in left_ids]
    right = [anchor for anchor in anchors if anchor["cue_id"] in right_ids]
    left_anchor = max(left, key=lambda item: (item["target_end"], item["source_end"]),
                      default=None)
    right_anchor = min(right, key=lambda item: (item["target_start"], item["source_start"]),
                       default=None)
    if left_anchor is None and right_anchor is None:
        projected = _project_boundary(unit, boundary, target_len)
        if warnings is not None:
            warnings.append(_record_only(_violation(
                unit.unit_id, "unmappable",
                f"cue {unit.cues[boundary].cue_id}/"
                f"{unit.cues[boundary + 1].cue_id} 无可用锚点，"
                f"切点退化为 cue 边界投影 {projected}")))
        return projected
    token_counts = {cue.cue_id: sum(t["cue_id"] == cue.cue_id for t in unit.tokens)
                    for cue in unit.cues}
    cue_token_end = sum(token_counts[item.cue_id] for item in unit.cues[:cue_end])
    if left_anchor is not None and left_anchor["token_end"] > cue_token_end:
        # 跨 cue 术语确定性归因到起点 cue，目标切点紧随完整锚点。
        return left_anchor["target_end"]
    if left_anchor is None:
        leading = [item for item in unit.cues if item.cue_id <= right_anchor["cue_id"]]
        total = sum(token_counts[item.cue_id] for item in leading)
        used = sum(token_counts[item.cue_id] for item in unit.cues[:cue_end])
        span = right_anchor["target_start"]
        return (span * used + total // 2) // total if total else 0
    if right_anchor is None:
        trailing = [item for item in unit.cues if item.cue_id >= left_anchor["cue_id"]]
        total = sum(token_counts[item.cue_id] for item in trailing)
        used = sum(token_counts[item.cue_id] for item in unit.cues[cue_end:]
                   if item.cue_id >= left_anchor["cue_id"])
        span = target_len - left_anchor["target_end"]
        return left_anchor["target_end"] + (
            (span * used + total // 2) // total if total else 0)
    start = left_anchor["target_end"]
    end = right_anchor["target_start"]
    left_count = max(0, cue_token_end - left_anchor["token_end"])
    right_count = max(0, right_anchor["token_start"] - cue_token_end)
    total = left_count + right_count
    if total == 0:
        return start
    return start + ((end - start) * left_count + total // 2) // total


def _literal_source_anchors(unit: SemanticUnit, text: str) -> list[dict]:
    """可选精确文字锚：混合大小写专名/全大写缩写，不做 fuzzy 匹配。

    只有源中每次出现都能在译文中精确找到同次数时才启用；找不到则忽略，
    由源 token/cue 边界投影保证仍可确定性映射。
    """
    candidates: dict[str, list[tuple[int, dict]]] = {}
    for position, token in enumerate(unit.tokens):
        raw = token["text"].strip(".,;:!?()[]{}")
        if len(raw) < 2 or not any(char.isupper() for char in raw):
            continue
        if not raw.isupper() and not any(char.isupper() for char in raw[1:]):
            continue
        candidates.setdefault(raw.casefold(), []).append((position, token))
    anchors: list[dict] = []
    for entries in candidates.values():
        matches = _literal_matches(text, entries[0][1]["text"], casefold=True)
        if len(matches) != len(entries):
            continue
        for (position, token), (start, end) in zip(entries, matches):
            anchors.append({
                "kind": "literal", "value": token["text"],
                "source_start": token["char_start"], "source_end": token["char_end"],
                "token_start": position, "token_end": position + 1,
                "cue_id": token["cue_id"], "target_start": start, "target_end": end,
            })
    return anchors


def _splits_ascii_word(text: str, cut: int) -> bool:
    return (0 < cut < len(text) and text[cut - 1].isascii()
            and text[cut].isascii()
            and (text[cut - 1].isalnum() or text[cut].isalnum()))


def _adjust_cut(text: str, cut: int, low: int, high: int) -> int:
    """确定性收敛切点到 [low, high]，并尽量不切断 ASCII 专名/数字。

    先右移到该 ASCII 词末尾；越界则左移到词首；都不可行时保留计算切点。
    """
    if high < low:
        high = low
    cut = min(max(cut, low), high)
    if not _splits_ascii_word(text, cut):
        return cut
    forward = cut
    while forward < len(text) and text[forward].isascii() and text[forward].isalnum():
        forward += 1
    if forward <= high:
        return forward
    backward = cut
    while (backward > low and text[backward - 1].isascii()
           and text[backward - 1].isalnum()):
        backward -= 1
    if backward > low:
        return backward
    return cut


def _ratio_boundaries(unit: SemanticUnit, target_len: int, text: str) -> list[int]:
    """无硬锚时以源 cue/token 边界投影唯一分配目标字符区间。"""
    counts = [sum(token["cue_id"] == cue.cue_id for token in unit.tokens)
              for cue in unit.cues]
    total = sum(counts)
    if total <= 0:
        raise TranslationError("源 token 为空，无法映射", violations=[
            _violation(unit.unit_id, "unmappable", "源 token 数为 0")])
    boundaries = [0]
    used = 0
    for index, count in enumerate(counts[:-1]):
        used += count
        cut = (target_len * used + total // 2) // total
        boundaries.append(_adjust_cut(
            text, cut, boundaries[-1] + 1, target_len - (len(counts) - 1 - index)))
    boundaries.append(target_len)
    return boundaries


def _merge_anchor_targets(unit: SemanticUnit, group: list[dict],
                          violations: list[dict]) -> list[dict]:
    """同一目标区间的锚合并为一条（保留先出现的源位置）。

    cue 归属冲突（如两术语规定同一译文，使命中落在同一目标锚但归属不同
    cue）只记 ``level="warning"`` + ``record_only``（Lead 裁定：作业不得
    因术语表质量而死），后到锚丢弃、由源 cue/token 边界投影兜底。
    """
    merged: dict[tuple[int, int], dict] = {}
    for anchor in sorted(group, key=lambda item: (item["source_start"],
                                                  item["source_end"],
                                                  item["target_start"])):
        key = (anchor["target_start"], anchor["target_end"])
        if key in merged:
            previous = merged[key]
            if previous["cue_id"] != anchor["cue_id"]:
                violations.append(_record_only(_violation(
                    unit.unit_id, "unmappable", "同一目标锚归属冲突")))
                continue
            previous["source_start"] = min(previous["source_start"], anchor["source_start"])
            previous["source_end"] = max(previous["source_end"], anchor["source_end"])
            previous["token_start"] = min(previous["token_start"], anchor["token_start"])
            previous["token_end"] = max(previous["token_end"], anchor["token_end"])
            previous.setdefault("kinds", []).append(anchor["kind"])
        else:
            merged[key] = {**anchor, "kinds": [anchor["kind"]]}
    return sorted(merged.values(), key=lambda item: item["target_start"])


def _gate_term_anchor_order(unit: SemanticUnit, anchors: list[dict],
                            violations: list[dict]) -> None:
    """术语锚跨目标/源序的乱序与重叠只记录（T-056（C）同口径宽容化）。

    中文常把术语提前（如 ``addressing in data centers`` → ``数据中心的寻址``），
    目标序与源序天然不一致；此处一律记 ``level="warning"`` + ``record_only``，
    不进入整体重试驱动集、不中止单元/作业，由源 token/cue 边界投影兜底。
    """
    previous: dict | None = None
    for anchor in anchors:
        if previous is not None and anchor["target_start"] < previous["target_end"]:
            violations.append(_record_only(_violation(unit.unit_id, "unmappable",
                                                      "目标锚点相互重叠")))
        if previous is not None and anchor["source_start"] < previous["source_start"]:
            violations.append(_record_only(_violation(unit.unit_id, "unmappable",
                                                      "目标锚点顺序与源序冲突")))
        previous = anchor


def _attach_hint_anchors(unit: SemanticUnit, chain: list[dict], hints: list[dict],
                         violations: list[dict]) -> tuple[list[dict], list[dict]]:
    """整组接入数字/字面提示锚：整组与源序一致才启用，否则整组降级。

    T-030：数字锚只是确定性位置提示，不得单独触发乱序/重叠失败。任一提示锚
    破坏源序单调或与已接入锚重叠时，整组降级为提示（确定性、可审计），由术语
    锚与源 cue/token 边界投影兜底。字面锚与术语锚冲突同样只记
    ``level="warning"`` + ``record_only``（T-056（C）同口径），不再受控失败。
    """
    trial = [{**item, "kinds": list(item.get("kinds", [item["kind"]]))}
             for item in chain]
    demoted: list[dict] = []
    for hint in sorted(hints, key=lambda item: (item["source_start"],
                                                item["source_end"],
                                                item["target_start"])):
        twin = next((item for item in trial
                     if (item["target_start"], item["target_end"])
                     == (hint["target_start"], hint["target_end"])), None)
        if twin is not None:
            if twin["cue_id"] != hint["cue_id"]:
                if hint["kind"] == "literal" and "term" in twin.get("kinds", []):
                    violations.append(_record_only(_violation(
                        unit.unit_id, "unmappable", "目标锚点相互重叠")))
                else:
                    demoted.append({**hint, "reason": "target_anchor_conflict"})
                continue
            twin["source_start"] = min(twin["source_start"], hint["source_start"])
            twin["source_end"] = max(twin["source_end"], hint["source_end"])
            twin["token_start"] = min(twin["token_start"], hint["token_start"])
            twin["token_end"] = max(twin["token_end"], hint["token_end"])
            twin.setdefault("kinds", []).append(hint["kind"])
            continue
        position = 0
        while position < len(trial) and (
                trial[position]["source_start"],
                trial[position]["source_end"]) <= (hint["source_start"],
                                                   hint["source_end"]):
            position += 1
        left = trial[position - 1] if position > 0 else None
        right = trial[position] if position < len(trial) else None
        conflict = []
        if left is not None and hint["target_start"] < left["target_end"]:
            conflict.append(left)
        if right is not None and hint["target_end"] > right["target_start"]:
            conflict.append(right)
        if conflict:
            if hint["kind"] == "literal" and any(
                    "term" in item.get("kinds", []) for item in conflict):
                violations.append(_record_only(_violation(
                    unit.unit_id, "unmappable", "目标锚点顺序与源序冲突")))
            else:
                demoted.append({**hint, "reason": "source_order"})
            continue
        trial.insert(position, {**hint, "kinds": [hint["kind"]]})
    if demoted:
        return list(chain), demoted
    return trial, demoted


def cue_line_budget(cue, cfg: dict) -> dict:
    """单个源 cue 的中文显示预算（T-033 唯一口径）。

    ``cap`` 是“行宽与语速取小”的每 cue 中文字数上限：

    - 行宽 cap：``lines × split.zh_max_chars_per_line``。可用行数沿用
      ``_fold_fragment`` 既有口径（en 2 行 -> 1 行、en 1 行 -> 2 行、其余
      0 行），并与 ``split.total_max_lines`` 取小；
    - 语速 cap：``floor(split.zh_cps_max × duration)``。

    超短 cue（``duration < 1 / zh_cps_max``，如 0.08s）物理上不可能达到
    ``zh_cps_max``，按行宽 cap 显示并由校验器记 ``zh_cps_exempt`` warning；
    其余 cue 一律取两者较小值，绝不静默放宽正常 cue。时长无效
    （``duration <= 0``）时 ``cps_cap=0``、``duration_valid=False``，``cap``
    归 0 交给校验器报错。

    T-048 v2：``soft_cap`` 是 cap 之上的确定性宽容带上限，
    ``soft_cap = min(line_cap, cap + max(2, ceil(0.2×cap)))``（纯整数算术），
    恒 ``<= line_cap``；``duration <= 0`` 时不给无效时长开宽容带（``soft_cap
    = 0``），``cps_exempt`` 时 ``cap = line_cap`` 故 ``soft_cap = line_cap``。
    """
    zh_max = int(_cfg_value(cfg, "split", "zh_max_chars_per_line"))
    total_max_lines = int(_cfg_value(cfg, "split", "total_max_lines"))
    cps_max = float(_cfg_value(cfg, "split", "zh_cps_max"))
    en_lines = len(cue.en_lines)
    lines = 1 if en_lines == 2 else 2 if en_lines == 1 else 0
    lines = max(0, min(lines, total_max_lines - en_lines))
    line_cap = lines * zh_max
    duration = max(0.0, float(cue.end) - float(cue.start))
    duration_valid = duration > 0
    cps_cap = int(math.floor(cps_max * duration + 1e-9)) if duration_valid else 0
    cps_exempt = duration_valid and cps_cap < 1
    cap = line_cap if cps_exempt else min(line_cap, cps_cap)
    soft_cap = (0 if not duration_valid
                else min(line_cap, cap + max(2, (cap + 4) // 5)))
    return {"cue_id": cue.cue_id, "en_lines": en_lines, "lines": lines,
            "cap": cap, "soft_cap": soft_cap,
            "zh_max_chars_per_line": zh_max, "line_cap": line_cap,
            "duration": duration, "duration_valid": duration_valid,
            "cps_max": cps_max, "cps_cap": cps_cap, "cps_exempt": cps_exempt}


def unit_line_budget(unit: SemanticUnit, cfg: dict) -> dict:
    """T-033 唯一显示预算口径（行宽 + 语速）：Σcap 与逐 cue 明细。

    ``total_cap`` = Σ 有效 cap（行宽与语速取小）；``total_line_cap`` 只汇总
    行宽部分，供审计区分“行宽放得下但语速放不下”的情形。``exempt_cue_ids``
    列出物理上达不到 ``zh_cps_max`` 的超短 cue。T-048 v2 另汇总
    ``cue_soft_caps``（与 ``cue_ids`` 同序）与 ``total_soft_cap``（宽容带目标）。
    ``translate.py`` / ``translate_validate.py`` 只调用本函数或
    ``cue_line_budget``，不另设常量、不复制行宽 20/1–2 行/宽容带口径。
    """
    entries = [cue_line_budget(cue, cfg) for cue in unit.cues]
    return {
        "zh_max_chars_per_line": entries[0]["zh_max_chars_per_line"] if entries
        else int(_cfg_value(cfg, "split", "zh_max_chars_per_line")),
        "cps_max": entries[0]["cps_max"] if entries
        else float(_cfg_value(cfg, "split", "zh_cps_max")),
        "cue_ids": [item["cue_id"] for item in entries],
        "cue_lines": [item["lines"] for item in entries],
        "cue_caps": [item["cap"] for item in entries],
        "cue_soft_caps": [item["soft_cap"] for item in entries],
        "cue_line_caps": [item["line_cap"] for item in entries],
        "cue_cps_caps": [item["cps_cap"] for item in entries],
        "cue_durations": [item["duration"] for item in entries],
        "cue_cps_exempt": [item["cps_exempt"] for item in entries],
        "exempt_cue_ids": [item["cue_id"] for item in entries
                           if item["cps_exempt"]],
        "total_lines": sum(item["lines"] for item in entries),
        "total_cap": sum(item["cap"] for item in entries),
        "total_soft_cap": sum(item["soft_cap"] for item in entries),
        "total_line_cap": sum(item["line_cap"] for item in entries),
        "cues": entries,
    }


def _visible_len(text: str) -> int:
    return len("".join(text.split()))


def _budget_violation(unit: SemanticUnit, text: str, budget: dict, *,
                      reason: str, deficit: int,
                      blocked_cue_ids: list[int]) -> dict:
    entries = budget["cues"]
    return _violation(
        unit.unit_id, "zh_line_budget_infeasible", reason,
        total_visible=_visible_len(text),
        total_cap=budget["total_cap"],
        total_soft_cap=budget["total_soft_cap"],
        total_line_cap=budget["total_line_cap"],
        cue_caps={str(item["cue_id"]): item["cap"] for item in entries},
        cue_soft_caps={str(item["cue_id"]): item["soft_cap"]
                       for item in entries},
        cue_line_caps={str(item["cue_id"]): item["line_cap"] for item in entries},
        cue_cps_caps={str(item["cue_id"]): item["cps_cap"] for item in entries},
        cue_durations={str(item["cue_id"]): round(item["duration"], 3)
                       for item in entries},
        cue_cps_exempt={str(item["cue_id"]): item["cps_exempt"]
                        for item in entries},
        exempt_cue_ids=list(budget["exempt_cue_ids"]),
        cue_lines={str(item["cue_id"]): item["lines"] for item in entries},
        deficit=deficit,
        blocked_cue_ids=blocked_cue_ids)


def _boundary_window(unit: SemanticUnit, anchors: list[dict], index: int,
                     text_len: int) -> tuple[int, int]:
    """内部切点的锚许可区间：不切开锚目标区间，且后续 cue 各留 1 字。"""
    count = len(unit.cues)
    left_ids = {cue.cue_id for cue in unit.cues[:index + 1]}
    right_ids = {cue.cue_id for cue in unit.cues[index + 1:]}
    low, high = 1, text_len - (count - 1 - index)
    for anchor in anchors:
        if anchor["cue_id"] in left_ids:
            low = max(low, anchor["target_end"])
        elif anchor["cue_id"] in right_ids:
            high = min(high, anchor["target_start"])
    return low, high


def _preferred_boundary(text: str, cut: int) -> bool:
    """标点/空白边界优先（确定性偏好，不改变可行性）。"""
    if cut <= 0 or cut >= len(text):
        return True
    return text[cut - 1].isspace() or text[cut].isspace() \
        or text[cut - 1] in "，。；：！？、,.!?;:" or text[cut] in "，。；：！？、,.!?;:"


def _balanced_boundaries(unit: SemanticUnit, text: str, anchors: list[dict],
                         caps: list[int], initial: list[int], *,
                         soft_caps: list[int] | None = None
                         ) -> tuple[list[int] | None, dict]:
    """T-033/T-048v2 二次均衡：超 ``soft_cap`` 的段向相邻余量段平移切点。

    ``caps`` 是**物理硬上限**（调用方传 ``budget["cue_line_caps"]``），
    ``soft_caps`` 是**均衡目标**（调用方传 ``budget["cue_soft_caps"]``）；
    ``soft_caps=None`` 时退化为 ``soft_caps = caps``（旧调用方/旧测试行为）。
    返回 (切点, 失败信息)。失败信息为空 dict 表示成功；否则至少含
    ``reason`` / ``deficit`` / ``blocked_cue_ids``。锚目标区间只在
    ``_boundary_window`` 的许可区间内移动，锚点自身位置从不移动。

    宽容带只放宽“是否接受”与“切点上限”：每段 <= ``soft_caps`` 时原样返回
    ``initial``（不移动切点）；越界才平移，且优先落在 ``soft_caps`` 内，只有
    剩余部分物理上必须超出软目标时才允许用到 ``caps``。仅 ``n > Σcaps`` 判
    不可行（D 档），``n <= Σcaps`` 一律切出合法段。

    ``n <= Σsoft_caps``（A/B 档）时额外把“后续每段 <= 软目标”作为预留约束，
    保证软目标内可放下的译文每段都落进 ``soft_caps``（否则末段会吃掉余数而
    假性越档）；该预留因锚窗口约束无解时按物理后缀和放宽，仍无解才失败。
    """
    count = len(unit.cues)
    text_len = len(text)
    targets = list(soft_caps) if soft_caps is not None else list(caps)
    if all(_visible_len(text[start:end]) <= target
           for start, end, target in zip(initial, initial[1:], targets)):
        return initial, {}
    visible_at = [0] * (text_len + 1)
    running = 0
    for position, char in enumerate(text):
        if not char.isspace():
            running += 1
        visible_at[position + 1] = running
    total_visible = visible_at[text_len]
    total_cap = sum(caps)
    if total_visible > total_cap:
        return None, {
            "reason": f"译文 {total_visible} 字 > 行宽/语速预算合计 {total_cap}",
            "deficit": total_visible - total_cap,
            "blocked_cue_ids": list(unit.source_cue_ids)}
    suffix_line = [0] * (count + 1)
    for index in range(count - 1, -1, -1):
        suffix_line[index] = suffix_line[index + 1] + caps[index]
    suffix_soft = [0] * (count + 1)
    for index in range(count - 1, -1, -1):
        suffix_soft[index] = suffix_soft[index + 1] + targets[index]
    prefix_line = [0] * (count + 1)
    for index in range(count):
        prefix_line[index + 1] = prefix_line[index] + caps[index]
    prefix_soft = [0] * (count + 1)
    for index in range(count):
        prefix_soft[index + 1] = prefix_soft[index] + targets[index]

    def solve(reserve: list[int], soft_target: bool
              ) -> tuple[list[int] | None, dict]:
        chosen = [0]
        previous_visible = 0
        for index in range(count - 1):
            low, high = _boundary_window(unit, anchors, index, text_len)
            low = max(low, chosen[-1] + 1)
            # 预留：后续每段至少 1 字且必须能在 reserve 后缀内落完。
            visible_low = max(total_visible - reserve[index + 1],
                              previous_visible + 1)
            visible_high = min(previous_visible + caps[index],
                               prefix_line[index + 1])
            if low > high or visible_low > visible_high:
                return None, {
                    "reason": f"cue {unit.cues[index].cue_id}/"
                              f"{unit.cues[index + 1].cue_id} 切点预算不可行",
                    "deficit": max(0, visible_low - visible_high),
                    "blocked_cue_ids": [unit.cues[index].cue_id,
                                        unit.cues[index + 1].cue_id]}
            # 优先软目标；软目标内无解时按物理上限兜底（C/D 档照常切分）。
            limit = visible_high
            if soft_target:
                visible_soft = min(previous_visible + targets[index],
                                   prefix_soft[index + 1])
                if visible_soft >= visible_low:
                    limit = visible_soft
            best: tuple[tuple, int] | None = None
            for position in range(low, high + 1):
                visible = visible_at[position]
                if visible < visible_low or visible > limit:
                    continue
                # 平移幅度优先（最小移动），其次标点/空白边界，同分歧取靠前。
                key = (1 if _splits_ascii_word(text, position) else 0,
                       abs(position - initial[index + 1]),
                       0 if _preferred_boundary(text, position) else 1,
                       position)
                if best is None or key < best[0]:
                    best = (key, position)
            if best is None:
                return None, {
                    "reason": f"cue {unit.cues[index].cue_id}/"
                              f"{unit.cues[index + 1].cue_id} 切点预算不可行",
                    "deficit": max(0, visible_low - limit),
                    "blocked_cue_ids": [unit.cues[index].cue_id,
                                        unit.cues[index + 1].cue_id]}
            chosen.append(best[1])
            previous_visible = visible_at[best[1]]
        chosen.append(text_len)
        return chosen, {}

    # 确定性尝试顺序：软目标+软预留 → 软目标+物理预留 → 纯物理上限。
    attempts: list[tuple[list[int], bool]] = []
    if total_visible <= sum(targets):
        attempts.append((suffix_soft, True))
    attempts.append((suffix_line, True))
    attempts.append((suffix_line, False))
    failure: dict = {}
    chosen: list[int] | None = None
    for reserve, soft_target in attempts:
        chosen, failure = solve(reserve, soft_target)
        if chosen is not None:
            break
    if chosen is None:
        return None, failure
    tiers: list[str] = []
    over_soft_cue_ids: list[int] = []
    for position, (start, end, cap, target) in enumerate(
            zip(chosen, chosen[1:], caps, targets)):
        size = _visible_len(text[start:end])
        if size > cap:
            return None, {
                "reason": f"cue {unit.cues[position].cue_id} 段 "
                          f"{size} 字 > cap {cap}",
                "deficit": size - cap,
                "blocked_cue_ids": [unit.cues[position].cue_id]}
        # tiers 只区分“软目标内 / 超出软目标但物理可行”；精确 A/B/C/D
        # 由校验层依据 cue_line_budget 的 cap/soft_cap/line_cap 给出。
        tiers.append("within_soft" if size <= target else "over_soft")
        if size > target:
            over_soft_cue_ids.append(unit.cues[position].cue_id)
    if not over_soft_cue_ids:
        return chosen, {}
    return chosen, {"tiers": tiers, "over_soft_cue_ids": over_soft_cue_ids}


def map_unit_to_cues(unit: SemanticUnit, zh_text: str, *,
                     cfg: dict | None = None) -> dict:
    """把整单元译文映射为有序、完整、互不重叠的 cue 片段。"""
    cfg = cfg if cfg is not None else load_config()
    text = " ".join(zh_text.split())
    if not text:
        raise TranslationError("unit 译文为空", violations=[
            _violation(unit.unit_id, "zh_empty", "zh_text 为空")])
    number_matches, number_warnings = _match_number_occurrences(unit, text)
    term_violations, term_anchors = validate_terms(unit, text)
    # T-056（C）：术语命中 violation 已降级为 warning + record_only；
    # T-066 删除恒空的 ``term_errors`` 分支（术语门自 T-056 起只产 warning，
    # 旧“术语硬门失败”抛出点不可达）。
    violations = list(term_violations)
    number_anchors: list[dict] = []
    for source, target in number_matches:
        number_anchors.append({
            "kind": "number", "value": source["value"],
            "source_start": source["start"], "source_end": source["end"],
            "token_start": source["token_start"], "token_end": source["token_end"],
            "cue_id": source["cue_id"], "target_start": target["start"],
            "target_end": target["end"],
        })
    plausible_number_anchors: list[dict] = []
    position_demoted: list[dict] = []
    for anchor in number_anchors:
        if _plausible_number_hint(unit, anchor, zh_text):
            plausible_number_anchors.append(anchor)
        else:
            position_demoted.append({**anchor, "reason": "position_mismatch"})
    diagnostics: dict[str, Any] = {
        "normalized_zh_text": text,
        "number_anchors": number_anchors,
        # T-033：数字覆盖只落审计告警，绝不阻断映射与后续发布。
        "number_warnings": number_warnings,
        "term_anchors": term_anchors,
        "fragments": [],
    }
    literal_anchors = _literal_source_anchors(unit, text)
    diagnostics["literal_anchors"] = literal_anchors
    # T-030：术语锚是硬锚；数字/字面锚只作确定性提示。本轮宽容化：锚序/重叠/归属
    # 冲突（含 _merge_anchor_targets 两术语同译文的同一目标锚冲突）一律降为
    # warning + record_only，只落到 ``anchor_warnings`` 审计、不进整体重试驱动
    # 集；被丢弃的冲突锚由源 cue/token 边界投影兜底（Lead 裁定：作业不得因
    # 术语表质量而死，硬门仅缺译/A1/数字/空片段）。
    anchors = _merge_anchor_targets(unit, term_anchors, violations)
    _gate_term_anchor_order(unit, anchors, violations)
    hint_anchors, hint_demoted = _attach_hint_anchors(
        unit, anchors, plausible_number_anchors + literal_anchors, violations)
    demoted_anchors = position_demoted + hint_demoted
    anchors = hint_anchors
    diagnostics["demoted_anchors"] = demoted_anchors
    diagnostics["anchors"] = anchors
    term_warnings = [item for item in violations
                     if item.get("level") == "warning"
                     and str(item.get("check", "")).startswith("term_")]
    anchor_warnings = [item for item in violations
                       if item.get("level") == "warning"
                       and item.get("check") == "unmappable"]
    diagnostics["anchor_warnings"] = anchor_warnings
    anchor_errors = [item for item in violations if item.get("level") == "error"]
    if anchor_errors:
        raise TranslationError("锚点冲突或乱序", violations=anchor_errors,
                               diagnostics={**diagnostics,
                                            "term_warnings": term_warnings})
    mapping_algorithm = "ordered_number_term_literal_anchors_v1"
    if len(unit.cues) == 1:
        boundaries = [0, len(text)]
    elif anchors:
        cuts: list[int] = []
        for index in range(len(unit.cues) - 1):
            cut = _allocate_boundary(unit, index, anchors, len(text),
                                     violations)
            # T-030：切点必须严格递增且每个后续 cue 至少 1 字，并避免切断
            # ASCII 专名。T-066：可行域为空/切点退化时不再抛错，由下方
            # 「切点非严格递增」与「空区间」两级降级兜底。
            cuts.append(_adjust_cut(
                text, cut, (cuts[-1] if cuts else 0) + 1,
                len(text) - (len(unit.cues) - 1 - index)))
        boundaries = [0] + cuts + [len(text)]
    else:
        mapping_algorithm = "source_cue_token_boundary_projection_v1"
        boundaries = _ratio_boundaries(unit, len(text), text)
    budget = unit_line_budget(unit, cfg)
    if len(unit.cues) > 1:
        # T-033/T-048v2 两遍确定性均衡：
        # 1) 以 cap（行宽/语速取小）为均衡目标——n <= Σcap（A 档）时按 cap 落段，
        #    不移动切点以外的任何口径、不产生宽容带 warning 与重试；
        # 2) 只有第 1 遍不可行（n > Σcap，B/C/D 档）才退到宽容带：caps 退为
        #    物理行宽上限，soft_cap 作均衡目标，只有 n > Σline_cap（D 档）才报错。
        initial_boundaries = boundaries
        boundaries, budget_failure = _balanced_boundaries(
            unit, text, anchors, budget["cue_caps"], initial_boundaries)
        diagnostics["line_budget"] = budget
        if boundaries is None:
            boundaries, budget_failure = _balanced_boundaries(
                unit, text, anchors, budget["cue_line_caps"],
                initial_boundaries, soft_caps=budget["cue_soft_caps"])
            if budget_failure:
                # 审计只读：宽容带平移结果，不参与判定。
                diagnostics["tolerance"] = budget_failure
        if boundaries is None:
            # 只记录：总字数 > Σcap 时不再中止作业。保留锚/比例初值切点，
            # 让超长片段进入 SRT；zh_line_chars/行合并只记 warning。
            boundaries = initial_boundaries
            budget_warning = _budget_violation(
                unit, text, budget,
                reason=budget_failure.get("reason", "行宽预算不可行"),
                deficit=int(budget_failure.get("deficit", 0)),
                blocked_cue_ids=list(
                    budget_failure.get("blocked_cue_ids", [])))
            budget_warning["level"] = "warning"
            budget_warning["record_only"] = True
            diagnostics["budget_warning"] = budget_warning
            diagnostics["line_budget_failure"] = budget_failure
    if (_severe_english_chinese_imbalance(unit, text, boundaries)
            and len(unit.cues) > 1):
        # 提示锚（数字/字面）只是软参考：若切出「长英文只配 1～2 字」的
        # 极端失衡，直接推翻提示锚，退化为最朴素的 cue token 比例投影，
        # 再在无锚窗口下做预算均衡（不改任何阈值、不重呼模型）。
        hint_anchors = []
        kept_anchors = []
        for anchor in anchors:
            kinds = set(anchor.get("kinds", [anchor["kind"]]))
            if kinds & {"number", "literal"}:
                hint_anchors.append({**anchor, "reason": "imbalance_fallback"})
            else:
                kept_anchors.append(anchor)
        if hint_anchors:
            anchors = kept_anchors
            demoted_anchors = demoted_anchors + hint_anchors
            diagnostics["demoted_anchors"] = demoted_anchors
            diagnostics["anchors"] = anchors
        diagnostics["boundary_fallback"] = list(boundaries)
        boundaries = _ratio_boundaries(unit, len(text), text)
        mapping_algorithm = "source_cue_token_boundary_projection_v1"
        violations.append(_record_only(_violation(
            unit.unit_id, "unmappable",
            "提示锚导致英中长度严重失衡，回退 cue token 比例投影")))
        budget = unit_line_budget(unit, cfg)
        fallback_budget, fallback_failure = _balanced_boundaries(
            unit, text, [], budget["cue_caps"], boundaries)
        if fallback_budget is not None:
            boundaries = fallback_budget
        else:
            fallback_budget, fallback_failure = _balanced_boundaries(
                unit, text, [], budget["cue_line_caps"], boundaries,
                soft_caps=budget["cue_soft_caps"])
            if fallback_budget is not None:
                boundaries = fallback_budget
            elif fallback_failure:
                diagnostics["line_budget_failure"] = fallback_failure
    if len(unit.cues) > 1 and any(
            left >= right for left, right in zip(boundaries, boundaries[1:])):
        # T-066：切点非严格递增（空隙/重叠）不再使单元失败——记 warning +
        # record_only，整单元回映射退化为源 cue/token 边界投影兜底。
        violations.append(_record_only(_violation(
            unit.unit_id, "unmappable",
            f"切点非严格递增，回映射退化为 cue 边界投影: {boundaries}")))
        diagnostics["boundary_fallback"] = list(boundaries)
        mapping_algorithm = "source_cue_token_boundary_projection_v1"
        boundaries = _ratio_boundaries(unit, len(text), text)
    if mapping_algorithm == "source_cue_token_boundary_projection_v1":
        diagnostics["virtual_boundary_anchors"] = [
            {"kind": "source_boundary", "source_token_index": sum(
                len([token for token in unit.tokens if token["cue_id"] == cue.cue_id])
                for cue in unit.cues[:index + 1]),
             "target_span": [cut, cut]}
            for index, cut in enumerate(boundaries[1:-1])]
    fragments: list[dict] = []
    for cue, start, end in zip(unit.cues, boundaries, boundaries[1:]):
        raw = text[start:end]
        zh = raw.strip()
        if not zh:
            # T-066：空区间不再使单元失败——记 warning + record_only，该 cue
            # 用自身英文原文占位（与 T-059 单元占位 ``fallback="en_text"``
            # 同口径；非空保证最终覆盖检查与 SRT 发布照常通过）。
            violations.append(_record_only(_violation(
                unit.unit_id, "unmappable",
                f"cue {cue.cue_id} 目标区间 [{start},{end}) 为空，"
                f"按 en_text 占位")))
            zh = " ".join(line.strip() for line in cue.en_lines if line.strip())
            raw = zh
            diagnostics.setdefault("empty_span_cue_ids", []).append(cue.cue_id)
        fragments.append({
            "cue_id": cue.cue_id, "target_span": [start, end],
            "word_span": [cue.word_span[0], cue.word_span[1] + 1],
            "zh_text": zh, "raw_text": raw,
        })
    diagnostics["fragments"] = fragments
    diagnostics["boundaries"] = boundaries
    # T-066：映射阶段新增的 ``unmappable`` warning（无锚点/切点/空区间）与
    # 锚序阶段同口径，统一进 ``anchor_warnings`` 审计、不进 error 集。
    anchor_warnings = [item for item in violations
                       if item.get("level") == "warning"
                       and item.get("check") == "unmappable"]
    diagnostics["anchor_warnings"] = anchor_warnings
    return {
        "algorithm": mapping_algorithm,
        "target_text": text,
        "whitespace_normalization": "collapse",
        "target_spans": [list(span) for span in zip(boundaries, boundaries[1:])],
        "target_coverage_complete": True,
        "monotonic": True,
        "non_overlapping": True,
        "anchors": anchors,
        "demoted_anchors": demoted_anchors,
        # T-056（C）：命中校验 warning（term_zh/term_keep/term_policy）只审计。
        "term_warnings": list(term_warnings),
        # 本轮宽容化：锚序/重叠冲突只记录（level=warning + record_only）。
        "anchor_warnings": list(anchor_warnings),
        "number_warnings": list(number_warnings),
        "fragments": fragments,
        "tolerance": diagnostics.get("tolerance", {}),
        "budget_warning": diagnostics.get("budget_warning"),
        "line_budget_failure": diagnostics.get("line_budget_failure"),
        "source_token_coverage": [
            {"index": token["index"], "cue_id": token["cue_id"]}
            for token in unit.tokens
        ],
        "source_token_coverage_complete": True,
    }


def build_semantic_units(cues: list[Cue], glossary: dict | None = None,
                         cfg: dict | None = None, *,
                         annotations: list[dict] | None = None,
                         courses_path=None, templates_dir=None) -> list[SemanticUnit]:
    """按连续 sentence_id 游程构造不可拆分的完整语义单元。

    单元的 ``word_span`` 是首 cue 起点到末 cue 终点 +1 的半开区间（覆盖
    原始索引空间）；``tokens`` 保留 token 的原索引（被 delete 的词无
    token，故索引可能跳过），锚点与数字/术语区间一律用单元内序号。
    """
    cfg = cfg if cfg is not None else load_config()
    source_tokens, _ = build_source_tokens(cues, annotations)
    by_cue: dict[int, list[dict]] = {}
    for token in source_tokens:
        by_cue.setdefault(token["cue_id"], []).append(token)
    surfaces, meta = _prepare_glossary(glossary, cfg)
    morph_map = _morph_index(surfaces)
    from pipeline.translate_blocks import _resolve_domain

    domain = _resolve_domain(glossary, courses_path)
    base = templates_dir if templates_dir is not None else (
        Path(__file__).resolve().parents[1] / "templates")
    template = (base / "translate_unit.md").read_text(encoding="utf-8")
    zh_max_chars = int(_cfg_value(cfg, "split", "zh_max_chars_per_line"))
    zh_cps_max = float(_cfg_value(cfg, "split", "zh_cps_max"))
    groups: list[list[Cue]] = []
    for cue in cues:
        if groups and cue.sentence_id == groups[-1][0].sentence_id:
            groups[-1].append(cue)
        else:
            groups.append([cue])
    units: list[SemanticUnit] = []
    for number, group in enumerate(groups, start=1):
        unit_id = f"unit_{number:04d}"
        en_text = " ".join(line.strip() for cue in group for line in cue.en_lines
                           if line.strip())
        lo, hi = group[0].word_span[0], group[-1].word_span[1] + 1
        tokens: list[dict] = []
        char_pos = 0
        # 按 cue 归属拼装：原始索引空间允许间隙，不能按 [lo, hi) 直接切片。
        for cue in group:
            for source in by_cue.get(cue.cue_id, []):
                token = dict(source)
                token["char_start"] = char_pos
                token["char_end"] = char_pos + len(token["text"])
                char_pos = token["char_end"] + 1
                tokens.append(token)
        text = " ".join(token["text"] for token in tokens)
        owner = [token["cue_id"] for token in tokens]
        records = (_scan_term_occurrences(text, owner, surfaces, meta, morph_map)
                   if surfaces else [])
        for record in records:
            record["source_start"] = tokens[record["start"]]["char_start"]
            record["source_end"] = tokens[record["end"] - 1]["char_end"]
        # T-056（B）：嵌套/same-span 命中确定性消解，只记 warning 不抛错。
        kept_records, term_warnings = _resolve_term_records(records)
        terms: list[dict] = []
        for record in kept_records:
            term = {key: record[key] for key in ("term", "zh", "policy")}
            if term not in terms:
                terms.append(term)
        cue_budgets = []
        for cue in group:
            display = cue_line_budget(cue, cfg)
            cue_budgets.append({
                "cue_id": cue.cue_id,
                "sec": round(cue.end - cue.start, 2),
                "cap": display["cap"],
                "soft_cap": display["soft_cap"],
                "line_cap": display["line_cap"],
                "cps_exempt": display["cps_exempt"],
            })
        payload = {
            "unit_id": unit_id,
            "word_span": [lo, hi],
            "source_cue_ids": [cue.cue_id for cue in group],
            "en_text": en_text,
            "terms": terms,
            "cues": cue_budgets,
        }
        prompt = template.replace("{{domain}}", domain).replace(
            "{{payload}}", json.dumps(payload, ensure_ascii=False)).replace(
            "{{zh_max_chars_per_line}}", str(zh_max_chars)).replace(
            "{{zh_cps_max}}", f"{zh_cps_max:g}")
        units.append(SemanticUnit(
            unit_id=unit_id,
            word_span=(lo, hi),
            source_cue_ids=[cue.cue_id for cue in group],
            en_text=en_text,
            cues=list(group),
            tokens=tokens,
            terms=terms,
            term_occurrences=kept_records,
            numeric_occurrences=_english_numeric_occurrences(tokens),
            payload=payload,
            prompt=prompt,
            term_warnings=term_warnings,
        ))
    return units


def semantic_coverage(units: list[SemanticUnit], source_tokens: list[dict],
                      cues: list[Cue]) -> dict:
    """独立复核单元/token/cue 三者有序、不重叠、完整覆盖。

    token ``index`` 处于原始词索引空间且跳过被 delete 的词，故这里只要
    求有序、不重叠（允许源词间隙），不要求逐号连续。``span_gaps`` 只统计
    单元之间的间隙；单元内部因 delete 造成的空洞另由
    ``internal_gap_width = Σ(单元 span 宽度 − 单元 token 数)`` 统计，
    避免“内部有 36 个删除间隙却报 span_gaps=0”的误读。
    """
    expected_tokens = [token["index"] for token in source_tokens]
    actual_tokens = [token["index"] for unit in units for token in unit.tokens]
    expected_cues = [cue.cue_id for cue in cues]
    actual_cues = [cid for unit in units for cid in unit.source_cue_ids]
    spans = [unit.word_span for unit in units]
    continuous = all(left[1] <= right[0] for left, right in zip(spans, spans[1:]))
    spans_contiguous = all(left[1] == right[0]
                           for left, right in zip(spans, spans[1:]))
    span_gaps = sum(max(0, right[0] - left[1])
                    for left, right in zip(spans, spans[1:]))
    internal_gap_width = sum((unit.word_span[1] - unit.word_span[0])
                             - len(unit.tokens) for unit in units)
    aligned = all(
        bool(unit.cues)
        and unit.word_span == (unit.cues[0].word_span[0],
                               unit.cues[-1].word_span[1] + 1)
        for unit in units)
    complete = (actual_tokens == expected_tokens and actual_cues == expected_cues
                and bool(spans) and bool(cues) and aligned
                and spans[0][0] == cues[0].word_span[0]
                and spans[-1][1] == cues[-1].word_span[1] + 1)
    audit = {
        "word_span_convention": "half_open",
        "unit_spans": [list(span) for span in spans],
        "source_token_count": len(source_tokens),
        "covered_token_indices": actual_tokens,
        "source_cue_ids": actual_cues,
        "continuous": continuous,
        "non_overlapping": continuous,
        "spans_contiguous": spans_contiguous,
        "span_gaps": span_gaps,
        "internal_gap_width": internal_gap_width,
        "complete": complete,
    }
    if not complete or not continuous:
        raise TranslationError("语义单元源覆盖不完整", violations=[
            _violation(None, "source_coverage", "单元/token/cue 覆盖不重不漏校验失败")],
            diagnostics=audit)
    return audit


def contract_fingerprint(units: list[SemanticUnit], cfg: dict) -> str:
    """缓存契约指纹：源单元、术语、prompt/schema 与预算配置均参与。"""
    schema_path = Path(__file__).resolve().parent / "schemas" / "translation.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    data = {
        "schema_version": SEMANTIC_SCHEMA_VERSION,
        "response_schema": schema,
        "units": [unit.audit_dict() for unit in units],
        "prompts": [unit.prompt for unit in units],
        "llm": cfg.get("llm", {}),
        "translate": cfg.get("translate", {}),
        "split": cfg.get("split", {}),
    }
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()
