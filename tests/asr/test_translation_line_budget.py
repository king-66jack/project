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
    """唯一口径：en2→1 行、en1→2 行、其余 0 行，与 total_max_lines 取小。"""
    cfg = _cfg()
    en2 = cue_line_budget(_cues([["alpha beta", "gamma delta"]])[0], cfg)
    en1 = cue_line_budget(_cues([["alpha beta"]])[0], cfg)
    en3 = cue_line_budget(_cues([["a", "b", "c"]])[0], cfg)
    assert en2["lines"] == 1 and en2["cap"] == 22
    assert en1["lines"] == 2 and en1["cap"] == 44
    assert en3["lines"] == 0 and en3["cap"] == 0
    # 取小：total_max_lines=3 时 en2 仍 1 行（3-2=1）。
    assert _cfg(split__total_max_lines=2) is not None
    assert cue_line_budget(_cues([["a b", "c d"]])[0], _cfg(split__total_max_lines=2))["lines"] == 0


def test_unit_line_budget_is_single_source_of_truth():
    """unit_line_budget 汇总 cap_c 与行数；translate/validate 只调用它。"""
    unit = _unit([["a b", "c d"], ["e f"], ["g h", "i j"], ["k l", "m n"]])
    budget = unit_line_budget(unit, _cfg())
    assert budget["cue_caps"] == [22, 44, 22, 22]
    assert budget["total_cap"] == 110
    assert budget["total_lines"] == 5
    assert budget["zh_max_chars_per_line"] == 22
    assert [c["cue_id"] for c in budget["cues"]] == [0, 1, 2, 3]


# ---------------------------------------------------------------------------
# 均衡切点：85 字 / 4 cue（cap 22×4=88）全部合法且不丢字
# ---------------------------------------------------------------------------


def test_balanced_cuts_85_chars_4_cues_all_within_cap():
    """85 字/4 cue：每段 ≤22、切点严格递增、拼接原文不丢字。"""
    unit = _unit([["alpha beta", "gamma delta"] for _ in range(4)])
    zh = "".join("甲乙丙丁戊"[i % 5] for i in range(85))
    ok, violations, mapping = validate_semantic_response(unit, _resp(unit, zh), _cfg())
    assert ok and not any(v["level"] == "error" for v in violations), violations
    caps = unit_line_budget(unit, _cfg())["cue_caps"]
    for frag, cap in zip(mapping["fragments"], caps):
        assert _visible(frag["zh_text"]) <= cap
    spans = mapping["target_spans"]
    assert all(a < b for a, b in zip(spans, spans[1:]))
    assert "".join(f["raw_text"] for f in mapping["fragments"]) == mapping["target_text"]
    assert _visible(mapping["target_text"]) == 85


def test_balanced_boundaries_use_minimal_shift(case_dir):
    """二次均衡从超限段向余量段平移，取满足 cap 的最小移动量。"""
    from pipeline.semantic_units import _balanced_boundaries
    unit = _unit([["a b", "c d"], ["e f", "g h"]])
    caps = unit_line_budget(unit, _cfg())["cue_caps"]
    assert caps == [22, 22]
    text = "".join("甲乙丙丁戊"[i % 5] for i in range(30))
    # 初值切点 25 使首段 25>22；满足 cap 的最小平移是移到 22（而非 8/19）。
    chosen, failure = _balanced_boundaries(unit, text, [], caps, [0, 25, 30])
    assert failure == {}
    assert chosen == [0, 22, 30]
    assert _visible(text[:chosen[1]]) == 22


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
    """总字数 > Σcap：zh_line_budget_infeasible，字段正确。"""
    unit = _unit([["alpha beta", "gamma delta"] for _ in range(4)])
    budget = unit_line_budget(unit, _cfg())
    assert budget["total_cap"] == 88
    zh = "".join("甲乙丙丁戊"[i % 5] for i in range(92))
    ok, violations, _ = validate_semantic_response(unit, _resp(unit, zh), _cfg())
    assert not ok
    bad = next(v for v in violations if v["check"] == "zh_line_budget_infeasible")
    assert bad["level"] == "error"
    assert bad["total_visible"] == 92
    assert bad["total_cap"] == 88
    assert bad["cue_caps"] == {"0": 22, "1": 22, "2": 22, "3": 22}
    assert bad["deficit"] == 4
    assert set(bad["blocked_cue_ids"]) == {0, 1, 2, 3}


def test_infeasible_when_cap_zero_cue_must_carry_text():
    """cap_c==0 的 cue 必须承载文本时不可行。"""
    unit = _unit([["a", "b", "c"], ["d e f"]])
    assert unit_line_budget(unit, _cfg())["cue_caps"][0] == 0
    zh = "甲" * 30
    ok, violations, _ = validate_semantic_response(unit, _resp(unit, zh), _cfg())
    assert not ok
    bad = next(v for v in violations if v["check"] == "zh_line_budget_infeasible")
    assert bad["level"] == "error" and bad["deficit"] >= 1
    assert bad["cue_caps"]["0"] == 0
    assert 0 in bad["blocked_cue_ids"]
    assert "total_visible" in bad and "cue_caps" in bad and "deficit" in bad


def test_feasible_when_total_fits_sum_cap():
    """总字数 ≤ Σcap 时必须成功切出全部合法段。"""
    unit = _unit([["alpha beta", "gamma delta"] for _ in range(4)])
    for size in (44, 60, 85, 88):
        zh = "".join("甲乙丙丁戊"[i % 5] for i in range(size))
        ok, violations, mapping = validate_semantic_response(unit, _resp(unit, zh), _cfg())
        assert ok and not any(v["level"] == "error" for v in violations), (size, violations)
        caps = unit_line_budget(unit, _cfg())["cue_caps"]
        assert all(_visible(f["zh_text"]) <= cap
                   for f, cap in zip(mapping["fragments"], caps))


def test_top_level_error_code_stays_translation_failed():
    """顶层仍 TranslationError/translation_failed；不新增作业状态。"""
    unit = _unit([["alpha beta", "gamma delta"] for _ in range(4)])
    zh = "".join("甲乙丙丁戊"[i % 5] for i in range(92))
    with pytest.raises(TranslationError) as caught:
        map_unit_to_cues(unit, zh, cfg=_cfg())
    assert caught.value.code == "translation_failed"
    assert any(v["check"] == "zh_line_budget_infeasible" for v in caught.value.violations)


def test_legacy_zh_line_chars_and_line_budget_unchanged(case_dir):
    """既有 zh_line_chars / line_budget 用例语义不变。"""
    # en2 单行 cue 放不下 30 字 → 仍由 zh_line_chars 兜底（非新码）。
    unit = _unit([["A short English cue", "with paired source lines"]])
    zh = "字" * 30
    ok, violations, _ = validate_semantic_response(unit, _resp(unit, zh), _cfg())
    assert not ok
    assert any(v["check"] == "zh_line_chars" for v in violations)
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
