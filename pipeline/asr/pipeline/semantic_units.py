"""T-027 完整语义单元构造、数字/术语锚与确定性 cue 回映射。

源序只来自 cues.json 的词级闭区间；对外审计统一改写为半开
``word_span=[first, last+1]``。一个 sentence_id 的连续 cue 游程即一个
不可拆分的完整语义单元，预算超限时失败，不拆句、不逐 cue 补译。

回映射不是模糊匹配：数字按 (值, 次数) 多重集核对（T-030 起不看出现
顺序），术语按 glossary 的规定译名或 keep 原词定位；无可匹配硬锚时以源
cue/token 边界投影定位。术语锚之间的乱序、重叠、冲突仍使整单元失败；
数字/字面锚只作确定性提示，破坏源序或重叠时降级为提示并由边界投影兜底。
锚点之间的目标区间按源 token 余量确定性分配；空隙或空片段使整单元失败。
全过程无 fuzzy 匹配、无 LLM 自报对齐。
"""

from __future__ import annotations

import hashlib
import json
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


def build_source_tokens(cues: list[Cue], annotations: list[dict] | None = None
                        ) -> tuple[list[dict], dict]:
    """校验 cue 词覆盖并返回带 cue 归属的源 token 与覆盖审计。"""
    if not cues:
        raise TranslationError("源 cue 为空", violations=[
            _violation(None, "source_coverage", "没有可翻译的源 cue")])
    cue_ids = [cue.cue_id for cue in cues]
    if len(set(cue_ids)) != len(cue_ids):
        raise TranslationError("源 cue_id 重复", violations=[
            _violation(None, "source_coverage", "cue_id 必须唯一")])
    tokens: list[dict] = []
    expected_start = 0
    for cue in cues:
        words = [word for line in cue.en_lines for word in line.split()]
        lo, hi = cue.word_span
        if lo != expected_start or hi < lo or len(words) != hi - lo + 1:
            raise TranslationError(
                f"cue {cue.cue_id} 词区间不连续: {cue.word_span}, "
                f"期望起点 {expected_start}，词数 {len(words)}",
                violations=[_violation(
                    None, "source_coverage",
                    f"cue {cue.cue_id} word_span 与词数/前序覆盖不一致")])
        char_pos = 0
        for offset, word in enumerate(words):
            start = char_pos
            char_pos += len(word) + 1
            tokens.append({
                "index": lo + offset,
                "text": word,
                "cue_id": cue.cue_id,
                "char_start": start,
                "char_end": start + len(word),
                "punct_after": "",
            })
        expected_start = hi + 1
    if annotations is not None:
        if not isinstance(annotations, list) or len(annotations) != len(tokens):
            raise TranslationError(
                f"annotations 数量 {len(annotations) if isinstance(annotations, list) else '?'} "
                f"与源 token {len(tokens)} 不一致",
                violations=[_violation(None, "source_coverage",
                                       "词级标注与 cue token 覆盖不一致")])
        for index, (token, annotation) in enumerate(zip(tokens, annotations)):
            if not isinstance(annotation, dict) or annotation.get("idx") != index:
                raise TranslationError(
                    f"annotations[{index}] 索引错误",
                    violations=[_violation(None, "source_coverage",
                                           "annotations 必须按源序连续")])
            token["annotation_text"] = str(annotation.get("text", ""))
            token["punct_after"] = str(annotation.get("punct_after", ""))
            # cue 文本可能已被纠错层改写；词数/源序是硬门，词面另存审计。
            token["annotation_match"] = (
                _norm_token(token["text"]) == _norm_token(token["annotation_text"]))
    coverage = {
        "word_span_convention": "half_open",
        "source_token_count": len(tokens),
        "source_cue_count": len(cues),
        "covered_token_indices": [token["index"] for token in tokens],
        "cue_token_counts": {str(cue.cue_id): cue.word_span[1] - cue.word_span[0] + 1
                             for cue in cues},
        "continuous": True,
        "non_overlapping": True,
        "complete": True,
    }
    return tokens, coverage


def _prepare_glossary(glossary: dict | None, cfg: dict) -> tuple[dict, dict]:
    if not glossary:
        return {}, {}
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


def _term_conflicts(records: list[dict]) -> list[dict]:
    bad: list[dict] = []
    by_span: dict[tuple[int, int], list[dict]] = {}
    for record in records:
        by_span.setdefault((record["start"], record["end"]), []).append(record)
    for span, matches in by_span.items():
        names = {match["term"] for match in matches}
        if len(names) > 1:
            bad.append(_violation(None, "term_conflict",
                                  f"源区间 {span} 命中冲突术语 {sorted(names)}"))
    ordered = sorted(records, key=lambda item: (item["start"], item["end"]))
    for left, right in zip(ordered, ordered[1:]):
        if right["start"] < left["end"] and (
                right["start"], right["end"]) != (left["start"], left["end"]):
            bad.append(_violation(None, "term_conflict", "术语源区间相互重叠"))
    return bad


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


def validate_numbers(unit: SemanticUnit, zh_text: str) -> list[dict]:
    """T-033：数字门只告警不阻断，恒返回空违规；告警由审计读取。"""
    return []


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
    violations: list[dict] = []
    anchors: list[dict] = []
    for term in unit.terms:
        source = [item for item in unit.term_occurrences if item["term"] == term["term"]]
        policy = term["policy"]
        if policy == "translate":
            variants = [part.strip() for part in str(term["zh"]).split("/") if part.strip()]
            if not variants:
                violations.append(_violation(unit.unit_id, "term_zh",
                                             f"术语 {term['term']} 无规定译名"))
                continue
            matches = sorted({match for variant in variants
                              for match in _literal_matches(zh_text, variant, casefold=False)})
        elif policy == "keep":
            matches = _literal_matches(zh_text, str(term["term"]), casefold=True)
        else:
            violations.append(_violation(unit.unit_id, "term_policy",
                                         f"术语 {term['term']} policy={policy!r}"))
            continue
        if len(matches) != len(source):
            violations.append(_violation(
                unit.unit_id, "term_keep" if policy == "keep" else "term_zh",
                f"术语 {term['term']} 次数不一致: 源 {len(source)}, 译 {len(matches)}",
                term=term["term"], expected=len(source), actual=len(matches)))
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


def _allocate_boundary(unit: SemanticUnit, boundary: int, anchors: list[dict],
                       target_len: int) -> int:
    """由最近锚点、源 token 余量和目标字符区间唯一计算 cue 切点。"""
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
        raise TranslationError("单元内没有可用锚点", violations=[
            _violation(unit.unit_id, "unmappable", "多 cue 单元没有任何数字/术语锚")])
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
    candidates: dict[str, list[dict]] = {}
    for token in unit.tokens:
        raw = token["text"].strip(".,;:!?()[]{}")
        if len(raw) < 2 or not any(char.isupper() for char in raw):
            continue
        if not raw.isupper() and not any(char.isupper() for char in raw[1:]):
            continue
        candidates.setdefault(raw.casefold(), []).append(token)
    anchors: list[dict] = []
    for tokens in candidates.values():
        matches = _literal_matches(text, tokens[0]["text"], casefold=True)
        if len(matches) != len(tokens):
            continue
        for token, (start, end) in zip(tokens, matches):
            anchors.append({
                "kind": "literal", "value": token["text"],
                "source_start": token["char_start"], "source_end": token["char_end"],
                "token_start": token["index"] - unit.word_span[0],
                "token_end": token["index"] - unit.word_span[0] + 1,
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
    """同一目标区间的锚合并为一条（保留先出现的源位置）；cue 归属冲突记违规。"""
    merged: dict[tuple[int, int], dict] = {}
    for anchor in sorted(group, key=lambda item: (item["source_start"],
                                                  item["source_end"],
                                                  item["target_start"])):
        key = (anchor["target_start"], anchor["target_end"])
        if key in merged:
            previous = merged[key]
            if previous["cue_id"] != anchor["cue_id"]:
                violations.append(_violation(unit.unit_id, "unmappable",
                                             "同一目标锚归属冲突"))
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
    """术语锚跨目标/源序的乱序与重叠仍是受控失败（T-030 不变）。"""
    previous: dict | None = None
    for anchor in anchors:
        if previous is not None and anchor["target_start"] < previous["target_end"]:
            violations.append(_violation(unit.unit_id, "unmappable",
                                         "目标锚点相互重叠"))
        if previous is not None and anchor["source_start"] < previous["source_start"]:
            violations.append(_violation(unit.unit_id, "unmappable",
                                         "目标锚点顺序与源序冲突"))
        previous = anchor


def _attach_hint_anchors(unit: SemanticUnit, chain: list[dict], hints: list[dict],
                         violations: list[dict]) -> tuple[list[dict], list[dict]]:
    """整组接入数字/字面提示锚：整组与源序一致才启用，否则整组降级。

    T-030：数字锚只是确定性位置提示，不得单独触发乱序/重叠失败。任一提示锚
    破坏源序单调或与已接入锚重叠时，整组降级为提示（确定性、可审计），由术语
    锚与源 cue/token 边界投影兜底；字面锚与术语锚硬冲突仍按 T-027 受控失败。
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
                    violations.append(_violation(unit.unit_id, "unmappable",
                                                 "目标锚点相互重叠"))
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
                violations.append(_violation(unit.unit_id, "unmappable",
                                             "目标锚点顺序与源序冲突"))
            else:
                demoted.append({**hint, "reason": "source_order"})
            continue
        trial.insert(position, {**hint, "kinds": [hint["kind"]]})
    if demoted:
        return list(chain), demoted
    return trial, demoted


def cue_line_budget(cue, cfg: dict) -> dict:
    """单个源 cue 的可用行数与 cap_c（T-033 唯一口径）。

    可用行数沿用 ``_fold_fragment`` 既有口径（en 2 行 -> 1 行、en 1 行 -> 2
    行、其余 0 行），并与 ``split.total_max_lines`` 取小；每行上限取
    ``split.zh_max_chars_per_line``。
    """
    zh_max = int(_cfg_value(cfg, "split", "zh_max_chars_per_line"))
    total_max_lines = int(_cfg_value(cfg, "split", "total_max_lines"))
    en_lines = len(cue.en_lines)
    lines = 1 if en_lines == 2 else 2 if en_lines == 1 else 0
    lines = max(0, min(lines, total_max_lines - en_lines))
    return {"cue_id": cue.cue_id, "en_lines": en_lines, "lines": lines,
            "cap": lines * zh_max, "zh_max_chars_per_line": zh_max}


def unit_line_budget(unit: SemanticUnit, cfg: dict) -> dict:
    """T-033 唯一行宽预算口径：Σ(每 cue 可用行数 × 每行字数) = Σcap_c。

    ``translate.py`` / ``translate_validate.py`` 只调用本函数或
    ``cue_line_budget``，不另设常量、不复制 22/1–2 行口径。
    """
    entries = [cue_line_budget(cue, cfg) for cue in unit.cues]
    return {
        "zh_max_chars_per_line": entries[0]["zh_max_chars_per_line"] if entries
        else int(_cfg_value(cfg, "split", "zh_max_chars_per_line")),
        "cue_ids": [item["cue_id"] for item in entries],
        "cue_lines": [item["lines"] for item in entries],
        "cue_caps": [item["cap"] for item in entries],
        "total_lines": sum(item["lines"] for item in entries),
        "total_cap": sum(item["cap"] for item in entries),
        "cues": entries,
    }


def _visible_len(text: str) -> int:
    return len("".join(text.split()))


def _budget_violation(unit: SemanticUnit, text: str, budget: dict, *,
                      reason: str, deficit: int,
                      blocked_cue_ids: list[int]) -> dict:
    return _violation(
        unit.unit_id, "zh_line_budget_infeasible", reason,
        total_visible=_visible_len(text),
        total_cap=budget["total_cap"],
        cue_caps={str(item["cue_id"]): item["cap"] for item in budget["cues"]},
        cue_lines={str(item["cue_id"]): item["lines"] for item in budget["cues"]},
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
                         caps: list[int], initial: list[int]
                         ) -> tuple[list[int] | None, dict]:
    """T-033 二次均衡：超 cap_c 的段向相邻余量段平移切点。

    返回 (切点, 失败信息)。失败信息为空 dict 表示成功；否则至少含
    ``reason`` / ``deficit`` / ``blocked_cue_ids``。锚目标区间只在
    ``_boundary_window`` 的许可区间内移动，锚点自身位置从不移动。
    """
    count = len(unit.cues)
    text_len = len(text)
    if all(_visible_len(text[start:end]) <= cap
           for start, end, cap in zip(initial, initial[1:], caps)):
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
            "reason": f"译文 {total_visible} 字 > 行宽预算合计 {total_cap}",
            "deficit": total_visible - total_cap,
            "blocked_cue_ids": list(unit.source_cue_ids)}
    suffix = [0] * (count + 1)
    for index in range(count - 1, -1, -1):
        suffix[index] = suffix[index + 1] + caps[index]
    prefix = [0] * (count + 1)
    for index in range(count):
        prefix[index + 1] = prefix[index] + caps[index]
    chosen = [0]
    previous_visible = 0
    for index in range(count - 1):
        low, high = _boundary_window(unit, anchors, index, text_len)
        low = max(low, chosen[-1] + 1)
        visible_low = max(total_visible - suffix[index + 1],
                          previous_visible + 1)
        visible_high = min(previous_visible + caps[index], prefix[index + 1])
        if low > high or visible_low > visible_high:
            return None, {
                "reason": f"cue {unit.cues[index].cue_id}/"
                          f"{unit.cues[index + 1].cue_id} 切点预算不可行",
                "deficit": max(0, visible_low - visible_high),
                "blocked_cue_ids": [unit.cues[index].cue_id,
                                    unit.cues[index + 1].cue_id]}
        best: tuple[tuple, int] | None = None
        for position in range(low, high + 1):
            visible = visible_at[position]
            if visible < visible_low or visible > visible_high:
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
                "deficit": max(0, visible_low - visible_high),
                "blocked_cue_ids": [unit.cues[index].cue_id,
                                    unit.cues[index + 1].cue_id]}
        chosen.append(best[1])
        previous_visible = visible_at[best[1]]
    chosen.append(text_len)
    for position, (start, end, cap) in enumerate(
            zip(chosen, chosen[1:], caps)):
        if _visible_len(text[start:end]) > cap:
            return None, {
                "reason": f"cue {unit.cues[position].cue_id} 段 "
                          f"{_visible_len(text[start:end])} 字 > cap {cap}",
                "deficit": _visible_len(text[start:end]) - cap,
                "blocked_cue_ids": [unit.cues[position].cue_id]}
    return chosen, {}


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
    diagnostics: dict[str, Any] = {
        "normalized_zh_text": text,
        "number_anchors": number_anchors,
        # T-033：数字覆盖只落审计告警，绝不阻断映射与后续发布。
        "number_warnings": number_warnings,
        "term_anchors": term_anchors,
        "fragments": [],
    }
    if violations:
        raise TranslationError("术语硬门失败", violations=violations,
                               diagnostics=diagnostics)
    literal_anchors = _literal_source_anchors(unit, text)
    diagnostics["literal_anchors"] = literal_anchors
    # T-030：术语锚是硬锚（严格源序门）；数字/字面锚只作确定性提示。
    anchors = _merge_anchor_targets(unit, term_anchors, violations)
    _gate_term_anchor_order(unit, anchors, violations)
    anchors, demoted_anchors = _attach_hint_anchors(
        unit, anchors, number_anchors + literal_anchors, violations)
    diagnostics["demoted_anchors"] = demoted_anchors
    diagnostics["anchors"] = anchors
    if violations:
        raise TranslationError("锚点冲突或乱序", violations=violations,
                               diagnostics=diagnostics)
    mapping_algorithm = "ordered_number_term_literal_anchors_v1"
    if len(unit.cues) == 1:
        boundaries = [0, len(text)]
    elif anchors:
        cuts: list[int] = []
        for index in range(len(unit.cues) - 1):
            cut = _allocate_boundary(unit, index, anchors, len(text))
            # T-030：切点必须严格递增且每个后续 cue 至少 1 字，并避免切断
            # ASCII 专名。可行域为空时仍由下方切点/空片段硬门受控失败。
            cuts.append(_adjust_cut(
                text, cut, (cuts[-1] if cuts else 0) + 1,
                len(text) - (len(unit.cues) - 1 - index)))
        boundaries = [0] + cuts + [len(text)]
    else:
        mapping_algorithm = "source_cue_token_boundary_projection_v1"
        boundaries = _ratio_boundaries(unit, len(text), text)
    budget = unit_line_budget(unit, cfg)
    if len(unit.cues) > 1:
        # T-033：行宽预算仍是切分硬约束；总字数 ≤ Σcap_c 时必须切出合法段。
        boundaries, budget_failure = _balanced_boundaries(
            unit, text, anchors, budget["cue_caps"], boundaries)
        diagnostics["line_budget"] = budget
        if boundaries is None:
            raise TranslationError(
                f"{unit.unit_id} 行宽预算不可行",
                violations=[_budget_violation(
                    unit, text, budget,
                    reason=budget_failure.get("reason", "行宽预算不可行"),
                    deficit=int(budget_failure.get("deficit", 0)),
                    blocked_cue_ids=list(
                        budget_failure.get("blocked_cue_ids", [])))],
                diagnostics={**diagnostics,
                             "line_budget_failure": budget_failure})
    if mapping_algorithm == "source_cue_token_boundary_projection_v1":
        diagnostics["virtual_boundary_anchors"] = [
            {"kind": "source_boundary", "source_token_index": sum(
                len([token for token in unit.tokens if token["cue_id"] == cue.cue_id])
                for cue in unit.cues[:index + 1]),
             "target_span": [cut, cut]}
            for index, cut in enumerate(boundaries[1:-1])]
    if any(left >= right for left, right in zip(boundaries, boundaries[1:])):
        raise TranslationError("回映射产生空隙或重叠", violations=[
            _violation(unit.unit_id, "unmappable", f"切点非严格递增: {boundaries}")],
            diagnostics={**diagnostics, "boundaries": boundaries})
    fragments: list[dict] = []
    for cue, start, end in zip(unit.cues, boundaries, boundaries[1:]):
        raw = text[start:end]
        zh = raw.strip()
        if not zh:
            raise TranslationError("回映射产生空 cue 片段", violations=[
                _violation(unit.unit_id, "unmappable",
                           f"cue {cue.cue_id} 目标区间 [{start},{end}) 为空")],
                diagnostics={**diagnostics, "boundaries": boundaries,
                             "fragments": fragments})
        fragments.append({
            "cue_id": cue.cue_id, "target_span": [start, end],
            "word_span": [cue.word_span[0], cue.word_span[1] + 1],
            "zh_text": zh, "raw_text": raw,
        })
    diagnostics["fragments"] = fragments
    diagnostics["boundaries"] = boundaries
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
        "number_warnings": list(number_warnings),
        "fragments": fragments,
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
    """按连续 sentence_id 游程构造不可拆分的完整语义单元。"""
    cfg = cfg if cfg is not None else load_config()
    source_tokens, _ = build_source_tokens(cues, annotations)
    surfaces, meta = _prepare_glossary(glossary, cfg)
    morph_map = _morph_index(surfaces)
    from pipeline.translate_blocks import _resolve_domain

    domain = _resolve_domain(glossary, courses_path)
    base = templates_dir if templates_dir is not None else (
        Path(__file__).resolve().parents[1] / "templates")
    template = (base / "translate_unit.md").read_text(encoding="utf-8")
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
        for source in source_tokens[lo:hi]:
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
        conflicts = _term_conflicts(records)
        if conflicts:
            raise TranslationError(f"{unit_id} 术语源区间冲突",
                                   violations=conflicts)
        terms: list[dict] = []
        for record in records:
            term = {key: record[key] for key in ("term", "zh", "policy")}
            if term not in terms:
                terms.append(term)
        payload = {
            "unit_id": unit_id,
            "word_span": [lo, hi],
            "source_cue_ids": [cue.cue_id for cue in group],
            "en_text": en_text,
            "terms": terms,
            "cues": [{"cue_id": cue.cue_id, "sec": round(cue.end - cue.start, 2)}
                     for cue in group],
        }
        prompt = template.replace("{{domain}}", domain).replace(
            "{{payload}}", json.dumps(payload, ensure_ascii=False))
        units.append(SemanticUnit(
            unit_id=unit_id,
            word_span=(lo, hi),
            source_cue_ids=[cue.cue_id for cue in group],
            en_text=en_text,
            cues=list(group),
            tokens=tokens,
            terms=terms,
            term_occurrences=records,
            numeric_occurrences=_english_numeric_occurrences(tokens),
            payload=payload,
            prompt=prompt,
        ))
    return units


def semantic_coverage(units: list[SemanticUnit], source_tokens: list[dict],
                      cues: list[Cue]) -> dict:
    """独立复核单元/token/cue 三者连续、不重叠、完整覆盖。"""
    expected_tokens = [token["index"] for token in source_tokens]
    actual_tokens = [token["index"] for unit in units for token in unit.tokens]
    expected_cues = [cue.cue_id for cue in cues]
    actual_cues = [cid for unit in units for cid in unit.source_cue_ids]
    spans = [unit.word_span for unit in units]
    continuous = all(left[1] == right[0] for left, right in zip(spans, spans[1:]))
    complete = (actual_tokens == expected_tokens and actual_cues == expected_cues
                and bool(spans) and spans[0][0] == 0
                and spans[-1][1] == len(source_tokens))
    audit = {
        "word_span_convention": "half_open",
        "unit_spans": [list(span) for span in spans],
        "source_token_count": len(source_tokens),
        "covered_token_indices": actual_tokens,
        "source_cue_ids": actual_cues,
        "continuous": continuous,
        "non_overlapping": continuous,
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
