"""pipeline.arbitrate 单测（M9，canned response，全离线）。

覆盖 build_task（任务构造）、validate_response（§8.2 语义门逐条）、
apply_*（覆写应用）、renumber_sentences（确定性重编号）与模板契约
（R10：显式注入标记 + few-shot）。

不依赖 GPU / Ollama / 网络 / 真实视频数据；cfg 一律真实 config.yaml
（R9）或显式注入 dict 验证参数化路径。
"""

import json
from pathlib import Path

import pytest

from pipeline import arbitrate
from pipeline.config import SCRIPT_DIR, load_config
from pipeline.edits import validate_edits
from pipeline.schema import Annotation, Word

CFG = load_config()  # 真实 config.yaml（R9：min_new_sentence_words / punct_whitelist）

TEMPLATES_DIR = SCRIPT_DIR / "templates"


def make_words(texts):
    """构造带全局时间的词流（时间与仲裁判定无关，仅满足 schema）。"""
    words = []
    for k, text in enumerate(texts):
        gs = 100.0 + k * 0.5
        words.append(Word(
            text=text,
            start_time=0.1,
            end_time=0.6,
            global_start_time=gs,
            global_end_time=gs + 0.5,
        ))
    return words


def make_annotations(texts, sids, puncts=None, matches=None):
    """构造标注流；fallback 词 asr_span=None 且 punct_after=""（R5）。"""
    anns = []
    for i, text in enumerate(texts):
        match = matches[i] if matches else "exact"
        punct = puncts[i] if puncts else ""
        span = None if match == "fallback" else (i, i + 1)
        anns.append(Annotation(
            idx=i + 1, text=text, asr_span=span,
            punct_after=punct, match=match, sentence_id=sids[i]))
    return anns


def boundary_flag(span, ftype="long_run_on", evidence="e: run-on"):
    return {"type": ftype, "sentence_id": None,
            "word_span": list(span), "context": "ctx", "evidence": evidence}


def punct_flag(span, evidence="e: unmapped"):
    return {"type": "unmapped_region", "sentence_id": None,
            "word_span": list(span), "context": "ctx", "evidence": evidence}


def glossary_flag(span, evidence):
    return {"type": "glossary_ambiguous", "sentence_id": None,
            "word_span": list(span), "context": "ctx", "evidence": evidence}


GLOSSARY = {
    "course": "cs168", "source_repo": "test", "source_commit": "abc",
    "terms": [
        {"term": "Congestion Control", "aliases": [], "type": "term",
         "source": "t.md", "tier": "A", "definition": "控制发送方速率以避免过载",
         "zh": "拥塞控制", "policy": "translate"},
    ],
}


# ---------------------------------------------------------------------------
# build_task：任务构造
# ---------------------------------------------------------------------------

TEXTS = ["we", "send", "it", "into", "the", "network",
         "so", "packets", "drop",
         "next", "we", "talk"]


def _std_annotations():
    return make_annotations(TEXTS, [0] * 6 + [1] * 3 + [2] * 3)


def test_subdivide_1151_word_flag_windows_within_budget():
    """B2/B4：1151 词长 flag 细分为多窗，每窗词数与 prompt 预算达标。"""
    n = 1151
    texts = ["word"] * n
    puncts = ["," if (i + 1) % 50 == 0 else "" for i in range(n)]
    words = make_words(texts)
    anns = make_annotations(texts, [0] * n, puncts=puncts)
    flag = boundary_flag((0, n - 1), evidence="显示词数 1151 > 45")
    parts = arbitrate._subdivide_long_flag(
        flag, words=words, annotations=anns, glossary=None,
        cfg=CFG, atomic_spans=set())
    assert len(parts) > 1
    max_words = int(CFG["llm"]["max_flag_words"])
    max_tokens = int(CFG["llm"]["max_prompt_tokens"])
    assert all(e - s + 1 <= max_words for s, e in
               (tuple(p["word_span"]) for p in parts))
    for part in parts:
        task = arbitrate.build_task(
            part, words, anns, None, cfg=CFG, enforce_budget=False)
        assert arbitrate.estimate_tokens(task["prompt"]) <= max_tokens


def test_subdivide_seam_boundaries_revalidated_globally():
    """子窗各自合法但接缝处形成 2 词短句时，合并后全局门必须拒绝。"""
    texts = ["word"] * 9
    words = make_words(texts)
    anns = make_annotations(texts, [0] * 9)
    flag = boundary_flag((0, 8), evidence="subdivision seam")
    # 子窗 1 在接缝前 1 词（idx 4），子窗 2 在接缝后 1 词（idx 6）。
    records = [
        {"type": "boundary", "status": "applied",
         "applied": {"inserted": [4]}},
        {"type": "boundary", "status": "applied",
         "applied": {"inserted": [6]}},
    ]
    ok, reason = arbitrate._merged_boundary_seams_ok(
        flag, records, anns, cfg=CFG)
    assert not ok
    assert "new_boundary_side_under" in reason


def test_build_task_boundary_payload_and_prompt():
    words = make_words(TEXTS)
    flag = boundary_flag((6, 8), evidence="e: run-on 41 words")
    task = arbitrate.build_task(flag, words, _std_annotations(), None, cfg=CFG)
    assert task["type"] == "long_run_on"
    assert task["kind"] == "boundary"
    assert task["numbered_words"] == [[6, "so"], [7, "packets"], [8, "drop"]]
    assert task["context_before"] == [[i, TEXTS[i]] for i in range(6)]
    assert task["context_after"] == [[9, "next"], [10, "we"], [11, "talk"]]
    assert task["term"] is None
    assert task["schema"] == arbitrate.load_schema("sentence_ends")
    payload = json.loads(task["prompt"].split("仲裁材料（JSON）：", 1)[1])
    assert payload["target_span"] == [6, 8]
    assert payload["existing_ends"] == [8]
    assert payload["flag_type"] == "long_run_on"
    assert [x[0] for x in payload["target"]] == [6, 7, 8]
    # 提示词以注入数据收尾（M8 教训：显式批次标记 + 末尾注入；
    # M10b：boundary 类 payload compact 序列化）
    assert "仲裁材料（JSON）：" in task["prompt"]
    assert task["prompt"].rstrip().endswith(
        json.dumps(payload, ensure_ascii=False, indent=None).rstrip())


def test_build_task_boundary_candidates_payload():
    """M10 修正 B2 + M10b C1/C2：边界 payload 只列合法新增候选位，
    每项仅 编号 / idx / 切点前词（含句内标点）/ 切点后词 / §9.2 等级，
    不为每个候选重复整句上下文。

    _std_annotations 句界 0..5/6..8/9..11：已有句末 {5, 8, 11}（可保留
    /删除，不进候选）；4 "the" 冠词悬挂被共享谓词排除，1/9/10 词数
    不足被排除；候选仅 2/3/6/7（无句内标点、右词非连接词/介词 ->
    均为等级 4 兜底组）。
    """
    words = make_words(TEXTS)
    flag = boundary_flag((0, 11))
    task = arbitrate.build_task(flag, words, _std_annotations(), None, cfg=CFG)
    payload = json.loads(task["prompt"].split("仲裁材料（JSON）：", 1)[1])
    assert payload["candidates"] == [
        {"no": 1, "idx": 2, "left": "it", "right": "into", "level": 4},
        {"no": 2, "idx": 3, "left": "into", "right": "the", "level": 4},
        {"no": 3, "idx": 6, "left": "so", "right": "packets", "level": 4},
        {"no": 4, "idx": 7, "left": "packets", "right": "drop", "level": 4},
    ]
    # atomic_spans 排除候选位 2（与语义门同式 a <= idx < b）
    task2 = arbitrate.build_task(
        flag, words, _std_annotations(), None, cfg=CFG,
        atomic_spans=frozenset({(2, 3)}))
    payload2 = json.loads(task2["prompt"].split("仲裁材料（JSON）：", 1)[1])
    assert [c["idx"] for c in payload2["candidates"]] == [3, 6, 7]


def test_boundary_candidates_tier_prefers_levels_1_2():
    """M10b C1 分级优先：等级 1–2 组非空时候选集不含等级 3/4 位。"""
    anns = make_annotations(
        TEXTS, [0] * 12,
        puncts=["", "", ",", "", "", "", "", "", "", "", "", ""])
    flag = boundary_flag((0, 11))
    # 2 = "it" 句内逗号后（等级 1）、5 = "network" 连接词 so 前（等级 2）；
    # 等级 4 位 3/6/7/8 不进候选集
    assert arbitrate._boundary_candidates(flag, anns, cfg=CFG) == [2, 5]


def test_boundary_candidates_tier_downgrades_to_level_3():
    """等级 1–2 组为空才降级到等级 3（介词前）。"""
    texts = ["packets", "may", "arrive", "from", "the", "sender", "side",
             "queue"]
    anns = make_annotations(texts, [0] * 8)
    flag = boundary_flag((0, 7))
    # 2 = "arrive" 介词 from 前（等级 3）；无句内标点、右词非连接词
    assert arbitrate._boundary_candidates(flag, anns, cfg=CFG) == [2]


def test_boundary_candidates_tier_downgrades_to_level_4():
    """等级 1–3 组全空才降级到等级 4（兜底）。"""
    anns = make_annotations(TEXTS, [0] * 6 + [1] * 3 + [2] * 3)
    flag = boundary_flag((0, 11))
    assert arbitrate._boundary_candidates(flag, anns, cfg=CFG) == [2, 3, 6, 7]


def test_build_task_glossary_term_and_definition():
    words = make_words(TEXTS)
    anns = make_annotations(TEXTS, [0] * 9 + [1] * 3)
    evidence = ("'conestion control' ≈ 'Congestion Control' "
                "(score 0.97, tier A, term 'Congestion Control')")
    flag = glossary_flag((1, 2), evidence)
    task = arbitrate.build_task(flag, words, anns, GLOSSARY, cfg=CFG)
    assert task["kind"] == "glossary"
    assert task["term"] == {
        "term": "Congestion Control",
        "definition": "控制发送方速率以避免过载",
        "zh": "拥塞控制", "policy": "translate", "tier": "A",
    }
    payload = json.loads(task["prompt"].split("仲裁材料（JSON）：", 1)[1])
    assert payload["window_raw"] == "send it"
    assert payload["window_span"] == [1, 2]
    assert payload["proposed"] == "Congestion Control"
    assert payload["target_span"] == [0, 8]  # 所在句全句作为 target
    assert "definition" in json.dumps(payload, ensure_ascii=False)


def test_build_task_glossary_unknown_term_is_none():
    words = make_words(TEXTS)
    anns = make_annotations(TEXTS, [0] * 12)
    evidence = "'this network' ≈ 'Ghost Term' (score 0.80, tier B, term 'Ghost Term')"
    task = arbitrate.build_task(
        glossary_flag((3, 4), evidence), words, anns, GLOSSARY, cfg=CFG)
    assert task["term"] is None
    payload = json.loads(task["prompt"].split("仲裁材料（JSON）：", 1)[1])
    assert payload["term"] is None
    assert payload["proposed"] == "Ghost Term"


def test_build_task_glossary_evidence_without_glossary():
    words = make_words(TEXTS)
    anns = make_annotations(TEXTS, [0] * 12)
    evidence = "'conestion control' ≈ 'Congestion Control' (score 0.97, tier A, term 'Congestion Control')"
    task = arbitrate.build_task(
        glossary_flag((1, 2), evidence), words, anns, None, cfg=CFG)
    assert task["term"] is None


def test_build_task_unknown_flag_type_raises():
    with pytest.raises(ValueError, match="三类之外"):
        arbitrate.build_task(
            {"type": "weird", "word_span": [0, 1], "evidence": "e"},
            make_words(["a", "b"]), make_annotations(["a", "b"], [0, 0]),
            None, cfg=CFG)


def test_build_task_bad_word_span_raises():
    anns = make_annotations(["a", "b"], [0, 0])
    with pytest.raises(ValueError, match="word_span"):
        arbitrate.build_task(
            {"type": "tiny_sentence", "word_span": [1, 0], "evidence": "e"},
            make_words(["a", "b"]), anns, None, cfg=CFG)
    with pytest.raises(ValueError, match="越界"):
        arbitrate.build_task(
            {"type": "tiny_sentence", "word_span": [0, 5], "evidence": "e"},
            make_words(["a", "b"]), anns, None, cfg=CFG)


def test_build_task_punct_payload():
    texts = ["let", "us", "look", "at", "what", "happens", "next"]
    matches = ["exact"] * 4 + ["fallback"] * 2 + ["exact"]
    anns = make_annotations(texts, [0] * 7, matches=matches)
    words = make_words(texts)
    flag = punct_flag((0, 6))
    task = arbitrate.build_task(flag, words, anns, None, cfg=CFG)
    assert task["kind"] == "punct"
    payload = json.loads(task["prompt"].split("仲裁材料（JSON）：", 1)[1])
    assert payload["punct"] == [[i, ""] for i in range(7)]
    assert payload["no_punct_idx"] == [4, 5]
    assert "no_punct_idx" in task["prompt"]


def test_build_task_uses_tmp_templates_dir(tmp_path):
    template = (TEMPLATES_DIR / "arbitrate_boundary.md").read_text(encoding="utf-8")
    (tmp_path / "arbitrate_boundary.md").write_text(template, encoding="utf-8")
    words = make_words(TEXTS)
    flag = boundary_flag((6, 8))
    task = arbitrate.build_task(flag, words, _std_annotations(), None,
                                cfg=CFG, templates_dir=tmp_path)
    assert "仲裁材料（JSON）：" in task["prompt"]


# ---------------------------------------------------------------------------
# schemas/*.json 与 load_schema
# ---------------------------------------------------------------------------


def test_schema_files_exist_and_loader_matches():
    for name, key in (("sentence_ends", "sentence_ends"),
                      ("punct_assign", "punct_assign"),
                      ("verdict", "verdict")):
        path = Path(arbitrate.SCHEMAS_DIR) / f"{name}.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data == arbitrate.load_schema(name)
        assert data["required"] == [key]
        assert data["additionalProperties"] is False
    with pytest.raises(ValueError, match="未知 schema"):
        arbitrate.load_schema("nope")


def test_kind_schema_mapping():
    assert arbitrate.KIND_SCHEMA == {
        "boundary": "sentence_ends",
        "punct": "punct_assign",
        "glossary": "verdict",
    }


# ---------------------------------------------------------------------------
# validate_response：边界三类（sentence_ends 语义门）
# ---------------------------------------------------------------------------


def test_validate_boundary_accepts_new_boundaries():
    anns = make_annotations(TEXTS, [0] * 12)
    flag = boundary_flag((0, 11))
    # 5 = "network" 连接词 so 前（等级 2）：无更高等级候选时为唯一候选位
    ok, reason = arbitrate.validate_response(
        flag, {"sentence_ends": [5, 11]}, anns, cfg=CFG)
    assert (ok, reason) == (True, "")
    # M10b 分级：puncts[2]="," 使 2 升为等级 1，候选集 = 等级 1–2 组 {2, 5}
    anns2 = make_annotations(
        TEXTS, [0] * 12,
        puncts=["", "", ",", "", "", "", "", "", "", "", "", ""])
    ok, _ = arbitrate.validate_response(
        flag, {"sentence_ends": [2, 5, 11]}, anns2, cfg=CFG)
    assert ok
    # 等级 1–2 组非空时等级 4 位（8 = "drop" 后）收窄出局，集外拒绝
    ok, reason = arbitrate.validate_response(
        flag, {"sentence_ends": [2, 8, 11]}, anns2, cfg=CFG)
    assert not ok and reason == "new_end_not_in_candidates: 8"


def test_validate_boundary_rejects_out_of_span():
    anns = make_annotations(TEXTS, [0] * 12)
    flag = boundary_flag((0, 11))
    ok, reason = arbitrate.validate_response(
        flag, {"sentence_ends": [12]}, anns, cfg=CFG)
    assert not ok and "index_out_of_span" in reason


def test_validate_boundary_rejects_non_increasing():
    anns = make_annotations(TEXTS, [0] * 12)
    flag = boundary_flag((0, 11))
    for ends in ([5, 5], [6, 5]):
        ok, reason = arbitrate.validate_response(
            flag, {"sentence_ends": ends}, anns, cfg=CFG)
        assert not ok and reason == "sentence_ends_not_strictly_increasing"


def test_validate_boundary_rejects_sides_under_three_words():
    anns = make_annotations(TEXTS, [0] * 12)
    flag = boundary_flag((0, 11))
    ok, reason = arbitrate.validate_response(
        flag, {"sentence_ends": [1, 11]}, anns, cfg=CFG)  # 左侧 2 词
    assert not ok and "new_boundary_side_under_3_words" in reason
    ok, reason = arbitrate.validate_response(
        flag, {"sentence_ends": [10, 11]}, anns, cfg=CFG)  # 右侧 1 词
    assert not ok and "new_boundary_side_under_3_words" in reason


def test_validate_boundary_rejects_atomic_cut():
    anns = make_annotations(
        TEXTS, [0] * 12,
        puncts=["", "", "", "", "", "", "", ",", "", "", "", ""])
    flag = boundary_flag((0, 11))
    atomic = frozenset({(4, 6)})
    for ends in ([4, 11], [5, 11]):
        ok, reason = arbitrate.validate_response(
            flag, {"sentence_ends": ends}, anns,
            cfg=CFG, atomic_spans=atomic)
        assert not ok and "cuts_atomic_span" in reason
    ok, _ = arbitrate.validate_response(
        flag, {"sentence_ends": [7, 11]}, anns, cfg=CFG, atomic_spans=atomic)
    assert ok  # 7 在原子 span (4,6) 之外；puncts[7]="," 使 7 为等级 1 候选位


def test_validate_boundary_keeps_existing_end():
    anns = make_annotations(TEXTS, [0] * 12)
    flag = boundary_flag((0, 11))
    ok, _ = arbitrate.validate_response(
        flag, {"sentence_ends": [11]}, anns, cfg=CFG)
    assert ok  # 已有边界保留不受 3 词限制


def test_validate_boundary_delete_existing_merges_forward():
    anns = make_annotations(TEXTS, [0] * 6 + [1] * 6)
    flag = boundary_flag((0, 5))
    ok, _ = arbitrate.validate_response(
        flag, {"sentence_ends": []}, anns, cfg=CFG)
    assert ok  # 省略句末边界 = 与后一句合并
    # 合并后新插边界右侧按合并区域计（[2] 右侧延伸到后一句句末 11；
    # 2 = "it" 是合法切点，3 = "into" 介词悬挂已被候选位门排除）
    ok, reason = arbitrate.validate_response(
        flag, {"sentence_ends": [2]}, anns, cfg=CFG)
    assert (ok, reason) == (True, "")


def test_validate_boundary_cannot_remove_final_boundary():
    anns = make_annotations(TEXTS, [0] * 6 + [1] * 6)
    flag = boundary_flag((6, 11))  # 视频末句
    ok, reason = arbitrate.validate_response(
        flag, {"sentence_ends": []}, anns, cfg=CFG)
    assert not ok and reason == "cannot_remove_final_boundary"


def test_validate_boundary_rejects_forbidden_cut_points():
    """M10 修正候选位门：新插边界必须落在合法候选位（§9.2 共享谓词）。

    TEXTS = we send it into the network so packets drop next we talk：
    4 "the"（冠词）之后为禁止切点（两侧词数满足，集外仍拒绝）；另以
    M10 抽检真实违规形态验证："can can | take"（助动词悬挂）与
    "as high as | fifteen"（介词悬挂）均不在候选位。
    """
    anns = make_annotations(TEXTS, [0] * 12)
    flag = boundary_flag((0, 11))
    ok, reason = arbitrate.validate_response(
        flag, {"sentence_ends": [4, 11]}, anns, cfg=CFG)
    assert not ok and reason == "new_end_not_in_candidates: 4"
    # can can | take
    texts2 = ["the", "queue", "can", "can", "take", "up", "to", "five"]
    flag2 = boundary_flag((0, 7))
    ok, reason = arbitrate.validate_response(
        flag2, {"sentence_ends": [3, 7]},
        make_annotations(texts2, [0] * 8), cfg=CFG)
    assert not ok and reason == "new_end_not_in_candidates: 3"
    # as high as | fifteen
    texts3 = ["routers", "queue", "as", "high", "as", "fifteen",
              "items", "arrive"]
    flag3 = boundary_flag((0, 7))
    ok, reason = arbitrate.validate_response(
        flag3, {"sentence_ends": [4, 7]},
        make_annotations(texts3, [0] * 8), cfg=CFG)
    assert not ok and reason == "new_end_not_in_candidates: 4"
    # 已有句末不受候选位限制（保留/删除语义不变）
    ok, _ = arbitrate.validate_response(
        flag, {"sentence_ends": [11]}, anns, cfg=CFG)
    assert ok


def test_validate_boundary_rejects_shape_violations():
    anns = make_annotations(TEXTS, [0] * 12)
    flag = boundary_flag((0, 11))
    cases = [
        {"sentence_ends": [5], "note": "x"},   # 未知字段（自由文本通道）
        {"sentence_ends": "5"},
        {"sentence_ends": [True]},
        {"sentence_ends": ["5"]},
        {},
    ]
    for resp in cases:
        ok, reason = arbitrate.validate_response(
            flag, resp, anns, cfg=CFG)
        assert not ok, (resp, reason)


def test_validate_unknown_flag_type_rejected():
    anns = make_annotations(TEXTS, [0] * 12)
    ok, reason = arbitrate.validate_response(
        {"type": "weird", "word_span": [0, 1], "evidence": "e"},
        {"whatever": 1}, anns, cfg=CFG)
    assert not ok and "unknown_flag_type" in reason


def test_validate_non_dict_response_rejected():
    anns = make_annotations(TEXTS, [0] * 12)
    for resp in ("accept", [1, 2], None):
        ok, reason = arbitrate.validate_response(
            boundary_flag((0, 11)), resp, anns, cfg=CFG)
        assert not ok and "response_not_object" in reason


# ---------------------------------------------------------------------------
# validate_response：unmapped_region（punct_assign 语义门）
# ---------------------------------------------------------------------------

PUNCT_TEXTS = ["let", "us", "look", "at", "what", "happens", "next"]


def _punct_annotations(puncts=None, matches=None):
    return make_annotations(PUNCT_TEXTS, [0] * 7,
                            puncts=puncts, matches=matches)


def test_validate_punct_accepts_empty_position():
    anns = _punct_annotations()
    ok, reason = arbitrate.validate_response(
        punct_flag((0, 6)), {"punct_assign": [{"idx": 2, "p": "."}]},
        anns, cfg=CFG)
    assert (ok, reason) == (True, "")


def test_validate_punct_rejects_whitelist_external():
    anns = _punct_annotations()
    for p in ("-", "。", "..", ""):
        ok, reason = arbitrate.validate_response(
            punct_flag((0, 6)), {"punct_assign": [{"idx": 2, "p": p}]},
            anns, cfg=CFG)
        assert not ok and "punct_not_allowed" in reason


def test_validate_punct_rejects_out_of_span():
    anns = _punct_annotations()
    ok, reason = arbitrate.validate_response(
        punct_flag((0, 6)), {"punct_assign": [{"idx": 7, "p": "."}]},
        anns, cfg=CFG)
    assert not ok and "index_out_of_span" in reason


def test_validate_punct_rejects_fallback_word_r5():
    matches = ["exact"] * 4 + ["fallback"] * 3
    anns = _punct_annotations(matches=matches)
    ok, reason = arbitrate.validate_response(
        punct_flag((0, 6)), {"punct_assign": [{"idx": 4, "p": "."}]},
        anns, cfg=CFG)
    assert not ok and "fallback_word_untouchable" in reason


def test_validate_punct_rejects_occupied_position():
    anns = _punct_annotations(puncts=["", "", "", "", "", "", ","])
    ok, reason = arbitrate.validate_response(
        punct_flag((0, 6)), {"punct_assign": [{"idx": 6, "p": "."}]},
        anns, cfg=CFG)
    assert not ok and "punct_occupied" in reason


def test_validate_punct_rejects_duplicates_and_bad_items():
    anns = _punct_annotations()
    flag = punct_flag((0, 6))
    cases = [
        {"punct_assign": [{"idx": 2, "p": "."}, {"idx": 2, "p": ","}]},
        {"punct_assign": [{"idx": 2, "p": ".", "x": 1}]},
        {"punct_assign": [{"idx": "2", "p": "."}]},
        {"punct_assign": [{"idx": 2}]},
        {"punct_assign": "x"},
        {"punct_assign": [{"idx": 2, "p": "."}], "note": 1},
    ]
    for resp in cases:
        ok, reason = arbitrate.validate_response(flag, resp, anns, cfg=CFG)
        assert not ok, (resp, reason)


# ---------------------------------------------------------------------------
# validate_response：glossary_ambiguous（verdict 语义门）
# ---------------------------------------------------------------------------


def test_validate_verdict_accepts_accept_and_reject():
    anns = make_annotations(TEXTS, [0] * 12)
    flag = glossary_flag((3, 4), "'this network' ≈ 'ISP Network' (score 0.87, tier A, term 'ISP Network')")
    for value in ("accept", "reject"):
        ok, reason = arbitrate.validate_response(
            flag, {"verdict": value}, anns, cfg=CFG)
        assert (ok, reason) == (True, "")


def test_validate_verdict_rejects_illegal_values_and_shape():
    anns = make_annotations(TEXTS, [0] * 12)
    flag = glossary_flag((3, 4), "e")
    cases = [
        {"verdict": "maybe"},
        {"verdict": "ACCEPT"},
        {"verdict": None},
        {"verdict": "accept", "why": "x"},
        {},
    ]
    for resp in cases:
        ok, reason = arbitrate.validate_response(flag, resp, anns, cfg=CFG)
        assert not ok, (resp, reason)


# ---------------------------------------------------------------------------
# cfg 参数化（R9：缺键报错、注入生效）
# ---------------------------------------------------------------------------


def test_validate_missing_cfg_key_raises_r9():
    anns = make_annotations(TEXTS, [0] * 12)
    with pytest.raises(ValueError, match="min_new_sentence_words"):
        arbitrate.validate_response(
            boundary_flag((0, 11)), {"sentence_ends": [5, 11]}, anns, cfg={})
    with pytest.raises(ValueError, match="punct_whitelist"):
        arbitrate.validate_response(
            punct_flag((0, 6)), {"punct_assign": [{"idx": 2, "p": "."}]},
            _punct_annotations(), cfg={})


def test_validate_cfg_injection_changes_threshold():
    anns = make_annotations(TEXTS, [0] * 12)
    flag = boundary_flag((0, 11))
    strict = {"nlp": {"min_new_sentence_words": 7},
              "llm": {"punct_whitelist": CFG["llm"]["punct_whitelist"]}}
    ok, reason = arbitrate.validate_response(
        flag, {"sentence_ends": [2, 8, 11]}, anns, cfg=strict)
    assert not ok and "under_7_words" in reason
    # M10b 分级：puncts[2]="," 使 2 为等级 1 候选位，[2,5,11] 在默认阈值下合法
    anns2 = make_annotations(
        TEXTS, [0] * 12,
        puncts=["", "", ",", "", "", "", "", "", "", "", "", ""])
    ok, _ = arbitrate.validate_response(
        flag, {"sentence_ends": [2, 5, 11]}, anns2, cfg=CFG)
    assert ok


# ---------------------------------------------------------------------------
# apply_*：覆写应用
# ---------------------------------------------------------------------------


def test_apply_sentence_ends_split_assigns_new_ids():
    # puncts[2]/puncts[8]="," 使 2/8 为等级 1 候选位（M10b 分级候选集）
    anns = make_annotations(
        TEXTS, [5] * 12,
        puncts=["", "", ",", "", "", "", "", "", ",", "", "", ""])
    flag = boundary_flag((0, 11))
    resp = {"sentence_ends": [2, 8, 11]}  # 末句句末边界须显式保留
    ok, _ = arbitrate.validate_response(flag, resp, anns, cfg=CFG)
    assert ok
    summary = arbitrate.apply_sentence_ends(flag, resp, anns)
    assert summary == {"inserted": [2, 8], "removed": [], "kept": [11],
                       "region_end": 11}
    # 新 id 从现最大 id+1 递增（此处最大为 5）；段划分 0..2 / 3..8 / 9..11
    assert [a.sentence_id for a in anns] == [5] * 3 + [6] * 6 + [7] * 3
    # 重编号收敛 + 幂等 + 数据仍合法（to_dict 走全字段校验）
    assert arbitrate.renumber_sentences(anns) == 3
    assert [a.sentence_id for a in anns] == [0] * 3 + [1] * 6 + [2] * 3
    assert arbitrate.renumber_sentences(anns) == 3
    for a in anns:
        a.to_dict()


def test_apply_sentence_ends_merge_forward():
    anns = make_annotations(TEXTS, [0] * 5 + [1] * 7)
    flag = boundary_flag((0, 4))
    resp = {"sentence_ends": []}
    ok, _ = arbitrate.validate_response(flag, resp, anns, cfg=CFG)
    assert ok
    summary = arbitrate.apply_sentence_ends(flag, resp, anns)
    assert summary["removed"] == [4] and summary["region_end"] == 11
    assert [a.sentence_id for a in anns] == [0] * 12
    assert arbitrate.renumber_sentences(anns) == 1


def test_apply_sentence_ends_keep_only_existing_is_noop():
    anns = make_annotations(TEXTS, [0] * 5 + [1] * 7)
    flag = boundary_flag((0, 4))
    resp = {"sentence_ends": [4]}
    ok, _ = arbitrate.validate_response(flag, resp, anns, cfg=CFG)
    assert ok
    summary = arbitrate.apply_sentence_ends(flag, resp, anns)
    assert summary == {"inserted": [], "removed": [], "kept": [4],
                       "region_end": 4}
    assert [a.sentence_id for a in anns] == [0] * 5 + [1] * 7


def test_apply_sentence_ends_merge_with_inserted_boundary():
    """省略句末边界 + 句内新边界：合并尾段获得新 id 而非并入后句。"""
    anns = make_annotations(TEXTS, [0] * 6 + [1] * 6)
    flag = boundary_flag((0, 5))
    resp = {"sentence_ends": [2]}
    ok, _ = arbitrate.validate_response(flag, resp, anns, cfg=CFG)
    assert ok
    summary = arbitrate.apply_sentence_ends(flag, resp, anns)
    assert summary["removed"] == [5] and summary["region_end"] == 11
    # 合并尾段 = 新句子：新 id 从现最大 id+1 递增（最大为 1 -> 2）
    assert [a.sentence_id for a in anns] == [0] * 3 + [2] * 9
    assert arbitrate.renumber_sentences(anns) == 2


def test_apply_sentence_ends_raises_on_invalid_resp():
    anns = make_annotations(TEXTS, [0] * 12)
    with pytest.raises(ValueError, match="越界"):
        arbitrate.apply_sentence_ends(
            boundary_flag((0, 11)), {"sentence_ends": [12]}, anns)
    with pytest.raises(ValueError, match="不可删除"):
        arbitrate.apply_sentence_ends(
            boundary_flag((6, 11)), {"sentence_ends": []}, anns)


def test_apply_punct_assign_writes_only_punct():
    texts = PUNCT_TEXTS
    anns = _punct_annotations()
    flag = punct_flag((0, 6))
    resp = {"punct_assign": [{"idx": 2, "p": "."}, {"idx": 4, "p": ","}]}
    ok, _ = arbitrate.validate_response(flag, resp, anns, cfg=CFG)
    assert ok
    applied = arbitrate.apply_punct_assign(flag, resp, anns)
    assert applied == [[2, "."], [4, ","]]
    assert [a.punct_after for a in anns] == ["", "", ".", "", ",", "", ""]
    assert [a.text for a in anns] == texts  # 文本不动（§8.2）


def test_apply_punct_assign_raises_on_out_of_span():
    anns = _punct_annotations()
    with pytest.raises(ValueError, match="越界"):
        arbitrate.apply_punct_assign(
            punct_flag((0, 6)), {"punct_assign": [{"idx": 9, "p": "."}]}, anns)


# ---------------------------------------------------------------------------
# apply_verdict：accept -> llm edit（不豁免，过全部门）
# ---------------------------------------------------------------------------


def _pad_words(prefix, total):
    words = make_words(prefix)
    base = 100.0 + len(words) * 0.5
    for k in range(total - len(words)):
        gs = base + k * 0.5
        words.append(Word(
            text=f"pad{k:02d}", start_time=0.1, end_time=0.6,
            global_start_time=gs, global_end_time=gs + 0.5))
    return words


def test_apply_verdict_reject_returns_none():
    flag = glossary_flag((0, 1), "'this network' ≈ 'ISP Network' (score 0.87, tier A, term 'ISP Network')")
    assert arbitrate.apply_verdict(flag, {"verdict": "reject"}) is None


def test_apply_verdict_accept_builds_llm_edit_passing_all_gates():
    words = _pad_words(["conestion", "control"], 30)
    evidence = ("'conestion control' ≈ 'Congestion Control' "
                "(score 0.97, tier A, term 'Congestion Control')")
    flag = glossary_flag((0, 1), evidence)
    edit = arbitrate.apply_verdict(flag, {"verdict": "accept"})
    assert edit is not None
    assert edit.op == "replace" and edit.span == (0, 1)
    assert edit.source == "llm" and edit.text == "Congestion Control"
    assert edit.reason == "llm:glossary:Congestion Control"
    # 不传 tier_a_spans：不享受豁免，仍须通过 M1 全部门
    accepted, rejected = validate_edits([edit], words, config=load_config())
    assert accepted == [edit]
    assert rejected == []


def test_apply_verdict_accept_edit_rejected_by_similarity_gate():
    """llm edit 无豁免：相似度门同式度量超阈值即被拒（R6 记录）。"""
    words = _pad_words(["xyzzy", "qqq"], 30)
    evidence = ("'xyzzy qqq' ≈ 'Congestion Control' "
                "(score 0.97, tier A, term 'Congestion Control')")
    flag = glossary_flag((0, 1), evidence)
    edit = arbitrate.apply_verdict(flag, {"verdict": "accept"})
    accepted, rejected = validate_edits([edit], words, config=load_config())
    assert accepted == []
    assert len(rejected) == 1 and "reject_reason" in rejected[0]


def test_apply_verdict_bad_evidence_raises():
    flag = glossary_flag((0, 1), "not-a-valid-evidence")
    with pytest.raises(ValueError, match="evidence 无法解析"):
        arbitrate.apply_verdict(flag, {"verdict": "accept"})


def test_parse_glossary_evidence_matrix():
    good = ("'this network' ≈ 'ISP Network' "
            "(score 0.87, tier A, term 'ISP Network')")
    info = arbitrate.parse_glossary_evidence(good)
    assert info == {"raw": "this network", "surface": "ISP Network",
                    "score": 0.87, "tier": "A", "term": "ISP Network"}
    # 撇号触发 repr 双引号样式
    info = arbitrate.parse_glossary_evidence(
        '"it\'s network" ≈ "it\'s Network" (score 0.90, tier B, term "it\'s Network")')
    assert info["term"] == "it's Network"
    # surface 自身含 " ≈ " -> 贪心回退
    info = arbitrate.parse_glossary_evidence(
        "'a' ≈ 'b ≈ c' (score 0.75, tier C, term 'b ≈ c')")
    assert info["raw"] == "a" and info["surface"] == "b ≈ c"
    assert arbitrate.parse_glossary_evidence("garbage") is None
    assert arbitrate.parse_glossary_evidence(
        "'x' ≈ 123 (score 0.80, tier A, term 'x')") is None


# ---------------------------------------------------------------------------
# renumber_sentences：确定性
# ---------------------------------------------------------------------------


def test_renumber_sentences_deterministic_and_idempotent():
    anns = make_annotations(TEXTS, [7, 7, 3, 3, 3, 0, 0, 9, 9, 9, 9, 9])
    assert arbitrate.renumber_sentences(anns) == 4
    assert [a.sentence_id for a in anns] == [0, 0, 1, 1, 1, 2, 2, 3, 3, 3, 3, 3]
    assert arbitrate.renumber_sentences(anns) == 4
    assert [a.sentence_id for a in anns] == [0, 0, 1, 1, 1, 2, 2, 3, 3, 3, 3, 3]


def test_renumber_sentences_keeps_none():
    anns = make_annotations(TEXTS[:4], [None, 5, 5, 5])
    assert arbitrate.renumber_sentences(anns) == 1
    assert [a.sentence_id for a in anns] == [None, 0, 0, 0]


# ---------------------------------------------------------------------------
# 模板契约（R10 + M8 教训回归）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind,output_key", [
    ("boundary", "sentence_ends"),
    ("punct", "punct_assign"),
    ("glossary", "verdict"),
])
def test_templates_contract(kind, output_key):
    """R10：模板存在、以显式「仲裁材料（JSON）：」标记 + {{payload}} 收尾，
    含 >= 2 条 few-shot 示例与固定输出格式说明。"""
    path = TEMPLATES_DIR / f"arbitrate_{kind}.md"
    text = path.read_text(encoding="utf-8")
    assert text.rstrip().endswith("{{payload}}")
    assert "仲裁材料（JSON）：" in text
    assert text.count("示例") >= 2
    assert output_key in text
    # 显式标记必须在注入占位符之前（先声明材料，再注入数据）
    assert text.index("仲裁材料（JSON）：") < text.index("{{payload}}")


def test_template_payload_marker_renders_as_trailing_data():
    """渲染后提示词末尾正是注入的 JSON（回归 M8「凭记忆自造」问题）。"""
    words = make_words(TEXTS)
    flag = boundary_flag((6, 8))
    task = arbitrate.build_task(flag, words, _std_annotations(), None, cfg=CFG)
    rendered = task["prompt"]
    assert rendered.rstrip().endswith(
        json.dumps(json.loads(rendered.split("仲裁材料（JSON）：", 1)[1]),
                   ensure_ascii=False, indent=None).rstrip())
