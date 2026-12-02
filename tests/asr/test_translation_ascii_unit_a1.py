"""T-051 formal acceptance: 整单元 A1 有界放行（单 token + 源文子串 + 形态白名单）。

冻结契约：docs/SPEC.md §6「T-051 增补」（条件 1-5 全部满足才放行）、
docs/DESIGN.md §5.12、docs/tasks/T-051-translation-gate-policy.md §A1 表
（12 条正反例）与 §验收 1（`_TLD_TABLE` 24 项、`In.` 被黑名单挡住）。

全部离线：单元由真实 ``build_semantic_units`` 构造，不调模型、不写仓库。
"""
from __future__ import annotations

import pytest

from pipeline.config import load_config
from pipeline.schema import Cue
from pipeline.semantic_units import build_semantic_units
from pipeline.translate_validate import (
    _ASCII_UNIT_BLACKLIST,
    _TLD_TABLE,
    validate_semantic_response,
)

CFG = load_config()


def _units(en_lines, cfg=None):
    """一个 cue -> 一个完整语义单元（en_text 即该 cue 的英文）。"""
    cue = Cue(cue_id=0, sentence_id=0,
              word_span=(0, sum(len(line.split()) for line in en_lines) - 1),
              start=0.0, end=4.0, en_lines=list(en_lines), zh_lines=[])
    return build_semantic_units([cue], None, cfg or CFG)[0]


def _resp(unit, zh_text):
    return {"translations": [{"unit_id": unit.unit_id, "zh_text": zh_text}]}


def _checks(violations):
    return [item["check"] for item in violations]


def _purity(violations):
    return [item for item in violations if item["check"] == "language_purity"]


def _run(en_lines, zh):
    unit = _units(en_lines)
    ok, violations, mapping = validate_semantic_response(unit, _resp(unit, zh), CFG)
    return ok, violations, mapping


# ---------------------------------------------------------------------------
# 1. §A1 表：放行 4 行（ok + 恰 1 条 language_purity warning、0 条 error）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("en_lines,zh", [
    (["Com."], "Com."),                       # TLD 词（真实退化单元形态）
    (["Com."], "Com"),                        # 无尾部句点同样放行
    (["Com."], "com"),                        # casefold 归一化后仍是源文子串
    (["TCP"], "TCP"),                         # 2-5 位全大写缩写
    (["facebook.com."], "facebook.com."),     # 域名形态
])
def test_a1_table_pass_rows_emit_exactly_one_purity_warning(en_lines, zh):
    ok, violations, mapping = _run(en_lines, zh)
    assert ok is True, violations
    assert _purity(violations) and len(_purity(violations)) == 1
    purity = _purity(violations)[0]
    assert purity["level"] == "warning"
    assert "源文 TLD/缩写整单元保留" in purity["reason"]
    assert not [item for item in violations if item["level"] == "error"]
    assert mapping["fragments"], mapping


def test_a1_pass_does_not_trigger_retry_signal():
    """放行只出 warning：不得携带 retry_recommended（不重试）。"""
    ok, violations, _ = _run(["Com."], "Com.")
    assert ok is True
    assert all(not item.get("retry_recommended") for item in violations)


# ---------------------------------------------------------------------------
# 2. §A1 表：拒绝 8 行（content_valid error、mapping == {}）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("en_lines,zh,why", [
    (["Yes."], "Yes.", "可译词黑名单"),
    (["Okay."], "Okay.", "可译词黑名单"),
    (["Cool."], "Cool.", "非 TLD/缩写/域名且可译"),
    (["In."], "In.", "TLD in 在白名单但被黑名单挡住"),
    (["I met Com."], "Com.", "多 token 单元一律不放行"),
    (["network"], "xyzzy", "非源文子串（模型自造）"),
    (["Hello world."], "Hello world.", "整句英文（多 token）"),
    (["Com."], "16字/1.52s", "前置诊断串"),
])
def test_a1_table_reject_rows_are_content_valid_errors(en_lines, zh, why):
    ok, violations, mapping = _run(en_lines, zh)
    assert ok is False, why
    assert _checks(violations) == ["content_valid"], (why, violations)
    assert violations[0]["level"] == "error"
    assert mapping == {}, mapping


def test_a1_table_placeholder_with_fullwidth_parens_is_error():
    """§A1 表末段：`Com.` -> `（未翻译）` 必须 error（前置占位）。

    现实现 `_PLACEHOLDER_TEXTS` 是**整串精确匹配**（`未翻译`），带全角括号的
    变体因此含 CJK 而被 A1 放行。此断言按冻结表取值，不放宽。
    """
    ok, violations, mapping = _run(["Com."], "（未翻译）")
    assert ok is False, violations
    assert _checks(violations) == ["content_valid"]
    assert mapping == {}


@pytest.mark.parametrize("en_lines,zh", [
    (["Com."], "WWW."),   # 非 TLD 后缀
    (["Com."], "Ac."),    # 非源文子串
    (["Com."], "N/A"),    # 占位词优先
])
def test_a1_extra_negatives_stay_errors(en_lines, zh):
    ok, violations, mapping = _run(en_lines, zh)
    assert ok is False
    assert "content_valid" in _checks(violations)
    assert mapping == {}


def test_a1_multi_token_unit_rejected_even_when_zh_is_source_substring():
    """契约冲突口径：SPEC §6 T-051 明文“多 token 单元仍为 content_valid error”。

    T-051 卡片 §A1 表第 2 行（`facebook. Com.` -> `Com.` = ok + warning）与
    SPEC/DESIGN 的“多 token 单元 error”互斥；本断言取**更严**一侧（error），
    绝不放宽整单元必须含 CJK 的底线。
    """
    unit = _units(["facebook. Com."])
    assert unit.en_text == "facebook. Com."
    ok, violations, mapping = validate_semantic_response(
        unit, _resp(unit, "Com."), CFG)
    assert ok is False
    assert _checks(violations) == ["content_valid"]
    assert mapping == {}


# ---------------------------------------------------------------------------
# 3. 含 CJK：原路通过，无 language_purity（不误报）
# ---------------------------------------------------------------------------


def test_a1_cjk_translation_passes_without_purity_warning():
    ok, violations, mapping = _run(["Com."], "网络")
    assert ok is True
    assert violations == []
    assert mapping["fragments"]


# ---------------------------------------------------------------------------
# 4. 有界常量：TLD 表 24 项，黑名单挡住 TLD 同形可译词
# ---------------------------------------------------------------------------


def test_tld_table_is_bounded_to_24_entries():
    assert len(_TLD_TABLE) == 24
    assert {"com", "org", "net", "io", "co", "ai"} <= set(_TLD_TABLE)


def test_blacklist_overrides_tld_and_abbreviation_whitelists():
    # in/us/co/de 同时是 TLD，也必须在黑名单里（黑名单优先）。
    for word in ("in", "us", "co", "de", "is", "it", "no", "yes", "okay"):
        assert word in _ASCII_UNIT_BLACKLIST, word


def test_blacklist_never_contains_tld_only_words_that_are_legal_tokens():
    # 防“扩表放开底线”：黑名单不得被清空或漏掉可译短词。
    assert "yes" in _ASCII_UNIT_BLACKLIST and "okay" in _ASCII_UNIT_BLACKLIST
    assert "com" not in _ASCII_UNIT_BLACKLIST
