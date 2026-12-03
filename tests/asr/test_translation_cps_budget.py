"""T-048 正式验收：CPS 显示预算（cap = min(行宽, 语速)）三层同口径。

冻结契约见 docs/tasks/T-048-translation-cps-budget.md §冻结契约：
``cue_line_budget`` 是唯一显示预算；超短 cue（duration < 1/zh_cps_max）
只豁免 CPS 并记 ``zh_cps_exempt`` warning；``duration <= 0`` 仍 error。

离线用例全部合成；真实回放（``-k replay``）只读作业
``20261201220651-badaedf8`` 的 refine/translate 产物，可用
``VERIFY_TRANSLATE_JOB`` 覆盖作业根目录；产物缺失时 skip，且 skip 消息
写明缺失路径并提示用 ``VERIFY_TRANSLATE_JOB`` 指回真实作业（skip ≠ pass）。
"""
from __future__ import annotations

import json
import os
import types
from pathlib import Path

import pytest

from pipeline.config import load_config
from pipeline.schema import Cue
from pipeline.semantic_units import (
    build_semantic_units,
    cue_line_budget,
    map_unit_to_cues,
    unit_line_budget,
)
from pipeline.translate_validate import validate_response, validate_semantic_response


def _cfg(**overrides):
    cfg = load_config()
    for dotted, value in overrides.items():
        section, key = dotted.split("__", 1)
        cfg[section][key] = value
    return cfg


def _glossary():
    return {"course": "verify", "terms": []}


def _cue(cid, en_lines, start=0.0, end=4.0, *, sentence_id=0,
         word_span=None):
    words = [word for line in en_lines for word in line.split()]
    if word_span is None:
        word_span = (0, len(words) - 1)
    return Cue(cue_id=cid, sentence_id=sentence_id, word_span=word_span,
               start=start, end=end, en_lines=list(en_lines), zh_lines=[])


def _single_unit(cue, cfg):
    units = build_semantic_units([cue], _glossary(), cfg)
    assert len(units) == 1
    return units[0]


def _resp(unit, zh):
    return {"translations": [{"unit_id": unit.unit_id, "zh_text": zh}]}


def _visible(text):
    return len("".join(text.split()))


def _unit_0022_replica(cfg):
    """按真实 unit_0022 的 cue 行数/时长构造等价单元（不依赖作业目录）。

    真实来源：作业 20261201220651-badaedf8，cue 40-43 时长
    3.26/3.60/3.58/1.36s，en_lines 1/2/2/1 行，word_span 339-380。
    """
    specs = [
        (40, ["Now we want to look at as as an example,"], 3.26),
        (41, ["if you want to connect to a different",
              "machine in the UC Berkeley network,"], 3.60),
        (42, ["or you want to connect",
              "to your servers in your research labs,"], 3.58),
        (43, ["how do you do that?"], 1.36),
    ]
    cues, word, start = [], 339, 0.0
    for cue_id, lines, duration in specs:
        words = " ".join(lines).split()
        cues.append(Cue(
            cue_id=cue_id, sentence_id=21,
            word_span=(word, word + len(words) - 1),
            start=start, end=start + duration,
            en_lines=list(lines), zh_lines=[]))
        word += len(words)
        start += duration
    units = build_semantic_units(cues, _glossary(), cfg)
    assert len(units) == 1
    return units[0]


# ---------------------------------------------------------------------------
# 1. cue_line_budget：语速 cap 公式与唯一 cap 口径
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("duration,cps_cap", [
    (3.26, 26), (3.60, 28), (3.58, 28), (1.36, 10),
])
def test_cue_line_budget_real_durations_cps_caps(duration, cps_cap):
    """真实四 cue 时长 -> cps_cap 26/28/28/10（en1 行宽 40 不更紧）。"""
    budget = cue_line_budget(
        _cue(0, ["alpha beta"], 0.0, duration), _cfg())
    assert budget["cps_max"] == 8.0
    assert budget["cps_cap"] == cps_cap
    assert budget["line_cap"] == 40  # T-051：en1 两行 × 20
    assert budget["cap"] == cps_cap          # 语速 cap 更小
    assert budget["duration"] == pytest.approx(duration)
    assert budget["duration_valid"] is True
    assert budget["cps_exempt"] is False


def test_cue_line_budget_exact_division_not_eaten_by_float():
    """整除边界：floor(8 × duration + 1e-9)，3.0s -> 24 而非 23。"""
    for duration, expected in ((3.0, 24), (1.5, 12), (0.5, 4)):
        budget = cue_line_budget(
            _cue(0, ["alpha beta"], 0.0, duration), _cfg())
        assert budget["cps_cap"] == expected, duration
    boundary = cue_line_budget(_cue(0, ["alpha beta"], 0.0, 0.125), _cfg())
    assert boundary["cps_cap"] == 1
    assert boundary["cps_exempt"] is False
    assert boundary["cap"] == 1


def test_cue_line_budget_ultra_short_exempt():
    """0.08s：cps_cap=0、cps_exempt=True、cap=line_cap（不静默放宽其他门）。"""
    budget = cue_line_budget(_cue(353, ["Yeah."], 1214.128, 1214.208), _cfg())
    assert budget["duration"] == pytest.approx(0.08)
    assert budget["duration_valid"] is True
    assert budget["cps_cap"] == 0
    assert budget["cps_exempt"] is True
    assert budget["line_cap"] == 40
    assert budget["cap"] == 40
    en2 = cue_line_budget(_cue(353, ["a b", "c d"], 0.0, 0.08), _cfg())
    assert en2["line_cap"] == 20 and en2["cap"] == 20
    assert en2["cps_exempt"] is True
    below = cue_line_budget(_cue(0, ["Yeah."], 0.0, 0.12), _cfg())
    assert below["cps_cap"] == 0 and below["cps_exempt"] is True
    above = cue_line_budget(_cue(0, ["Yeah."], 0.0, 0.16), _cfg())
    assert above["cps_cap"] == 1 and above["cps_exempt"] is False
    assert above["cap"] == 1


def test_cue_line_budget_invalid_duration_caps_zero():
    """duration<=0：cap=0、duration_valid=False，不得混同超短豁免。"""
    zero = cue_line_budget(_cue(0, ["Yeah."], 3.0, 3.0), _cfg())
    assert zero["duration"] == 0.0
    assert zero["duration_valid"] is False
    assert zero["cps_cap"] == 0
    assert zero["cps_exempt"] is False
    assert zero["cap"] == 0
    negative = cue_line_budget(_cue(0, ["Yeah."], 5.0, 4.0), _cfg())
    assert negative["duration"] == 0.0
    assert negative["duration_valid"] is False
    assert negative["cap"] == 0


def test_cue_line_budget_cap_is_min_of_line_and_cps():
    """正常 cue：cap = min(line_cap, cps_cap)，两边谁紧谁生效。"""
    cps_tighter = cue_line_budget(_cue(0, ["alpha beta"], 0.0, 2.0), _cfg())
    assert cps_tighter["cps_cap"] == 16 and cps_tighter["line_cap"] == 40
    assert cps_tighter["cap"] == 16
    line_tighter = cue_line_budget(_cue(0, ["alpha beta"], 0.0, 6.0), _cfg())
    assert line_tighter["cps_cap"] == 48 and line_tighter["line_cap"] == 40
    assert line_tighter["cap"] == 40
    en2 = cue_line_budget(_cue(0, ["a b", "c d"], 0.0, 6.0), _cfg())
    assert en2["line_cap"] == 20 and en2["cap"] == 20


def test_cue_line_budget_fields_complete():
    """字段齐全：duration/duration_valid/cps_max/cps_cap/cps_exempt/line_cap。"""
    budget = cue_line_budget(_cue(7, ["alpha beta"], 1.0, 4.0), _cfg())
    for key in ("cue_id", "en_lines", "lines", "zh_max_chars_per_line",
                "cap", "line_cap", "duration", "duration_valid",
                "cps_max", "cps_cap", "cps_exempt"):
        assert key in budget, key
    assert budget["cue_id"] == 7
    assert budget["en_lines"] == 1 and budget["lines"] == 2
    assert budget["zh_max_chars_per_line"] == 20  # T-051：22 -> 20
    assert budget["cps_max"] == 8.0
    en2 = cue_line_budget(_cue(8, ["a b", "c d"], 1.0, 4.0), _cfg())
    assert en2["en_lines"] == 2 and en2["lines"] == 1
    en3 = cue_line_budget(_cue(9, ["a", "b", "c"], 1.0, 4.0), _cfg())
    assert en3["lines"] == 0 and en3["line_cap"] == 0 and en3["cap"] == 0


# ---------------------------------------------------------------------------
# 2. unit_line_budget：汇总口径、同序数组、豁免清单
# ---------------------------------------------------------------------------


def test_unit_line_budget_unit_0022_real_shape():
    """unit_0022 四 cue：total_cap=76、total_soft_cap=84、total_line_cap=120。

    T-051（22->20）：cap 26/20/20/10、soft 32/20/20/12、line 40/20/20/40。
    """
    cfg = _cfg()
    unit = _unit_0022_replica(cfg)
    assert unit.word_span == (339, 380)
    budget = unit_line_budget(unit, cfg)
    assert budget["cue_ids"] == [40, 41, 42, 43]
    assert budget["cue_caps"] == [26, 20, 20, 10]
    assert budget["cue_soft_caps"] == [32, 20, 20, 12]
    assert budget["cue_line_caps"] == [40, 20, 20, 40]
    assert budget["cue_cps_caps"] == [26, 28, 28, 10]
    assert budget["cue_durations"] == pytest.approx([3.26, 3.60, 3.58, 1.36])
    assert budget["cue_cps_exempt"] == [False, False, False, False]
    assert budget["exempt_cue_ids"] == []
    assert budget["cps_max"] == 8.0
    assert budget["total_cap"] == 76
    assert budget["total_cap"] == sum(budget["cue_caps"])
    assert budget["total_soft_cap"] == 84
    assert budget["total_soft_cap"] == sum(budget["cue_soft_caps"])
    assert budget["total_line_cap"] == 120
    assert budget["total_line_cap"] == sum(budget["cue_line_caps"])
    assert budget["total_lines"] == 6
    assert [item["cue_id"] for item in budget["cues"]] == budget["cue_ids"]
    assert [item["cap"] for item in budget["cues"]] == budget["cue_caps"]
    assert [item["cps_exempt"] for item in budget["cues"]] == \
        budget["cue_cps_exempt"]


def test_unit_line_budget_exempt_flags_and_order():
    """超短 cue 进 exempt_cue_ids；所有数组与 cue_ids 同序。"""
    cfg = _cfg()
    cues = [
        _cue(1, ["some english words here"], 0.0, 4.0),
        _cue(2, ["Yeah."], 4.0, 4.08, word_span=(4, 4)),
    ]
    unit = build_semantic_units(cues, _glossary(), cfg)[0]
    budget = unit_line_budget(unit, cfg)
    assert budget["cue_ids"] == [1, 2]
    assert budget["cue_caps"] == [32, 40]
    assert budget["cue_line_caps"] == [40, 40]
    assert budget["cue_cps_caps"] == [32, 0]
    assert budget["cue_cps_exempt"] == [False, True]
    assert budget["exempt_cue_ids"] == [2]
    assert budget["total_cap"] == 72
    assert budget["total_line_cap"] == 80


# ---------------------------------------------------------------------------
# 3. 提示侧同口径：payload.cues 的 cap/cps_exempt 与 _compress_feedback
# ---------------------------------------------------------------------------


def test_payload_cues_carry_cap_soft_cap_line_cap_and_cps_exempt():
    """build_semantic_units 的 payload.cues 每项含 cap/soft_cap/line_cap/cps_exempt。"""
    cfg = _cfg()
    unit = _unit_0022_replica(cfg)
    assert unit.payload["cues"] == [
        {"cue_id": 40, "sec": 3.26, "cap": 26, "soft_cap": 32,
         "line_cap": 40, "cps_exempt": False},
        {"cue_id": 41, "sec": 3.60, "cap": 20, "soft_cap": 20,
         "line_cap": 20, "cps_exempt": False},
        {"cue_id": 42, "sec": 3.58, "cap": 20, "soft_cap": 20,
         "line_cap": 20, "cps_exempt": False},
        {"cue_id": 43, "sec": 1.36, "cap": 10, "soft_cap": 12,
         "line_cap": 40, "cps_exempt": False},
    ]
    for cue, item in zip(unit.cues, unit.payload["cues"]):
        budget = cue_line_budget(cue, cfg)
        assert item["cap"] == budget["cap"]
        assert item["soft_cap"] == budget["soft_cap"]
        assert item["line_cap"] == budget["line_cap"]
        assert item["cps_exempt"] == budget["cps_exempt"]
    # 模板说明 cap 语义（行宽与语速取小），payload 原样嵌入 prompt。
    assert "cap 是该 cue 的中文字数上限（行宽与语速取小）" in unit.prompt
    assert "cps_exempt=true 的超短 cue" in unit.prompt
    assert json.dumps(unit.payload, ensure_ascii=False) in unit.prompt

    exempt = _single_unit(_cue(353, ["Yeah."], 1214.128, 1214.208), cfg)
    assert exempt.payload["cues"] == [
        {"cue_id": 353, "sec": 0.08, "cap": 40, "soft_cap": 40,
         "line_cap": 40, "cps_exempt": True}]


def test_compress_feedback_contains_per_cue_cap_and_total():
    """_compress_feedback 给出 total_cap 与每 cue cap/豁免（数值同源）。"""
    from pipeline import translate

    cfg = _cfg()
    unit = _unit_0022_replica(cfg)
    prompt = translate._compress_feedback(unit, [], None, cfg)
    assert "字数预算" in prompt
    assert "总字数 ≤ 76" in prompt
    assert "每行 ≤20" in prompt
    assert "行数合计 6" in prompt
    assert "每 cue cap: 40=26、41=20、42=20、43=10" in prompt
    assert "超短豁免: （无）" in prompt

    exempt = _single_unit(_cue(353, ["Yeah."], 1214.128, 1214.208), cfg)
    prompt = translate._compress_feedback(exempt, [], None, cfg)
    assert "总字数 ≤ 40" in prompt
    assert "每 cue cap: 353=40" in prompt
    assert "超短豁免: 353（0.08s，按行宽 cap 40 显示）" in prompt


# ---------------------------------------------------------------------------
# 4. 校验三态：超短 warning / 0.16s error / duration<=0 error / A2 无噪音
# ---------------------------------------------------------------------------


def test_ultra_short_cue_1_2_3_chars_only_exempt_warning():
    """真实 cue 353（0.08s，Yeah.）译 1/2/3 字均通过，只出 warning。"""
    cfg = _cfg()
    cue = _cue(353, ["Yeah."], 1214.128, 1214.208, word_span=(3015, 3015))
    unit = _single_unit(cue, cfg)
    cue_duration = cue.end - cue.start
    warnings = []
    for zh in ("耶", "耶耶", "耶耶耶"):
        ok, violations, mapping = validate_semantic_response(
            unit, _resp(unit, zh), cfg)
        assert ok is True, (zh, violations)
        assert [item["check"] for item in violations] == ["zh_cps_exempt"]
        warning = violations[0]
        assert warning["level"] == "warning"
        assert warning["cue_id"] == 353
        assert "0.08s" in warning["reason"]
        # 结构化字段：warning 自带 duration/zh_chars/cps_cap，数值与 cue 同源。
        assert warning["duration"] == pytest.approx(0.08, abs=1e-6)
        assert warning["duration"] == pytest.approx(cue_duration, abs=1e-6)
        assert warning["zh_chars"] == len(zh)
        assert warning["cps_cap"] == 0
        assert _visible(mapping["fragments"][0]["zh_text"]) == len(zh)
        warnings.append(warning)
    # 单字路径显式契约（T-048 reviewer 缺口）：zh_chars == 1、cps_cap == 0。
    assert warnings[0]["zh_chars"] == 1
    assert warnings[0]["cps_cap"] == 0
    assert warnings[0]["duration"] == pytest.approx(0.08, abs=1e-6)


def test_ultra_short_cue_line_width_is_record_only_warning():
    """超短 cue 只豁免 CPS：45 字折叠后行宽越界仅记 warning（T-055 口径）。"""
    cfg = _cfg()
    unit = _single_unit(
        _cue(353, ["Yeah."], 1214.128, 1214.208, word_span=(3015, 3015)),
        cfg)
    ok, violations, _ = validate_semantic_response(unit, _resp(unit, "字" * 45), cfg)
    # T-055：zh_line_chars 降为 warning + record_only，单元不失败、不抛异常。
    assert ok is True
    assert not any(item["level"] == "error" for item in violations)
    line_width = [item for item in violations if item["check"] == "zh_line_chars"]
    assert len(line_width) == 2
    assert all(item["level"] == "warning" for item in line_width)
    checks = [item["check"] for item in violations]
    assert checks.count("zh_cps_exempt") == 1
    assert all(item["level"] == "warning" for item in violations
               if item["check"] == "zh_cps_exempt")


def test_cps_tolerance_tier_b_at_0_16s_and_zero_duration_error():
    """0.16s -> cap=1、soft=3：2 字落 B 档 warning；duration=0 只记 warning。

    T-066：``duration<=0`` 由 error 降为 ``zh_cps`` warning + ``record_only``
    （数据侧版式问题，不再使单元失败）。
    """
    cfg = _cfg()
    unit16 = _single_unit(_cue(354, ["Yeah."], 0.0, 0.16), cfg)
    ok, violations, _ = validate_semantic_response(
        unit16, _resp(unit16, "耶耶"), cfg)
    assert ok is True
    assert [item["check"] for item in violations] == ["zh_cps_tolerance"]
    warning = violations[0]
    assert warning["level"] == "warning"
    assert warning["tier"] == "B"
    assert warning["retry_recommended"] is False
    assert warning["zh_chars"] == 2
    assert warning["cap"] == 1 and warning["soft_cap"] == 3
    assert warning["line_cap"] == 40

    unit0 = _single_unit(_cue(355, ["Yeah."], 5.0, 5.0), cfg)
    ok, violations, _ = validate_semantic_response(
        unit0, _resp(unit0, "耶"), cfg)
    assert ok is True
    assert [item["check"] for item in violations] == ["zh_cps"]
    assert "时长无效" in violations[0]["reason"]
    assert violations[0]["level"] == "warning"
    assert violations[0]["record_only"] is True


def test_a2_ascii_only_short_cue_no_cps_noise():
    """A2：ASCII-only 译文（Yeah）不产生 zh_cps/zh_cps_exempt 噪音。"""
    cue = _cue(353, ["Yeah."], 1214.128, 1214.208, word_span=(3015, 3015))
    block = types.SimpleNamespace(
        cue_ids=[353], cues=[cue], terms_by_cue={})
    ok, violations = validate_response(
        block, {"translations": [{"cue_id": 353, "zh": "Yeah"}]}, _cfg())
    assert ok is True
    assert violations == []


# ---------------------------------------------------------------------------
# 5. 档位边界：unit_0022 同 4 cue（T-051 后 Σcap 76 / Σsoft 84 / Σline 120）
# ---------------------------------------------------------------------------


def test_unit_0022_79_chars_publishes_with_tolerance_warning():
    """79 字 > Σcap 76（<= Σsoft 84）：不抛错，B 档 warning 发布。"""
    cfg = _cfg()
    unit = _unit_0022_replica(cfg)
    budget = unit_line_budget(unit, cfg)
    assert budget["total_cap"] == 76
    assert budget["total_soft_cap"] == 84
    assert budget["total_line_cap"] == 120
    assert budget["cue_soft_caps"] == [32, 20, 20, 12]
    zh = "".join("甲乙丙丁戊"[index % 5] for index in range(79))
    mapping = map_unit_to_cues(unit, zh, cfg=cfg)
    visible = [_visible(fragment["zh_text"]) for fragment in mapping["fragments"]]
    assert sum(visible) == 79
    for size, line_cap in zip(visible, budget["cue_line_caps"]):
        assert size <= line_cap
    ok, violations, _ = validate_semantic_response(
        unit, _resp(unit, zh), cfg)
    assert ok is True
    assert not any(item["level"] == "error" for item in violations)
    tolerance = [item for item in violations
                 if item["check"] == "zh_cps_tolerance"]
    assert tolerance and {item["tier"] for item in tolerance} == {"B"}
    assert all(item["retry_recommended"] is False for item in tolerance)


def test_unit_0022_85_chars_tier_c_and_121_chars_tier_d():
    """85 字 C 档（发布 + 重试建议）；121 > Σline 120 是 D 档 record_only warning。"""
    cfg = _cfg()
    unit = _unit_0022_replica(cfg)
    zh = "".join("甲乙丙丁戊"[index % 5] for index in range(85))
    ok, violations, mapping = validate_semantic_response(
        unit, _resp(unit, zh), cfg)
    assert ok is True
    assert not any(item["level"] == "error" for item in violations)
    tolerance = [item for item in violations
                 if item["check"] == "zh_cps_tolerance"]
    assert "C" in {item["tier"] for item in tolerance}
    assert any(item["retry_recommended"] is True for item in tolerance)
    assert sum(_visible(fragment["zh_text"])
               for fragment in mapping["fragments"]) == 85

    # T-055：D 档不再 raise，只回 budget_warning（record_only）供审计。
    zh = "".join("甲乙丙丁戊"[index % 5] for index in range(121))
    mapping_d = map_unit_to_cues(unit, zh, cfg=cfg)
    bad = mapping_d["budget_warning"]
    assert bad["check"] == "zh_line_budget_infeasible"
    assert bad["level"] == "warning"
    assert bad["record_only"] is True
    assert bad["total_visible"] == 121
    assert bad["total_cap"] == 76
    assert bad["total_soft_cap"] == 84
    assert bad["total_line_cap"] == 120
    assert bad["cue_caps"] == {"40": 26, "41": 20, "42": 20, "43": 10}
    assert bad["cue_soft_caps"] == {"40": 32, "41": 20, "42": 20, "43": 12}
    assert bad["cue_cps_caps"] == {"40": 26, "41": 28, "42": 28, "43": 10}
    assert bad["cue_line_caps"] == {"40": 40, "41": 20, "42": 20, "43": 40}
    assert bad["cue_durations"] == {"40": 3.26, "41": 3.6,
                                    "42": 3.58, "43": 1.36}
    assert bad["exempt_cue_ids"] == []
    assert set(bad["blocked_cue_ids"]) == {40, 41, 42, 43}
    assert bad["deficit"] == 1

    ok, violations, _ = validate_semantic_response(unit, _resp(unit, zh), cfg)
    assert ok is True
    assert not any(item["level"] == "error" for item in violations)
    recorded = [item for item in violations
                if item["check"] == "zh_line_budget_infeasible"]
    assert len(recorded) == 1
    assert recorded[0]["level"] == "warning"
    assert recorded[0]["record_only"] is True


def test_unit_0022_exactly_76_chars_feasible():
    """边界：76 字恰好等于 Σcap 时必须可行（每段 ≤ 各自 cap、不丢字）。"""
    cfg = _cfg()
    unit = _unit_0022_replica(cfg)
    zh = "".join("甲乙丙丁戊"[index % 5] for index in range(76))
    ok, violations, mapping = validate_semantic_response(
        unit, _resp(unit, zh), cfg)
    assert ok is True and not violations
    caps = unit_line_budget(unit, cfg)["cue_caps"]
    assert caps == [26, 20, 20, 10]
    segments = [_visible(fragment["zh_text"]) for fragment in mapping["fragments"]]
    assert sum(segments) == 76
    for size, cap in zip(segments, caps):
        assert size <= cap
    assert "".join(fragment["raw_text"]
                   for fragment in mapping["fragments"]) == mapping["target_text"]


# ---------------------------------------------------------------------------
# 6. 真实回放（-k replay）：只读 20261201220651-badaedf8 产物
# ---------------------------------------------------------------------------


DEFAULT_JOB = Path(os.environ.get(
    "VERIFY_TRANSLATE_JOB", r"D:\APP\test1\jobs\20261201220651-badaedf8"))

# 真实回放必需的只读产物（相对某个 refine 目录）。
REPLAY_REQUIRED_FILES = (
    "cues.json",
    "annotations.json",
    "translate/units/unit_0022.json",
    "translate/failure.json",
)


def _find_refine_dir():
    refine_root = DEFAULT_JOB / "work" / "asr" / "refine"
    if not refine_root.is_dir():
        return None
    for refine in sorted(refine_root.iterdir()):
        if all((refine / name).is_file() for name in REPLAY_REQUIRED_FILES):
            return refine
    return None


@pytest.fixture(scope="module")
def replay():
    refine = _find_refine_dir()
    if refine is None:
        refine_root = DEFAULT_JOB / "work" / "asr" / "refine"
        pytest.skip(
            "真实回放产物缺失（skip 不等于通过）：期望 "
            f"{refine_root}/<refine>/ 下同时存在 "
            f"{', '.join(REPLAY_REQUIRED_FILES)}；"
            f"当前作业根为 {DEFAULT_JOB}。"
            "请把真实作业放到默认路径，或设置环境变量 "
            "VERIFY_TRANSLATE_JOB=<作业根目录> 后重跑。"
        )
    cfg = _cfg()
    cues = [Cue(**item) for item in json.loads(
        (refine / "cues.json").read_text(encoding="utf-8"))]
    annotations = json.loads(
        (refine / "annotations.json").read_text(encoding="utf-8"))
    units = build_semantic_units(cues, None, cfg, annotations=annotations)
    unit = next((item for item in units if item.unit_id == "unit_0022"), None)
    if unit is None:
        pytest.skip("真实作业中找不到 unit_0022")
    failure = json.loads(
        (refine / "translate" / "failure.json").read_text(encoding="utf-8"))
    audit = json.loads(
        (refine / "translate" / "units" / "unit_0022.json")
        .read_text(encoding="utf-8"))
    # 作业已推进：unit_0022 现在由缓存重校验通过，含真实译文；failure.json
    # 记录的是更晚的 unit_0049，故取 unit_0022 自身的缓存译文。
    zh_text = audit["parsed"]["translations"][0]["zh_text"]
    return types.SimpleNamespace(
        refine=refine, cfg=cfg, cues=cues, units=units, unit=unit,
        failure=failure, audit=audit, zh_text=zh_text)


@pytest.mark.replay
def test_replay_unit_0022_budget_and_cached_pass(replay):
    """重建预算：有效 cap 26/20/20/10（T-051）；unit_0022 现由缓存重校验通过。"""
    unit, cfg = replay.unit, replay.cfg
    assert unit.word_span == (339, 380)
    assert unit.source_cue_ids == [40, 41, 42, 43]
    budget = unit_line_budget(unit, cfg)
    assert budget["cue_caps"] == [26, 20, 20, 10]
    assert budget["cue_cps_caps"] == [26, 28, 28, 10]
    assert budget["cue_line_caps"] == [40, 20, 20, 40]
    assert budget["cue_durations"] == pytest.approx([3.26, 3.60, 3.58, 1.36])
    assert budget["cue_cps_exempt"] == [False, False, False, False]
    assert budget["exempt_cue_ids"] == []
    assert budget["total_cap"] == 76
    assert budget["total_line_cap"] == 120
    # 作业推进：unit_0022 曾因 cue43 14 字/1.36s=10.3 超 CPS 被记录失败，
    # 后续运行已通过硬门并写入缓存；当前审计状态为 cached、无 zh_cps 违规。
    assert replay.audit["status"] == "cached"
    assert not any(item["check"] == "zh_cps"
                   for item in replay.audit["violations"])
    assert _visible(replay.zh_text) == 53


@pytest.mark.replay
def test_replay_unit_0022_failed_translation_now_passes(replay):
    """同一 53 字译文按新有效 cap 回映射通过：切分 [8,20,15,10]、无 zh_cps。"""
    unit, cfg = replay.unit, replay.cfg
    ok, violations, mapping = validate_semantic_response(
        unit, _resp(unit, replay.zh_text), cfg)
    assert ok is True, violations
    assert violations == []
    assert not any(item["check"] == "zh_cps" for item in violations)
    fragments = mapping["fragments"]
    visible = [_visible(fragment["zh_text"]) for fragment in fragments]
    assert visible == [8, 20, 15, 10]
    caps = unit_line_budget(unit, cfg)["cue_caps"]
    for size, cap in zip(visible, caps):
        assert size <= cap
    assert sum(visible) == 53
    assert sum(visible) <= 76
    # 4 字从 cue43 移到 cue42：cue43 10 字/1.36s=7.35 <= 8。
    assert fragments[2]["zh_text"].endswith("实验室")
    assert fragments[3]["zh_text"].startswith("的服务器")
    assert 10 / 1.36 <= cfg["split"]["zh_cps_max"]
    # 折叠后每行仍 <= 20（T-051），拼接不丢字。
    for applied in mapping["applied"].values():
        for line in applied.split("\n"):
            assert _visible(line) <= 20
    assert "".join(fragment["raw_text"]
                   for fragment in fragments) == mapping["target_text"]


@pytest.mark.replay
def test_replay_real_cue_353_ultra_short_exempt(replay):
    """真实 cue 353（0.08s，Yeah.）：豁免只 warning，A2 无 CPS 噪音。"""
    cue = next((item for item in replay.cues if item.cue_id == 353), None)
    assert cue is not None
    assert cue.en_lines == ["Yeah."]
    assert cue.end - cue.start == pytest.approx(0.08)
    budget = cue_line_budget(cue, replay.cfg)
    assert budget["duration_valid"] is True
    assert budget["cps_cap"] == 0
    assert budget["cps_exempt"] is True
    assert budget["line_cap"] == 40
    assert budget["cap"] == 40
    unit = build_semantic_units([cue], None, replay.cfg)[0]
    for zh in ("耶", "耶耶", "耶耶耶"):
        ok, violations, _ = validate_semantic_response(
            unit, _resp(unit, zh), replay.cfg)
        assert ok is True, (zh, violations)
        assert [item["check"] for item in violations] == ["zh_cps_exempt"]
        assert violations[0]["level"] == "warning"
    block = types.SimpleNamespace(
        cue_ids=[353], cues=[cue], terms_by_cue={})
    ok, violations = validate_response(
        block, {"translations": [{"cue_id": 353, "zh": "Yeah"}]}, replay.cfg)
    assert ok is True and violations == []
