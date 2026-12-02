"""T-033 正式验收：行宽预算硬切分、zh_line_budget_infeasible、均衡切点、重试字数上限。

冻结契约见 docs/tasks/T-033-translation-line-budget-numeric-coverage.md §5–§9。
全部离线；fixture 复制自真实 job（只读 source，不改写 job 目录）。
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from pipeline.config import load_config
from pipeline.schema import Cue
from pipeline.semantic_units import (
    TranslationError,
    build_semantic_units,
    cue_line_budget,
    map_unit_to_cues,
    unit_line_budget,
)
from pipeline.translate_validate import validate_semantic_response

TESTS_DIR = Path(__file__).resolve().parent


@pytest.fixture
def case_dir():
    root = TESTS_DIR / ".tmp" / "pytest" / "t033-line-budget"
    root.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="case-", dir=root))


def _cfg(**overrides):
    cfg = load_config()
    for dotted, value in overrides.items():
        section, key = dotted.split("__", 1)
        cfg[section][key] = value
    return cfg


def _glossary():
    return {"course": "verify", "terms": []}


def _cues(lines_per_cue, *, duration=3.0):
    out, word_index = [], 0
    for cid, lines in enumerate(lines_per_cue):
        words = " ".join(lines).split()
        out.append(Cue(cue_id=cid, sentence_id=0,
                       word_span=(word_index, word_index + len(words) - 1),
                       start=cid * duration, end=(cid + 1) * duration,
                       en_lines=list(lines), zh_lines=[]))
        word_index += len(words)
    return out


def _unit(lines_per_cue, cfg=None):
    return build_semantic_units(_cues(lines_per_cue), _glossary(), cfg or _cfg())[0]


def _resp(unit, zh):
    return {"translations": [{"unit_id": unit.unit_id, "zh_text": zh}]}


def _visible(text):
    return len("".join(text.split()))


# ---------------------------------------------------------------------------
# 预算口径：唯一函数 cue_line_budget/unit_line_budget
# ---------------------------------------------------------------------------


def test_cue_line_budget_fold_line_rule_and_cap():
    """唯一口径：en2→1 行、en1→2 行、其余 0 行，与 total_max_lines 取小。

    T-048 起 cap = min(行宽 cap, 语速 cap)：3.0s cue 的 cps_cap=24，
    故 en1 行宽 40 不再直接等于 cap。T-051 把行宽 22 -> 20（en1 两行 40、
    en2 一行 20）。
    """
    cfg = _cfg()
    en2 = cue_line_budget(_cues([["alpha beta", "gamma delta"]])[0], cfg)
    en1 = cue_line_budget(_cues([["alpha beta"]])[0], cfg)
    en3 = cue_line_budget(_cues([["a", "b", "c"]])[0], cfg)
    assert en2["lines"] == 1 and en2["line_cap"] == 20 and en2["cps_cap"] == 24
    assert en2["cap"] == 20
    assert en1["lines"] == 2 and en1["line_cap"] == 40 and en1["cps_cap"] == 24
    assert en1["cap"] == 24
    assert en3["lines"] == 0 and en3["line_cap"] == 0 and en3["cap"] == 0
    # 取小：total_max_lines=2 时 en2 仍 1 行（3-2=1）。
    assert _cfg(split__total_max_lines=2) is not None
    assert cue_line_budget(_cues([["a b", "c d"]])[0], _cfg(split__total_max_lines=2))["lines"] == 0


def test_unit_line_budget_is_single_source_of_truth():
    """unit_line_budget 汇总有效 cap（行宽/语速取小）；translate/validate 只调用它。"""
    unit = _unit([["a b", "c d"], ["e f"], ["g h", "i j"], ["k l", "m n"]])
    budget = unit_line_budget(unit, _cfg())
    # 每 cue 3.0s -> cps_cap 24；en2 行宽 20、en1 行宽 40，取小后 [20,24,20,20]。
    assert budget["cue_caps"] == [20, 24, 20, 20]
    assert budget["total_cap"] == 84
    assert budget["total_cap"] == sum(budget["cue_caps"])
    assert budget["total_line_cap"] == 100
    assert budget["cue_line_caps"] == [20, 40, 20, 20]
    assert budget["cue_cps_caps"] == [24, 24, 24, 24]
    assert budget["total_lines"] == 5
    assert budget["zh_max_chars_per_line"] == 20
    assert [c["cue_id"] for c in budget["cues"]] == [0, 1, 2, 3]


# ---------------------------------------------------------------------------
# 均衡切点：80 字 / 4 cue（cap 20×4=80）全部合法且不丢字
# ---------------------------------------------------------------------------


def test_balanced_cuts_80_chars_4_cues_all_within_cap():
    """80 字/4 cue：每段 ≤20、切点严格递增、拼接原文不丢字。

    T-051（22->20）：T-033 原 85 字/fixture 的 Σcap 由 88 降到 80，85 字已超
    物理行宽（Σline_cap 也是 80），属旧契约超长译文；这里只把 fixture 收到
    Σcap 边界，不放大任何阈值。
    """
    unit = _unit([["alpha beta", "gamma delta"] for _ in range(4)])
    zh = "".join("甲乙丙丁戊"[i % 5] for i in range(80))
    ok, violations, mapping = validate_semantic_response(unit, _resp(unit, zh), _cfg())
    assert ok and not any(v["level"] == "error" for v in violations), violations
    caps = unit_line_budget(unit, _cfg())["cue_caps"]
    for frag, cap in zip(mapping["fragments"], caps):
        assert _visible(frag["zh_text"]) <= cap
    spans = mapping["target_spans"]
    assert all(a < b for a, b in zip(spans, spans[1:]))
    assert "".join(f["raw_text"] for f in mapping["fragments"]) == mapping["target_text"]
    assert _visible(mapping["target_text"]) == 80


def test_balanced_boundaries_use_minimal_shift(case_dir):
    """二次均衡从超限段向余量段平移，取满足 cap 的最小移动量。"""
    from pipeline.semantic_units import _balanced_boundaries
    unit = _unit([["a b", "c d"], ["e f", "g h"]])
    caps = unit_line_budget(unit, _cfg())["cue_caps"]
    assert caps == [20, 20]
    text = "".join("甲乙丙丁戊"[i % 5] for i in range(30))
    # 初值切点 25 使首段 25>20；满足 cap 的最小平移是移到 20（而非 8/19）。
    chosen, failure = _balanced_boundaries(unit, text, [], caps, [0, 25, 30])
    assert failure == {}
    assert chosen == [0, 20, 30]
    assert _visible(text[:chosen[1]]) == 20


def test_balanced_cuts_prefer_anchor_boundaries_and_minimal_shift():
    """切点优先保留锚内部不被切开、优先标点边界、同分歧靠前、最小移动。"""
    # 源 cue 各带一个数字锚；锚必须落在对应段内部且不被切开。
    lines = [["First 5 here"], ["Second 12 here"], ["Third 30 here"], ["Fourth 40 here"]]
    unit = _unit(lines)
    zh = "第一段5字在此，第二段12字在此，第三段30字在此，第四段40字在此完毕"
    ok, violations, mapping = validate_semantic_response(unit, _resp(unit, zh), _cfg())
    assert ok and not any(v["level"] == "error" for v in violations), violations
    caps = unit_line_budget(unit, _cfg())["cue_caps"]
    for frag, cap in zip(mapping["fragments"], caps):
        assert _visible(frag["zh_text"]) <= cap
    # 每个数字锚完整落在其 cue 段内，不被切点切开。
    for anchor in [a for a in mapping["anchors"] if a["kind"] == "number"]:
        assert any(f["target_span"][0] <= anchor["target_start"]
                   and anchor["target_end"] <= f["target_span"][1]
                   for f in mapping["fragments"])


# ---------------------------------------------------------------------------
# zh_line_budget_infeasible 场景
# ---------------------------------------------------------------------------


def test_infeasible_when_total_visible_exceeds_sum_cap():
    """总字数 > Σcap：zh_line_budget_infeasible 只记 warning（record_only）。"""
    unit = _unit([["alpha beta", "gamma delta"] for _ in range(4)])
    budget = unit_line_budget(unit, _cfg())
    assert budget["total_cap"] == 80
    zh = "".join("甲乙丙丁戊"[i % 5] for i in range(92))
    ok, violations, _ = validate_semantic_response(unit, _resp(unit, zh), _cfg())
    # T-055：预算不可行不再判失败，只保留 bad[] 中的 warning 供审计。
    assert ok is True
    assert not any(v["level"] == "error" for v in violations)
    bad = next(v for v in violations if v["check"] == "zh_line_budget_infeasible")
    assert bad["level"] == "warning"
    assert bad["record_only"] is True
    assert bad["total_visible"] == 92
    assert bad["total_cap"] == 80
    assert bad["cue_caps"] == {"0": 20, "1": 20, "2": 20, "3": 20}
    assert bad["deficit"] == 12
    assert set(bad["blocked_cue_ids"]) == {0, 1, 2, 3}


def test_infeasible_when_cap_zero_cue_must_carry_text():
    """cap_c==0 的 cue 必须承载文本时不可行：只记 warning，不失败。"""
    unit = _unit([["a", "b", "c"], ["d e f"]])
    assert unit_line_budget(unit, _cfg())["cue_caps"][0] == 0
    zh = "甲" * 30
    ok, violations, _ = validate_semantic_response(unit, _resp(unit, zh), _cfg())
    # T-055：D 档 record_only，不再中止作业。
    assert ok is True
    bad = next(v for v in violations if v["check"] == "zh_line_budget_infeasible")
    assert bad["level"] == "warning" and bad["record_only"] is True
    assert bad["deficit"] >= 1
    assert bad["cue_caps"]["0"] == 0
    assert 0 in bad["blocked_cue_ids"]
    assert "total_visible" in bad and "cue_caps" in bad and "deficit" in bad


def test_feasible_when_total_fits_sum_cap():
    """总字数 ≤ Σcap 时必须成功切出全部合法段。"""
    unit = _unit([["alpha beta", "gamma delta"] for _ in range(4)])
    for size in (40, 60, 76, 80):
        zh = "".join("甲乙丙丁戊"[i % 5] for i in range(size))
        ok, violations, mapping = validate_semantic_response(unit, _resp(unit, zh), _cfg())
        assert ok and not any(v["level"] == "error" for v in violations), (size, violations)
        caps = unit_line_budget(unit, _cfg())["cue_caps"]
        assert all(_visible(f["zh_text"]) <= cap
                   for f, cap in zip(mapping["fragments"], caps))


def test_top_level_error_code_stays_translation_failed(case_dir):
    """D 档预算不再产生 translation_failed；该错误码只留给 srt_missing 硬门。"""
    from pipeline import translate
    unit = _unit([["alpha beta", "gamma delta"] for _ in range(4)])
    zh = "".join("甲乙丙丁戊"[i % 5] for i in range(92))
    mapping = map_unit_to_cues(unit, zh, cfg=_cfg())  # T-055：不再 raise
    assert mapping["budget_warning"]["check"] == "zh_line_budget_infeasible"
    assert mapping["budget_warning"]["level"] == "warning"

    # 对照：缺译（srt_missing）仍是 error，仍以 translation_failed 抛出
    cues = _cues([["alpha beta", "gamma delta"]])
    with pytest.raises(TranslationError) as caught:
        translate._publish_bilingual(cues, {}, Path(case_dir) / "bilingual.srt",
                                     _cfg())
    assert caught.value.code == "translation_failed"
    assert any(v["check"] == "srt_missing" and v["level"] == "error"
               for v in caught.value.violations)


def test_legacy_zh_line_chars_and_line_budget_unchanged(case_dir):
    """既有 zh_line_chars / line_budget 用例语义不变（T-055 后为 warning）。"""
    # en2 单行 cue 放不下 30 字 → 仍由 zh_line_chars 兜底（非新码）。
    unit = _unit([["A short English cue", "with paired source lines"]])
    zh = "字" * 30
    ok, violations, _ = validate_semantic_response(unit, _resp(unit, zh), _cfg())
    # T-055：行宽越界只记 warning，单元照常发布。
    assert ok is True
    assert any(v["check"] == "zh_line_chars" and v["level"] == "warning"
               for v in violations)
    assert not any(v["check"] == "zh_line_budget_infeasible" for v in violations)


# ---------------------------------------------------------------------------
# 重试提示词带“总字数 ≤ Σcap”
# ---------------------------------------------------------------------------


def test_compress_feedback_includes_total_char_budget(case_dir):
    """_compress_feedback 追加“本单元中文总字数 ≤ Σcap”，数值来自统一函数。"""
    from pipeline import translate
    unit = _unit([["alpha beta", "gamma delta"] for _ in range(4)])
    budget = unit_line_budget(unit, _cfg())
    prompt = translate._compress_feedback(unit, [], None, _cfg())
    assert "字数预算" in prompt
    assert f"总字数 ≤ {budget['total_cap']}" in prompt
    assert f"每行 ≤{budget['zh_max_chars_per_line']}" in prompt
    assert f"行数合计 {budget['total_lines']}" in prompt


def test_prompt_templates_use_config_line_width():
    """T-051：行宽 20 必须进入首轮与重试提示词，模板不得再写死 22。"""
    from pipeline import translate
    unit = _unit([["A short English cue", "with paired source lines"]])
    assert "每行不超过 20 个非空白字符" in unit.prompt
    assert "每行不超过 22" not in unit.prompt
    assert "中文每秒不超过 8 字" in unit.prompt
    retry = translate._compress_feedback(unit, [], None, _cfg())
    # 重试模板只断言携带 cap/soft_cap/line_cap 数值（不依赖任何失败判据）
    budget = unit_line_budget(unit, _cfg())
    assert f"每行 ≤{budget['zh_max_chars_per_line']}" in retry
    assert f"总字数 ≤ {budget['total_cap']}" in retry
    assert "每行不超过 22" not in retry
    retry_with_prev = translate._compress_feedback(
        unit, [{"check": "zh_line_chars", "level": "warning",
                "reason": "21 字 > 20"}],
        None, _cfg(), previous_zh="上一轮二十一字的译文")
    assert "上一轮译文：上一轮二十一字的译文" in retry_with_prev
    assert "至少删 1 字" in retry_with_prev


# ---------------------------------------------------------------------------
# 真实 job 三次 attempt 离线重放（-k replay）
# fixture 由 verify 复制为测试数据，不改写 job 目录。
# ---------------------------------------------------------------------------


FIXTURE = TESTS_DIR / "fixtures" / "t033_unit_0003_replay.json"


def _replay_unit():
    """从 fixture 重建 unit_0003（source tokens/cues/numbers 全来自冻结审计）。"""
    from pipeline.semantic_units import SemanticUnit
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    raw = data["unit"]
    cues = [Cue.from_dict(item) for item in data["cues"]]
    unit = SemanticUnit(
        unit_id=raw["unit_id"], word_span=tuple(raw["word_span"]),
        source_cue_ids=raw["source_cue_ids"], en_text=raw["en_text"],
        cues=cues, tokens=raw["source_tokens"],
        term_occurrences=raw["term_occurrences"],
        numeric_occurrences=raw["numeric_occurrences"], payload=raw["payload"])
    return unit, data["attempts"]


def test_replay_three_attempts_all_pass_without_number_sequence(case_dir):
    """离线重放三次真实 attempt：成片成功，三次均不出现 number_sequence。"""
    unit, attempts = _replay_unit()
    assert len(attempts) == 3 and unit.unit_id == "unit_0003"
    ok_seen = False
    for index, zh in enumerate(attempts, start=1):
        ok, violations, mapping = validate_semantic_response(
            unit, {"translations": [{"unit_id": unit.unit_id, "zh_text": zh}]},
            _cfg(), warnings_path=case_dir / "warnings.json", attempt=index)
        assert not any(v["check"] == "number_sequence" for v in violations), index
        assert not any(v["check"] == "zh_line_budget_infeasible"
                       for v in violations if v["level"] == "error"), index
        if ok and not any(v["level"] == "error" for v in violations):
            ok_seen = True
    assert ok_seen  # 至少一次 attempt 全部硬项通过


def test_replay_attempt2_warning_has_extra_singular_article(case_dir):
    """attempt#2 的 warnings.json 含 extra、value='1'、hits 含“一”。"""
    unit, attempts = _replay_unit()
    path = case_dir / "warnings.json"
    ok, violations, mapping = validate_semantic_response(
        unit, {"translations": [{"unit_id": unit.unit_id, "zh_text": attempts[1]}]},
        _cfg(), warnings_path=path, attempt=2)
    assert ok and not any(v["level"] == "error" for v in violations), violations
    items = json.loads(path.read_text(encoding="utf-8"))["items"]
    extra = [i for i in items if i["attempt"] == 2 and i["type"] == "extra"]
    assert len(extra) == 1
    assert extra[0]["value"] == "1" and "一" in extra[0]["hits"]
    assert extra[0]["singular_article"] is True


@pytest.mark.parametrize("attempt_index", [1, 3])
def test_replay_attempt1_and_3_line_budget_within_cap(case_dir, attempt_index):
    """attempt#1/#3 每段 _visible≤cap_c、每行≤22、不切 ASCII 专名、锚不移动。"""
    unit, attempts = _replay_unit()
    ok, violations, mapping = validate_semantic_response(
        unit, {"translations": [{"unit_id": unit.unit_id,
                                 "zh_text": attempts[attempt_index - 1]}]},
        _cfg(), warnings_path=case_dir / "warnings.json", attempt=attempt_index)
    assert ok and not any(v["level"] == "error" for v in violations), violations
    assert not any(v["check"] in ("zh_line_chars", "zh_line_budget_infeasible")
                   for v in violations)
    caps = unit_line_budget(unit, _cfg())["cue_caps"]
    for frag, cap in zip(mapping["fragments"], caps):
        assert _visible(frag["zh_text"]) <= cap
    # 每行 ≤22 是折叠后口径（_fold_fragment → mapping["applied"]）。
    for applied in mapping["applied"].values():
        for line in applied.split("\n"):
            assert _visible(line) <= 22
    assert all(a < b for a, b in zip(mapping["target_spans"],
                                     mapping["target_spans"][1:]))
    # 拼接原文不丢字；ASCII 专名未被切点切开。
    assert "".join(f["raw_text"] for f in mapping["fragments"]) == mapping["target_text"]
    from pipeline.semantic_units import _splits_ascii_word
    text = mapping["target_text"]
    for cut in mapping["target_spans"][1:-1]:
        assert not _splits_ascii_word(text, cut[0])
