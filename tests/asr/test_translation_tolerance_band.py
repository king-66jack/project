"""T-048 v2 正式验收：显示预算宽容带 A/B/C/D + 1 次重试上限（全部离线）。

冻结契约见 docs/tasks/T-048-translation-cps-budget.md §1–§6 与
docs/SPEC.md §5/§6 v2、docs/DESIGN.md §5.12/§5.14。口径要点：

- ``soft_cap = min(line_cap, cap + max(2, ceil(0.2×cap)))``，纯整数算术，由
  ``cue_line_budget`` 单点给出（本文件只在断言里复算，实现不得复制常量）。
- 档位是 cue 级、条数由切分结果决定：``zh_cps_tolerance`` 条数 = 切分后
  ``n_c > cap_c`` 的段数，因此**一律按 check 过滤**（同一单元会同时出现
  既有 ``language_purity`` warning），禁止断言 warning 总数。
- 两遍均衡：第一遍以 ``cap`` 同时作物理上限与均衡目标（``n ≤ Σcap`` 时每段
  ``≤ cap``、0 条宽容带 warning），只有第一遍不可行才用 ``line_cap`` 物理
  上限 + ``soft_cap`` 均衡目标。
- ``unit_0049`` 回放只冻结**等价约束**（每段 ≤ soft_cap、Σ=30、切点严格
  递增、拼接等于归一化原文、两次映射一致），不写死 12/9/9。

全部假客户端，不连网/ollama；真实回放只读作业 ``20261201220651-badaedf8``
产物，缺失时 skip 并写明缺失路径（skip ≠ pass）；临时目录只在
tests/asr/.tmp/ 下创建。
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import pytest

from pipeline import translate
from pipeline.config import load_config
from pipeline.schema import Cue
from pipeline.semantic_units import (
    build_semantic_units,
    cue_line_budget,
    map_unit_to_cues,
    unit_line_budget,
)
from pipeline.srt import write_en_srt
from pipeline.translate_validate import validate_semantic_response

TESTS_DIR = Path(__file__).resolve().parent

# unit_0049 的冻结 warning 结构（B/C 档同构，键必须全部填齐）。
FROZEN_TOLERANCE_KEYS = {
    "unit_id", "cue_id", "check", "reason", "level", "tier", "zh_chars",
    "cap", "soft_cap", "line_cap", "duration", "cps", "cps_max",
    "retry_recommended",
}


# ---------------------------------------------------------------------------
# 公共构造器
# ---------------------------------------------------------------------------


def _cfg(**overrides):
    cfg = load_config()
    for dotted, value in overrides.items():
        section, key = dotted.split("__", 1)
        cfg[section][key] = value
    return cfg


def _glossary():
    return {"course": "verify", "terms": []}


def _specs(specs):
    """``[(cue_id, [en lines], duration)]`` -> 连续 cue 列表（同一 sentence）。"""
    cues, word, start = [], 0, 0.0
    for cue_id, lines, duration in specs:
        words = " ".join(lines).split()
        cues.append(Cue(
            cue_id=cue_id, sentence_id=0,
            word_span=(word, word + len(words) - 1),
            start=start, end=start + duration,
            en_lines=list(lines), zh_lines=[]))
        word += len(words)
        start += duration
    return cues


def _unit(specs, cfg=None):
    cfg = cfg or _cfg()
    units = build_semantic_units(_specs(specs), _glossary(), cfg)
    assert len(units) == 1
    return units[0]


def _unit_0049_shape(cfg=None):
    """真实 unit_0049 的 cue 形状：3 cue / 1.36·1.04·1.02s / 各 1 行。"""
    return _unit([
        (107, ["If one service goes down,"], 1.36),
        (108, ["if YouTube goes down,"], 1.04),
        (109, ["that would be bad for Google."], 1.02),
    ], cfg)


def _four_cue_cap20(cfg=None):
    """4 cue / en2 行（line_cap 20）/ 3.0s（cps_cap 24）-> cap 20×4 = 80。

    T-051（22->20）后：cap == soft_cap == line_cap == 20，本形状没有宽容带；
    B/C 档样本改用真实的 unit_0022 形状（见 test_translation_cps_budget.py）。
    """
    return _unit([(index, ["alpha beta", "gamma delta"], 3.0)
                  for index in range(4)], cfg)


def _resp(unit, zh):
    return {"translations": [{"unit_id": unit.unit_id, "zh_text": zh}]}


def _zh(size):
    return "".join("甲乙丙丁戊"[index % 5] for index in range(size))


def _visible(text):
    return len("".join(text.split()))


def _validate(unit, zh, cfg=None):
    return validate_semantic_response(unit, _resp(unit, zh), cfg or _cfg())


def _tolerance(violations):
    return [item for item in violations
            if item.get("check") == "zh_cps_tolerance"]


def _segments(mapping):
    return [_visible(fragment["zh_text"]) for fragment in mapping["fragments"]]


def _errors(violations):
    return [item for item in violations if item.get("level") == "error"]


class _FakeClient:
    """确定性假客户端：按序返回 zh_text，记录 prompt 与调用次数。"""

    def __init__(self, texts):
        self.texts = list(texts)
        self.calls = 0
        self.retries = 0
        self.call_log = []
        self.unit_id = "unit_0001"

    def chat_json(self, prompt, schema, *, num_predict=None):
        self.calls += 1
        self.call_log.append(prompt)
        if not self.texts:
            raise AssertionError("canned response exhausted")
        parsed = {"translations": [{"unit_id": self.unit_id,
                                    "zh_text": self.texts.pop(0)}]}
        return parsed, json.dumps(parsed, ensure_ascii=False)

    def unload(self):
        pass


def _translate_unit(unit, texts, *, retries_limit=None):
    cfg = _cfg()
    if retries_limit is not None:
        cfg["translate"]["compress_max_retries"] = retries_limit
    client = _FakeClient(texts)
    client.unit_id = unit.unit_id
    result = translate._translate_unit(unit, client, cfg, {}, 4096, None)
    return client, result, cfg


# ---------------------------------------------------------------------------
# 1. 预算数值：caps 10/8/8、soft 12/10/10、Σcap 26、Σsoft 32、Σline 120
# ---------------------------------------------------------------------------


def test_unit_line_budget_frozen_numbers():
    """unit_0049 形状：cap 10/8/8、soft 12/10/10、26/32/120（T-051 20×2 行）。"""
    budget = unit_line_budget(_unit_0049_shape(), _cfg())
    assert budget["cue_ids"] == [107, 108, 109]
    # T-051：行宽契约冻结在 20（22 -> 20 只收紧不放松），下面所有数值由它推出。
    assert budget["zh_max_chars_per_line"] == 20
    assert budget["cue_caps"] == [10, 8, 8]
    assert budget["cue_soft_caps"] == [12, 10, 10]
    assert budget["cue_line_caps"] == [40, 40, 40]
    assert budget["cue_cps_caps"] == [10, 8, 8]
    assert budget["total_cap"] == 26
    assert budget["total_soft_cap"] == 32
    assert budget["total_line_cap"] == 120
    assert budget["total_soft_cap"] == sum(budget["cue_soft_caps"])
    assert [item["soft_cap"] for item in budget["cues"]] == budget["cue_soft_caps"]
    assert [item["cue_id"] for item in budget["cues"]] == budget["cue_ids"]


@pytest.mark.parametrize("lines,duration,cap,soft_cap", [
    (["a b"], 1.36, 10, 12),          # cap 10 -> 12
    (["a b"], 1.04, 8, 10),           # cap 8  -> 10
    (["a b"], 3.26, 26, 32),          # cap 26 -> 32
    (["a b"], 6.0, 40, 40),           # cap 40 -> 48，被 line_cap 40 截断
    (["a b", "c d"], 6.0, 20, 20),    # en2 行宽 20 截断 soft
])
def test_soft_cap_formula_and_line_cap_clamp(lines, duration, cap, soft_cap):
    """``soft_cap = min(line_cap, cap + max(2, ceil(0.2×cap)))``（整数算术）。"""
    budget = cue_line_budget(
        Cue(cue_id=0, sentence_id=0, word_span=(0, 1), start=0.0,
            end=duration, en_lines=list(lines), zh_lines=[]), _cfg())
    assert budget["cap"] == cap
    assert budget["soft_cap"] == soft_cap
    assert budget["soft_cap"] == min(
        budget["line_cap"], cap + max(2, -(-cap // 5)))
    assert budget["soft_cap"] <= budget["line_cap"]
    assert budget["cap"] <= budget["soft_cap"]


def test_soft_cap_zero_for_invalid_duration_and_line_cap_for_exempt():
    """duration<=0 -> soft_cap 0（不给无效时长开宽容带）；cps_exempt -> line_cap。"""
    zero = cue_line_budget(
        Cue(cue_id=0, sentence_id=0, word_span=(0, 1), start=4.0, end=4.0,
            en_lines=["a b"], zh_lines=[]), _cfg())
    assert zero["duration_valid"] is False
    assert zero["cap"] == 0 and zero["soft_cap"] == 0
    short = cue_line_budget(
        Cue(cue_id=353, sentence_id=0, word_span=(0, 0), start=0.0, end=0.08,
            en_lines=["Yeah."], zh_lines=[]), _cfg())
    assert short["cps_exempt"] is True
    assert short["cap"] == short["line_cap"] == 40
    assert short["soft_cap"] == short["line_cap"] == 40
    short_en2 = cue_line_budget(
        Cue(cue_id=354, sentence_id=0, word_span=(0, 1), start=0.0, end=0.08,
            en_lines=["a b", "c d"], zh_lines=[]), _cfg())
    assert short_en2["cps_exempt"] is True
    assert short_en2["soft_cap"] == short_en2["line_cap"] == 20


# ---------------------------------------------------------------------------
# 2. 分档矩阵（caps 10/8/8、soft 12/10/10、line 40×3）
# ---------------------------------------------------------------------------


def test_matrix_n26_tier_a_zero_tolerance():
    """n=26=Σcap -> A：ok、0 条 zh_cps_tolerance、每段 ≤ cap。"""
    unit = _unit_0049_shape()
    ok, violations, mapping = _validate(unit, _zh(26))
    assert ok is True and _errors(violations) == []
    assert _tolerance(violations) == []
    caps = unit_line_budget(unit, _cfg())["cue_caps"]
    for size, cap in zip(_segments(mapping), caps):
        assert size <= cap


def test_matrix_n27_tier_b_no_error():
    """n=27=Σcap+1 -> B：ok、无 error、warning 条数=超 cap 的段数（按 check 过滤）。"""
    unit = _unit_0049_shape()
    ok, violations, mapping = _validate(unit, _zh(27))
    assert ok is True and _errors(violations) == []
    budget = unit_line_budget(unit, _cfg())
    tolerance = _tolerance(violations)
    overs = [size for size, cap in zip(_segments(mapping), budget["cue_caps"])
             if size > cap]
    assert len(tolerance) == len(overs) >= 1
    assert {item["tier"] for item in tolerance} == {"B"}
    assert all(item["retry_recommended"] is False for item in tolerance)
    for size, soft in zip(_segments(mapping), budget["cue_soft_caps"]):
        assert size <= soft  # 27 ≤ Σsoft 32：第二遍仍压在软目标内


def test_matrix_n32_tier_b_at_soft_cap():
    """n=32=Σsoft -> B：ok、无 error、全部 tier=B、每段 ≤ soft_cap。"""
    unit = _unit_0049_shape()
    ok, violations, mapping = _validate(unit, _zh(32))
    assert ok is True and _errors(violations) == []
    budget = unit_line_budget(unit, _cfg())
    segments = _segments(mapping)
    assert sum(segments) == 32
    for size, soft in zip(segments, budget["cue_soft_caps"]):
        assert size <= soft
    tolerance = _tolerance(violations)
    assert len(tolerance) == sum(
        1 for size, cap in zip(segments, budget["cue_caps"]) if size > cap)
    assert {item["tier"] for item in tolerance} == {"B"}
    assert all(item["retry_recommended"] is False for item in tolerance)


def test_matrix_n33_tier_c_retry_recommended():
    """n=33=Σsoft+1 -> C：ok（校验不失败）+ retry_recommended=True。"""
    unit = _unit_0049_shape()
    ok, violations, mapping = _validate(unit, _zh(33))
    assert ok is True and _errors(violations) == []
    tolerance = _tolerance(violations)
    assert tolerance, violations
    c_items = [item for item in tolerance if item["tier"] == "C"]
    assert c_items
    assert all(item["retry_recommended"] is True for item in c_items)
    budget = unit_line_budget(unit, _cfg())
    for size, line_cap in zip(_segments(mapping), budget["cue_line_caps"]):
        assert size <= line_cap


def test_matrix_n120_at_total_line_cap_tier_c():
    """n=120=Σline_cap -> C 档可切分（每段 ≤ 40），不抛 zh_line_budget_infeasible。"""
    unit = _unit_0049_shape()
    mapping = map_unit_to_cues(unit, _zh(120), cfg=_cfg())
    assert _segments(mapping) == [40, 40, 40]
    ok, violations, _ = _validate(unit, _zh(120))
    assert ok is True and _errors(violations) == []
    tolerance = _tolerance(violations)
    assert len(tolerance) == 3
    assert {item["tier"] for item in tolerance} == {"C"}


def test_matrix_n121_over_total_line_cap_tier_d():
    """n=121 > Σline_cap -> D：只记 record_only warning + 完整预算审计（T-055）。"""
    unit = _unit_0049_shape()
    mapping = map_unit_to_cues(unit, _zh(121), cfg=_cfg())  # 不再 raise
    bad = mapping["budget_warning"]
    assert bad["check"] == "zh_line_budget_infeasible"
    assert bad["level"] == "warning"
    assert bad["record_only"] is True
    assert bad["total_visible"] == 121
    assert bad["total_cap"] == 26
    assert bad["total_soft_cap"] == 32
    assert bad["total_line_cap"] == 120
    assert bad["cue_soft_caps"] == {"107": 12, "108": 10, "109": 10}
    assert bad["deficit"] == 1
    # 校验层同口径：ok=True、无 error，D 档 warning 出现在 violations 里
    ok, violations, _ = _validate(unit, _zh(121))
    assert ok is True
    assert not any(item["level"] == "error" for item in violations)
    assert any(item["check"] == "zh_line_budget_infeasible"
               and item["level"] == "warning" for item in violations)


def test_matrix_cue_level_41_over_line_cap_zh_line_chars():
    """cue 级单段 41 > line_cap 40：只报 zh_line_chars warning，不发 B/C warning。"""
    unit = _unit([(107, ["If one service goes down,"], 1.36)])
    ok, violations, mapping = _validate(unit, _zh(41))
    # T-055：行宽越界降为 warning，单元照常发布。
    assert ok is True
    line_width = [item for item in violations
                  if item["check"] == "zh_line_chars"]
    assert line_width
    assert all(item["level"] == "warning" for item in line_width)
    assert _tolerance(violations) == []
    assert all(item["level"] == "warning" for item in violations)
    # 折叠后必有某行 > 20 字（41 字 / 2 行，鸽笼）。
    assert any(_visible(line) > 20
               for text in mapping["applied"].values()
               for line in text.split("\n"))


# ---------------------------------------------------------------------------
# 3. 重试策略（_translate_unit，假客户端）
# ---------------------------------------------------------------------------


def test_retry_policy_c_then_a_one_retry_only():
    """33 字（C）-> 26 字（A）：恰 2 次调用、tolerance_retries=1、发布后无 C。"""
    unit = _unit_0049_shape()
    client, result, _ = _translate_unit(unit, [_zh(33), _zh(26)])
    assert client.calls == 2
    assert result["status"] == "ok"
    assert result["tolerance_retries"] == 1
    assert result["retries"] == 1
    assert _tolerance(result["tolerance_warnings"]) == []
    assert "本轮是宽容带唯一一次重试" in client.call_log[-1]


def test_retry_policy_c_then_c_publishes_with_warning():
    """33 字 -> 33 字：恰 2 次调用、照常发布、保留 C warning、不 failed。"""
    unit = _unit_0049_shape()
    client, result, _ = _translate_unit(unit, [_zh(33), _zh(33)])
    assert client.calls == 2
    assert result["status"] == "ok"
    assert result["tolerance_retries"] == 1
    tiers = [item["tier"] for item in _tolerance(result["tolerance_warnings"])]
    assert "C" in tiers
    assert result["zh_text"] == _zh(33)


def test_retry_policy_tier_b_never_retries():
    """27 字（B）：恰 1 次调用，B 档绝不重试。"""
    unit = _unit_0049_shape()
    client, result, _ = _translate_unit(unit, [_zh(27)])
    assert client.calls == 1
    assert result["status"] == "ok"
    assert result["tolerance_retries"] == 0
    assert {item["tier"]
            for item in _tolerance(result["tolerance_warnings"])} == {"B"}


def test_retry_policy_tier_d_never_retries():
    """cue 级 D（41 > line_cap 40）：1 次调用、0 重试、不消耗 tolerance_retries。"""
    unit = _unit([(107, ["If one service goes down,"], 1.36)])
    client, result, _ = _translate_unit(unit, [_zh(41), _zh(41)])
    assert client.calls == 1
    assert result["status"] == "ok"
    assert result["retries"] == 0
    assert result["tolerance_retries"] == 0
    assert _tolerance(result["tolerance_warnings"]) == []
    line_width = [item for item in result["violations"]
                  if item["check"] == "zh_line_chars"]
    assert line_width
    assert all(item["level"] == "warning" for item in line_width)


def test_retry_policy_no_budget_left_does_not_retry():
    """compress_max_retries=0：C 档也无预算重试，1 次调用后发布并保留 C warning。"""
    unit = _unit_0049_shape()
    client, result, _ = _translate_unit(unit, [_zh(33), _zh(33)],
                                        retries_limit=0)
    assert client.calls == 1
    assert result["status"] == "ok"
    assert result["tolerance_retries"] == 0
    assert any(item["tier"] == "C"
               for item in _tolerance(result["tolerance_warnings"]))


# ---------------------------------------------------------------------------
# 4. 确定性不变量（回映射未变、warning 结构冻结）
# ---------------------------------------------------------------------------


def test_invariants_invalid_duration_still_error():
    """duration=0：cap/soft 归 0，``zh_cps`` 只记 warning + record_only（T-066）。

    旧“error + 不开宽容带”语义已被 T-066 形式门降级取代；保留的不变量是
    单条 ``zh_cps``、message 含“时长”、无 ``retry_recommended``（不开宽容带）。
    """
    unit = _unit([(0, ["words"], 0.0)])
    ok, violations, _ = _validate(unit, "译文")
    assert ok is True
    assert [item["check"] for item in violations] == ["zh_cps"]
    assert "时长" in violations[0]["reason"]
    assert violations[0]["level"] == "warning"
    assert violations[0]["record_only"] is True
    assert "retry_recommended" not in violations[0]


def test_invariants_cps_exempt_single_warning():
    """0.08s 超短 cue：单条 zh_cps_exempt warning，无 zh_cps/zh_cps_tolerance。"""
    unit = _unit([(353, ["Yeah."], 0.08)])
    ok, violations, _ = _validate(unit, "耶")
    assert ok is True
    assert [item["check"] for item in violations] == ["zh_cps_exempt"]
    assert violations[0]["level"] == "warning"
    assert _tolerance(violations) == []


def test_invariants_tolerance_warning_keys_frozen():
    """zh_cps_tolerance（B 与 C 档）键集合与冻结结构相等，数值同源于预算。"""
    unit = _unit_0049_shape()
    _, b_violations, _ = _validate(unit, _zh(27))
    _, c_violations, _ = _validate(unit, _zh(33))
    seen = set()
    for item in _tolerance(b_violations) + _tolerance(c_violations):
        assert item["level"] == "warning"
        assert set(item) == FROZEN_TOLERANCE_KEYS, sorted(set(item))
        assert item["cps"] == round(item["zh_chars"] / item["duration"], 1)
        assert item["cap"] <= item["soft_cap"] <= item["line_cap"]
        assert item["cap"] <= item["zh_chars"] <= item["line_cap"]
        seen.add(item["tier"])
    assert seen == {"B", "C"}


def test_invariants_deterministic_remap_and_token_coverage():
    """同输入两次映射：boundaries/anchors/number_warnings/applied 全等、逐字节一致。"""
    unit = _unit([
        (0, ["First 5 here"], 4.0),
        (1, ["Second 12 here"], 4.0),
    ])
    zh = "第一段五字在此，第二段十二字在此完毕"
    first = map_unit_to_cues(unit, zh, cfg=_cfg())
    second = map_unit_to_cues(unit, zh, cfg=_cfg())
    assert first["target_spans"] == second["target_spans"]
    assert first["anchors"] == second["anchors"]
    assert first["number_warnings"] == second["number_warnings"]
    assert first["source_token_coverage"] == second["source_token_coverage"]
    assert [fragment["raw_text"] for fragment in first["fragments"]] == \
        [fragment["raw_text"] for fragment in second["fragments"]]
    assert [fragment["zh_text"] for fragment in first["fragments"]] == \
        [fragment["zh_text"] for fragment in second["fragments"]]
    _, _, applied_first = _validate(unit, zh)
    _, _, applied_second = _validate(unit, zh)
    assert applied_first["applied"] == applied_second["applied"]
    assert applied_first["target_spans"] == applied_second["target_spans"]
    # 回映射守恒：拼接等于归一化原文、切点严格递增、无丢字。
    assert "".join(fragment["raw_text"]
                   for fragment in first["fragments"]) == first["target_text"]
    spans = first["target_spans"]
    assert all(left < right for left, right in zip(spans, spans[1:]))


# ---------------------------------------------------------------------------
# 5. 两遍均衡：n ≤ Σcap 时第一遍 cap 目标生效
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("size", [26, 80, 44, 60, 76])
def test_two_pass_cap_target_within_cap_zero_tolerance(size):
    """n ≤ Σcap：每段 ≤ cap_c 且 0 条 zh_cps_tolerance（第一遍 cap 目标生效）。"""
    unit = _four_cue_cap20() if size >= 44 else _unit_0049_shape()
    budget = unit_line_budget(unit, _cfg())
    assert size <= budget["total_cap"]
    ok, violations, mapping = _validate(unit, _zh(size))
    assert ok is True and _errors(violations) == []
    assert _tolerance(violations) == []
    segments = _segments(mapping)
    for value, cap in zip(segments, budget["cue_caps"]):
        assert value <= cap
    assert sum(segments) == size


def test_two_pass_second_pass_uses_soft_cap_only_when_over_cap():
    """n 略超 Σcap：第二遍允许 > cap_c 但必须 ≤ soft_c_c（不越 soft）。"""
    unit = _unit_0049_shape()
    budget = unit_line_budget(unit, _cfg())
    assert budget["total_cap"] == 26
    ok, violations, mapping = _validate(unit, _zh(27))
    assert ok is True and _errors(violations) == []
    segments = _segments(mapping)
    assert any(value > cap for value, cap in zip(segments, budget["cue_caps"]))
    for value, soft in zip(segments, budget["cue_soft_caps"]):
        assert value <= soft
    assert {item["tier"] for item in _tolerance(violations)} == {"B"}


# ---------------------------------------------------------------------------
# 6. unit_0049 真实回放（只读；产物缺失 skip 并注明路径）
# ---------------------------------------------------------------------------

DEFAULT_JOB = Path(os.environ.get(
    "VERIFY_TRANSLATE_JOB", r"D:\APP\test1\jobs\20261201220651-badaedf8"))
UNIT_0049_GLOB = "work/asr/refine/*/translate/units/unit_0049.json"


def _find_unit_0049():
    matches = sorted(DEFAULT_JOB.glob(UNIT_0049_GLOB))
    return matches[0] if matches else None


@pytest.fixture(scope="module")
def unit_0049_audit():
    path = _find_unit_0049()
    if path is None:
        pytest.skip(
            "真实回放产物缺失（skip 不等于通过）：期望 "
            f"{DEFAULT_JOB}/{UNIT_0049_GLOB}；当前作业根为 {DEFAULT_JOB}。"
            "请放置真实作业，或设置 VERIFY_TRANSLATE_JOB=<作业根目录> 后重跑。")
    return json.loads(path.read_text(encoding="utf-8"))


def _unit_from_audit(audit):
    """用审计里的 source_tokens/payload 重建 3 cue 单元（只读，不改作业目录）。

    ``unit_0049.json`` 记录每个 token 的 cue 归属与每 cue 的 ``sec``，足以
    复现 en_text 与 1 行/cue 的形状；``payload.cues`` 的 cap 作为交叉核对。
    """
    groups, order = {}, []
    for token in audit["source_tokens"]:
        cue_id = token["cue_id"]
        if cue_id not in groups:
            groups[cue_id] = []
            order.append(cue_id)
        groups[cue_id].append(token["text"])
    specs = []
    for item in audit["payload"]["cues"]:
        specs.append((item["cue_id"], [" ".join(groups[item["cue_id"]])],
                      item["sec"]))
    unit = _unit(specs)
    assert [cue.cue_id for cue in unit.cues] == order
    unit.unit_id = audit["unit_id"]
    return unit


@pytest.mark.replay
def test_unit_0049_replay_equivalence_and_tiers(unit_0049_audit):
    """回放 30 字：ok、0 error、恰 2 条 tier=B（cue 108/109）、等价切分约束。"""
    unit = _unit_from_audit(unit_0049_audit)
    zh_text = unit_0049_audit["parsed"]["translations"][0]["zh_text"]
    budget = unit_line_budget(unit, _cfg())
    assert budget["cue_caps"] == [10, 8, 8]
    assert budget["cue_soft_caps"] == [12, 10, 10]
    assert budget["total_cap"] == 26
    assert budget["total_soft_cap"] == 32
    assert budget["total_line_cap"] == 120
    # 重建形状与审计 payload 的 cap 交叉核对（数值只来自 cue_line_budget）。
    assert [item["cap"] for item in unit_0049_audit["payload"]["cues"]] == \
        budget["cue_caps"]

    mapping = map_unit_to_cues(unit, zh_text, cfg=_cfg())
    segments = _segments(mapping)
    assert sum(segments) == 30 == _visible(mapping["target_text"])
    for value, soft in zip(segments, budget["cue_soft_caps"]):
        assert value <= soft
    spans = mapping["target_spans"]
    assert all(left < right for left, right in zip(spans, spans[1:]))
    assert "".join(fragment["raw_text"]
                   for fragment in mapping["fragments"]) == mapping["target_text"]
    assert _segments(map_unit_to_cues(unit, zh_text, cfg=_cfg())) == segments

    ok, violations, _ = _validate(unit, zh_text)
    assert ok is True
    assert _errors(violations) == []
    assert not any(item["check"] == "zh_line_budget_infeasible"
                   for item in violations)
    tolerance = _tolerance(violations)
    # 条数 = 段字数 > cap_c 的 cue 数；10/10/10 下恰 2 条（107 段 =cap 10 不报）。
    assert len(tolerance) == 2
    assert [item["cue_id"] for item in tolerance] == [108, 109]
    assert {item["cue_id"] for item in tolerance} == {108, 109}
    assert {item["tier"] for item in tolerance} == {"B"}
    assert all(item["retry_recommended"] is False for item in tolerance)


@pytest.mark.replay
def test_unit_0049_replay_translate_unit_single_call_no_retry(unit_0049_audit):
    """回放：_translate_unit 只调 1 次模型、tolerance_retries=0、status=ok。"""
    unit = _unit_from_audit(unit_0049_audit)
    zh_text = unit_0049_audit["parsed"]["translations"][0]["zh_text"]
    client, result, _ = _translate_unit(unit, [zh_text])
    assert client.calls == 1
    assert result["status"] == "ok"
    assert result["status"] != "failed"
    assert result["tolerance_retries"] == 0
    assert result["retries"] == 0
    tolerance = _tolerance(result["tolerance_warnings"])
    assert len(tolerance) == 2
    assert {item["cue_id"] for item in tolerance} == {108, 109}
    assert {item["tier"] for item in tolerance} == {"B"}
    assert all(item["retry_recommended"] is False for item in tolerance)


@pytest.mark.replay
def test_unit_0049_replay_metrics_zero_tolerance_retry(unit_0049_audit):
    """回放整条 process_video（临时目录）：metrics.tolerance_retry_units=0。"""
    unit = _unit_from_audit(unit_0049_audit)
    zh_text = unit_0049_audit["parsed"]["translations"][0]["zh_text"]
    tmp_root = TESTS_DIR / ".tmp" / "pytest" / "t048-tolerance"
    tmp_root.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="replay-", dir=str(tmp_root)))
    refine, subtitle = root / "refine", root / "subtitle"
    video_dir = refine / "t048"
    video_dir.mkdir(parents=True)
    subtitle.mkdir(parents=True)
    cues = list(unit.cues)
    (video_dir / "cues.json").write_text(
        json.dumps([cue.to_dict() for cue in cues], ensure_ascii=False),
        encoding="utf-8")
    write_en_srt(cues, subtitle / "t048.en.srt")
    (root / "courses.yaml").write_text(
        'courses:\n  verify-course:\n    videos: ["t048"]\n    domain: 测试域\n',
        encoding="utf-8")
    glossary = root / "glossary" / "verify-course"
    glossary.mkdir(parents=True)
    (glossary / "glossary.json").write_text(
        json.dumps({"course": "verify-course", "terms": []},
                   ensure_ascii=False), encoding="utf-8")
    client = _FakeClient([zh_text])
    metrics = translate.process_video(
        "t048", cfg=_cfg(), refine_dir=refine, subtitle_dir=subtitle,
        courses_path=root / "courses.yaml", glossary_dir=root / "glossary",
        client=client)
    assert client.calls == 1
    assert metrics["llm_calls"] == 1
    assert metrics["tolerance_retry_units"] == 0
    assert metrics["tolerance_warn_cues"] == 2
    assert (subtitle / "t048.srt").exists()
    assert not (video_dir / "translate" / "failure.json").exists()
    audits = sorted((video_dir / "translate" / "units").glob("*.json"))
    assert len(audits) == 1
    audit = json.loads(audits[0].read_text(encoding="utf-8"))
    assert audit["status"] == "ok"
    assert audit["tolerance_retries"] == 0
    # T-051 门表 #13：成功路径把**全部** warning 写进单元审计（不再白算
    # language_purity）；本单元含 YouTube，故两类 warning 并存。
    assert {item["check"] for item in audit["violations"]} == {
        "zh_cps_tolerance", "language_purity"}
    assert [item["cue_id"] for item in audit["violations"]
            if item["check"] == "zh_cps_tolerance"] == [108, 109]
