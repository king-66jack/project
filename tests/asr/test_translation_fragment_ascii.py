"""T-049 formal acceptance: 片段级 A1（源文保留的纯 ASCII 片段降级 warning）。

契约（docs/SPEC.md §6 T-049 增补、DESIGN §5.12/§5.14）：
- 整单元 A1 仍是唯一“整段未翻译”硬门：整单元无 CJK/占位/诊断串仍在
  ``map_unit_to_cues`` 之前 error，``mapping == {}``；
- 整单元 A1 已通过后，确定性回映射产生的纯 ASCII 片段仅当它是所属 cue
  ``" ".join(en_lines)`` 或单元 ``en_text`` 归一化串的子串时，才由既有
  ``language_purity`` warning 承载（不再 ``content_valid`` error）；
- 空片段仍 ``zh_empty``；占位词/诊断串优先级最高，源文恰好含该串也不放行；
  非源文子串的纯 ASCII 片段（自造乱码）仍 error；
- ``term_zh`` / ``term_keep`` / 数字门 / A2 豁免顺序不因本开关改变；
- 旧 cue 协议 ``validate_response`` 默认 ``ascii_fragment_ok=False``，行为不变。

全部离线：块对象用 ``types.SimpleNamespace`` 轻桩，单位用
``build_semantic_units`` 由真实 schema 的 ``Cue`` 构造；不调模型、不写仓库。
"""
from __future__ import annotations

import types

import pytest

from pipeline.config import load_config
from pipeline.schema import Cue
from pipeline.semantic_units import build_semantic_units
from pipeline.translate_validate import validate_response, validate_semantic_response

CFG = load_config()


# ---------------------------------------------------------------------------
# 轻量桩
# ---------------------------------------------------------------------------


def _cue(cid: int, en_lines, start: float = 0.0, end: float = 4.0,
         sentence_id: int = 0, word_span=None) -> Cue:
    words = sum(len(line.split()) for line in en_lines)
    span = word_span if word_span is not None else (cid * 10, cid * 10 + words - 1)
    return Cue(cue_id=cid, sentence_id=sentence_id, word_span=span,
               start=start, end=end, en_lines=list(en_lines), zh_lines=[])


def _block(cues, terms_by_cue=None, en_text=None):
    block = types.SimpleNamespace(
        cue_ids=[cue.cue_id for cue in cues],
        cues=list(cues),
        terms_by_cue=terms_by_cue or {})
    if en_text is not None:
        block.en_text = en_text  # 只有完整单元路径才带 en_text（T-049）
    return block


def _resp(*pairs):
    return {"translations": [{"cue_id": cid, "zh": zh} for cid, zh in pairs]}


def _unit_resp(unit, zh_text: str):
    """完整单元响应形态（unit_id/zh_text），与 translate 响应 schema 一致。"""
    return {"translations": [{"unit_id": unit.unit_id, "zh_text": zh_text}]}


def _checks(violations):
    return [v["check"] for v in violations]


def _errors(violations):
    return [v for v in violations if v.get("level") == "error"]


# 真实 unit_0156 的形态：整单元含 CJK，末段被确定性回映射切成 "facebook"。
FACEBOOK_BLOCK = _block(
    [_cue(336, ["you try to visit facebook."])],
    en_text="If you're running analytics on your data, so if you have let's say "
            "telemetry collected, you try to visit facebook.")


def _units(groups, cfg=None):
    """按 sentence_id 游程构造真实 SemanticUnit（一组 = 一个完整单元）。"""
    cfg = cfg or CFG
    cues, word_index, start = [], 0, 0.0
    for sentence_id, group in enumerate(groups):
        for lines in group:
            words = sum(len(line.split()) for line in lines)
            cues.append(_cue(len(cues), lines, start=start, end=start + 4.0,
                             sentence_id=sentence_id,
                             word_span=(word_index, word_index + words - 1)))
            word_index += words
            start += 4.0
    return build_semantic_units(cues, None, cfg)


# ---------------------------------------------------------------------------
# 1. 默认不变：开关 False（含不传关键字）时纯 ASCII 片段仍是 content_valid
# ---------------------------------------------------------------------------


def test_default_switch_keeps_ascii_fragment_error():
    """旧 cue 协议默认行为：``facebook`` 即使源文包含也仍是 content_valid。"""
    ok, violations = validate_response(
        FACEBOOK_BLOCK, _resp((336, "facebook")), CFG)  # 不传关键字
    assert ok is False
    assert _checks(violations) == ["content_valid"]
    assert violations[0]["level"] == "error"

    ok, violations = validate_response(
        FACEBOOK_BLOCK, _resp((336, "facebook")), CFG, ascii_fragment_ok=False)
    assert ok is False
    assert _checks(violations) == ["content_valid"]

    # 开关打开但片段不在源文里：仍 error（开关不是“放行一切 ASCII”）。
    ok, violations = validate_response(
        FACEBOOK_BLOCK, _resp((336, "xkcdzz")), CFG, ascii_fragment_ok=True)
    assert ok is False
    assert _checks(violations) == ["content_valid"]

    # 契约原文用例：纯 ASCII "OK" 在默认档位仍 content_valid error。
    ok, violations = validate_response(FACEBOOK_BLOCK, _resp((336, "OK")), CFG)
    assert ok is False
    assert _checks(violations) == ["content_valid"]


# ---------------------------------------------------------------------------
# 2. 源文保留片段：整单元 A1 已通过 + 是 cue.en_lines / unit.en_text 子串 -> 放行
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("zh", ["facebook", "Facebook", "facebook.", " facebook "])
def test_source_preserved_fragment_released_with_single_purity_warning(zh):
    """大小写/尾标点/首尾空白归一后仍认定为源文子串，只留 1 条纯度 warning。"""
    ok, violations = validate_response(
        FACEBOOK_BLOCK, _resp((336, zh)), CFG, ascii_fragment_ok=True)
    assert ok is True, (zh, violations)
    assert not [v for v in violations if v["check"] == "content_valid"]
    assert _errors(violations) == []
    purity = [v for v in violations if v["check"] == "language_purity"]
    assert len(purity) == 1, (zh, violations)
    assert purity[0]["level"] == "warning"
    assert purity[0]["cue_id"] == 336


def test_unit_en_text_candidate_also_releases():
    """cue.en_lines 不含该串、但整单元 en_text 含（跨 cue 专名）仍放行。"""
    block = _block([_cue(0, ["you visit it."])],
                   en_text="you try to visit facebook.")
    ok, violations = validate_response(
        block, _resp((0, "facebook")), CFG, ascii_fragment_ok=True)
    assert ok is True, violations
    assert _checks(violations) == ["language_purity"]


def test_casefold_substring_is_source_containment_only():
    """判定只做归一化子串包含：偏一个字母即非源文（不禁用大小写归一）。"""
    block = _block([_cue(0, ["you try to visit facebook."])],
                   en_text="you try to visit facebook.")
    ok, violations = validate_response(
        block, _resp((0, "facebok")), CFG, ascii_fragment_ok=True)
    assert ok is False
    assert _checks(violations) == ["content_valid"]


# ---------------------------------------------------------------------------
# 3. 整单元 A1 前置：整单元无 CJK 在映射前 error，mapping == {}
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("zh_text", ["hello world", "OK", "you try to visit facebook."])
def test_whole_unit_ascii_only_rejected_before_mapping(zh_text):
    """整单元 zh_text 无 CJK：即使每个片段都能在源文找到，也不进入回映射。"""
    unit = _units([[["hello world"], ["you try to visit facebook."]]])[0]
    assert unit.en_text  # 源文本身包含整串，证明不是“找不到源文”
    ok, violations, mapping = validate_semantic_response(
        unit, _unit_resp(unit, zh_text), CFG)
    assert ok is False
    assert _checks(violations) == ["content_valid"]
    assert violations[0]["level"] == "error"
    assert mapping == {}, mapping


# ---------------------------------------------------------------------------
# 4. 空片段 / 占位词 / 诊断串：优先级最高，不被开关放行
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("zh", ["", "   ", "\n\t "])
def test_empty_fragment_still_error_via_content_valid(zh):
    """T-051 删除片段层 `zh_empty`：空片段仍必须失败，改由 A1（content_valid）。

    底线不放宽——空/空白译文依旧 error 级，只是 check 名由 `zh_empty` 变为
    `content_valid`（整单元 `zh_empty` 在语义单元层仍独立存在）。
    """
    ok, violations = validate_response(
        FACEBOOK_BLOCK, _resp((336, zh)), CFG, ascii_fragment_ok=True)
    assert ok is False
    assert _checks(violations) == ["content_valid"]
    assert violations[0]["level"] == "error"


@pytest.mark.parametrize("zh,en", [
    ("N/A", ["send N/A"]),      # 占位词，且源文恰好含该串
    ("todo", ["send TODO"]),    # casefold 后命中占位词
    ("16字/1.52s", ["stat 16字/1.52s"]),  # 诊断串（含 CJK 也先被诊断门拦）
    ("第1行", ["see 第1行"]),
    ("25字>", ["limit 25字>"]),
])
def test_placeholder_and_diagnostic_not_released(zh, en):
    """占位/诊断检查永远先执行：源文含该串也不得通过。"""
    block = _block([_cue(0, en)], en_text=" ".join(en))
    ok, violations = validate_response(
        block, _resp((0, zh)), CFG, ascii_fragment_ok=True)
    assert ok is False, zh
    assert _checks(violations) == ["content_valid"], zh
    assert violations[0]["level"] == "error"


# ---------------------------------------------------------------------------
# 5. 非源文乱码仍 error
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("zh", ["xkcdzz", "facebook extra", "zzfacebook"])
def test_non_source_ascii_fragment_still_error(zh):
    ok, violations = validate_response(
        FACEBOOK_BLOCK, _resp((336, zh)), CFG, ascii_fragment_ok=True)
    assert ok is False, zh
    assert _checks(violations) == ["content_valid"], zh
    assert "不含 CJK" in violations[0]["reason"]


# ---------------------------------------------------------------------------
# 6. 术语门 / keep 整串例外 / 数字门不被抑制
# ---------------------------------------------------------------------------


def test_term_keep_not_suppressed():
    """片段放行 content_valid 后仍走 term_keep：缺 keep 原词记 warning 不失败。"""
    block = _block([_cue(0, ["facebook BGP table"])],
                   terms_by_cue={0: [{"term": "BGP", "zh": "BGP",
                                      "policy": "keep"}]})
    ok, violations = validate_response(
        block, _resp((0, "facebook")), CFG, ascii_fragment_ok=True)
    assert ok is True  # T-056 收尾：term_keep 只 warning
    assert "term_keep" in _checks(violations)
    assert next(v for v in violations
                if v["check"] == "term_keep")["level"] == "warning"
    assert {"check": "content_valid"} not in violations


def test_term_zh_not_suppressed():
    """policy=translate 未用规定译名 -> 仍记 term_zh（warning 级）。"""
    block = _block([_cue(0, ["visit facebook now"])],
                   terms_by_cue={0: [{"term": "Facebook", "zh": "脸书",
                                      "policy": "translate"}]})
    ok, violations = validate_response(
        block, _resp((0, "facebook")), CFG, ascii_fragment_ok=True)
    assert ok is True  # T-056 收尾：term_zh 只 warning
    assert "term_zh" in _checks(violations)
    assert next(v for v in violations
                if v["check"] == "term_zh")["level"] == "warning"
    assert "脸书" in next(v for v in violations
                         if v["check"] == "term_zh")["reason"]


def test_keep_term_whole_string_path_unchanged():
    """keep 术语整串例外在位（与 T-049 开关无关，也不需要开关）。"""
    block = _block([_cue(0, ["BGP"])],
                   terms_by_cue={0: [{"term": "BGP", "zh": "BGP",
                                      "policy": "keep"}]})
    for switch in (False, True):
        ok, violations = validate_response(
            block, _resp((0, "BGP")), CFG, ascii_fragment_ok=switch)
        assert ok is True, (switch, violations)
        assert violations == []


def test_number_gate_not_suppressed():
    """数字多重集门仍在跑：源 30 未译出只落 number_warnings（T-033 软门）。"""
    unit = _units([[["we saw 30 packets visit facebook"]]])[0]
    ok, violations, mapping = validate_semantic_response(
        unit, _unit_resp(unit, "访问facebook"), CFG)
    assert ok is True, violations
    assert _errors(violations) == []
    warnings = mapping.get("number_warnings") or []
    assert [(w["type"], w["value"]) for w in warnings] == [("missing", "30")]

    ok, violations, mapping = validate_semantic_response(
        unit, _unit_resp(unit, "看到30个数据包访问facebook"), CFG)
    assert ok is True, violations
    assert mapping.get("number_warnings") == []


# ---------------------------------------------------------------------------
# 7. A2 豁免顺序不变：ASCII-only 源 cue 在 A1 前 continue，不新增 warning
# ---------------------------------------------------------------------------


def test_ascii_only_cue_a2_order_unchanged():
    block = _block([_cue(0, ["R1", "R3", "D"])])
    for switch in (False, True):
        ok, violations = validate_response(
            block, _resp((0, "ASCII")), CFG, ascii_fragment_ok=switch)
        assert ok is True, (switch, violations)
        assert violations == [], switch
