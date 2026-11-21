"""mine/match/review 单测（M8 Phase 1 + Phase 2 compile/zh 提案 + Phase 3 编译与运行期匹配）。

全离线：不依赖 GPU / Ollama / 网络 / 真实数据；落盘一律 tmp_path。
覆盖卡片验收点：频次阈值（R9）/ 大写 n-gram / 缩写折叠 / AS≠as /
自动 apply 阈值 / 灰区 / 方向 2 补充候选 / candidates.tsv 生成与读回 /
compile 决策矩阵 / zh_review.tsv 生成与读回 / Ollama 契约（§11，HTTP
薄函数 monkeypatch 为 canned response）/ apply_zh_review 决策矩阵 /
build_glossary 编排 / 运行期术语匹配 matched-no-op 与灰区 flag。
"""

import json

import pytest

import glossary_engine.build as build_mod
import glossary_engine.zh_compile as zh_compile
from glossary_engine.build import (
    build_compile,
    build_glossary,
    build_match,
    build_mine,
    merge_manual_supplements,
)
from glossary_engine.match import fold_abbreviations, match_candidates
from glossary_engine.mine import (
    _mining_min_freq,
    _mining_stopwords,
    mine_candidates,
    mine_transcript,
)
from glossary_engine.review import (
    COLUMNS,
    ZH_COLUMNS,
    apply_zh_review,
    compile_candidates,
    generate_candidates_tsv,
    generate_zh_review_tsv,
    read_candidates_tsv,
    read_zh_review_tsv,
)
from glossary_engine.schema import validate_glossary
from pipeline.config import load_config
from pipeline.edits import validate_edits
from pipeline.nlp_a import (
    build_glossary_edits,
    build_glossary_flags,
    glossary_tier_a_spans,
    scan_glossary,
)
from pipeline.schema import Word

CFG = {
    "glossary": {
        "auto_apply_score": 0.85,
        "gray_zone_low": 0.65,
        "min_fuzzy_term_len": 4,
        "acronym_max_len": 4,
        # M9 Part 0 降噪与恢复（与 config.yaml 基线一致）
        "flag_min_score": 0.75,
        "max_occurrences_per_term": 3,
        "max_flags_per_video": 80,
        "max_term_words": 6,
        # M10 修正（与 config.yaml 基线一致）：A1 flag 通道 lev 门 +
        # A2 纠错通道 Tier 限定
        "flag_max_distance": 0.15,
        "correction_tiers": ["A"],
        # B1–B4（与 config.yaml 基线一致）
        "fuzzy_auto_apply": False,
        "surface_stopword_guard": True,
        "exact_corrections": [
            {"from": "close network", "to": "Clos network"},
            {"from": "closed network", "to": "Clos network"},
            {"from": "close networks", "to": "Clos networks"},
            {"from": "closed networks", "to": "Clos networks"},
            {"from": "close topology", "to": "Clos topology"},
            {"from": "closed topology", "to": "Clos topology"},
            {"from": "close topologies", "to": "Clos topologies"},
            {"from": "closed topologies", "to": "Clos topologies"},
            {"from": "bissection", "to": "bisection"},
        ],
    },
    # 大小写恢复的 stopword 守卫读 mining.stopwords（config 的缩影，
    # 覆盖实测 "am"->"AM" 危险重合）
    "mining": {"stopwords": ["am", "as", "is", "it", "at", "or", "so", "no",
                             "do", "up", "if", "an", "be", "by", "of", "to",
                             "in", "can", "may", "has", "was", "are", "did",
                             "the", "a", "and", "we", "not", "it's"]},
}

# 测试用 stoplist（config mining.stopwords 的缩影；只挡纯频次记录）
STOP = frozenset({"the", "a", "an", "and", "we", "in", "test"})


def _term(term: str, tier: str = "A", aliases: list[str] | None = None) -> dict:
    return {
        "term": term,
        "aliases": aliases if aliases is not None else [],
        "type": "concept",
        "source": "glossary.md",
        "tier": tier,
        "definition": "",
        "zh": "",
        "policy": "",
    }


def _candidate(text: str, count: int, score: float, context: str = "ctx") -> dict:
    return {"text": text, "count": count, "score": score, "context": context}


# ---------------------------------------------------------------------------
# mine：字典无关三信号 + 频次阈值
# ---------------------------------------------------------------------------


def test_mine_caps_token_min_freq_and_sentence_start():
    text = ("Karels and Nagle developed the algorithm. "
            "Nagle later joined another lab. "
            "the Nagle rule delays small packets.")
    rows = mine_candidates(text, min_freq=2, stopwords=STOP)
    assert {row["text"] for row in rows} == {"Nagle"}
    nagle = rows[0]
    assert nagle["count"] == 3          # casefold 全量计数（含句首出现）
    assert nagle["score"] == 0.7        # 大写证据：非句首 title case


def test_mine_all_caps_token_ngram_and_subsume_prune():
    text = ("the TCP protocol stacks. use TCP wrappers here. "
            "many TCP stacks misbehave. the Congestion Control module changed. "
            "Congestion Control improved. we saw Congestion Control improve.")
    rows = {row["text"]: row for row in mine_candidates(text, min_freq=3, stopwords=STOP)}
    assert set(rows) == {"TCP", "Congestion Control"}
    assert rows["TCP"]["count"] == 3 and rows["TCP"]["score"] == 1.0
    assert rows["Congestion Control"]["count"] == 3
    assert rows["Congestion Control"]["score"] == 0.7
    # "Control" 单词每次出现都伴随 "Congestion Control"（次数相等）-> 被裁剪


def test_mine_folds_single_letter_runs():
    text = ("we use BGP here. we study B G P in this course. "
            "the B G P table grows.")
    rows = {row["text"]: row for row in mine_candidates(text, min_freq=2, stopwords=STOP)}
    assert set(rows) == {"BGP"}         # 折叠后 "B G P" 与 "BGP" 同名累计
    assert rows["BGP"]["count"] == 3
    assert rows["BGP"]["score"] == 1.0
    assert "B" not in rows and "G" not in rows and "P" not in rows


def test_mine_possessive_stripped():
    text = ("we studied Nagle's algorithm in class. the Nagle rule waits. "
            "this is due to Nagle and Karn. Karn and Nagle both published.")
    rows = {row["text"]: row for row in mine_candidates(text, min_freq=3, stopwords=STOP)}
    assert set(rows) == {"Nagle"}       # "Nagle's" 计入 Nagle；Karn 频次不足
    assert rows["Nagle"]["count"] == 4


def test_mine_ngram_caps_at_four_words():
    text = ("the Border Gateway Protocol Path Vector thing. "
            "Border Gateway Protocol Path Vector again. "
            "Border Gateway Protocol Path Vector twice.")
    rows = {row["text"]: row for row in mine_candidates(text, min_freq=3, stopwords=STOP)}
    assert "Border Gateway Protocol Path Vector" not in rows   # > 4 词不挖
    assert rows["Border Gateway Protocol Path"]["count"] == 3  # 4 词 n-gram 在列


def test_mine_transcript_reads_cfg_and_transcript_dir(tmp_path):
    video_dir = tmp_path / "v1"
    video_dir.mkdir()
    (video_dir / "full.txt").write_text(
        "a Nagle test. b Nagle test. c Nagle test.", encoding="utf-8")
    rows = mine_transcript(
        "v1", transcript_dir=tmp_path,
        cfg={"mining": {"min_freq": 2, "stopwords": ["test"]}})
    assert len(rows) == 1
    assert rows[0]["text"] == "Nagle"
    assert rows[0]["count"] == 3
    assert rows[0]["video"] == "v1"


def test_mine_missing_cfg_key_raises_r9():
    with pytest.raises(ValueError, match="mining.min_freq"):
        _mining_min_freq({})
    with pytest.raises(ValueError, match="mining.min_freq"):
        _mining_min_freq({"mining": {"min_freq": 0}})
    with pytest.raises(ValueError, match="mining.stopwords"):
        _mining_stopwords({"mining": {"min_freq": 3}})
    with pytest.raises(ValueError, match="mining.stopwords"):
        _mining_stopwords({"mining": {"stopwords": "the and"}})


def test_mine_candidates_rejects_min_freq_below_one():
    with pytest.raises(ValueError, match="min_freq"):
        mine_candidates("Nagle test text here.", min_freq=0, stopwords=STOP)


def test_mine_frequency_signal_and_stoplist():
    text = ("the data center grows. a data center hosts servers. "
            "the data center network is large.")
    rows = {row["text"]: row for row in mine_candidates(text, min_freq=3, stopwords=STOP)}
    assert rows["data center"]["count"] == 3    # 小写 bigram 频次信号（信号 4）
    assert rows["data center"]["score"] == 0.5  # 无大写证据
    assert "the" not in rows and "a" not in rows  # 功能词被 stoplist 排除
    assert "grows" not in rows                    # 频次不足


def test_mine_caps_and_freq_counts_merge():
    text = ("Google runs many services. google was founded here. "
            "i like Google products. i use google daily.")
    rows = {row["text"]: row for row in mine_candidates(text, min_freq=4, stopwords=STOP)}
    g = rows["Google"]
    assert g["count"] == 4        # 大小写形态合并的 casefold 全量计数
    assert g["score"] == 0.7      # 大写证据（非句首 title case）
    assert g["text"] == "Google"  # 显示形态取最常见原始形态（并列取首见）
    assert "google" not in rows   # 同一 casefold 键不重复成行


def test_mine_stopword_caps_evidence_bypasses():
    text = "we saw The model. we saw The model work. we saw The model fail."
    rows = {row["text"]: row for row in mine_candidates(text, min_freq=3, stopwords=STOP)}
    # "The"（非句首 title case）大写证据旁路 stoplist：进表交人审裁决
    assert rows["The"]["count"] == 3
    assert rows["The"]["score"] == 0.7
    assert "model" in rows        # 纯频次信号同样入选


def test_mine_stopword_ngram_window_skipped():
    text = "end to end delay. end to end delay again. end to end delay third."
    rows = {row["text"]: row for row in mine_candidates(text, min_freq=3, stopwords=STOP)}
    assert "end to end" not in rows   # 含功能词的纯小写 n-gram 不可挖（已知限制）
    assert "end" in rows              # 单词频次信号不受影响


# ---------------------------------------------------------------------------
# match：§7.4 匹配规则
# ---------------------------------------------------------------------------


def test_match_short_abbrev_case_sensitive():
    terms = [_term("AS", tier="B")]
    candidates = [
        _candidate("AS", 5, 1.0),   # 大小写敏感精确命中 -> 无行
        _candidate("as", 5, 0.7),   # AS ≠ as：不命中 -> 方向 2 补充候选
    ]
    rows = match_candidates(candidates, terms, CFG)
    assert len(rows) == 1
    assert rows[0]["kind"] == "supplement"
    assert rows[0]["asr_text"] == "as"
    assert rows[0]["decision"] == ""


def test_match_folds_alias_exact_no_row():
    candidates = [_candidate("B G P", 4, 1.0)]
    rows = match_candidates(candidates, [_term("Border Gateway Protocol",
                                              aliases=["BGP"])], CFG)
    assert rows == []   # 折叠后与 alias 精确命中，无需纠错行


def test_match_fuzzy_auto_zone_uses_term_tier():
    candidates = [_candidate("Congestion Cotrol", 3, 0.7)]   # 真实拼写错误（丢 n）
    rows = match_candidates(candidates, [_term("Congestion Control",
                                              tier="B")], CFG)
    assert len(rows) == 1
    assert rows[0]["kind"] == "correction"
    assert rows[0]["suggested_term"] == "Congestion Control"
    assert rows[0]["tier_proposed"] == "B"   # 未审自动项保持术语 tier
    assert rows[0]["score"] >= 0.85


def test_match_plural_and_spacing_variants_suppressed():
    candidates = [
        _candidate("networks", 6, 0.7),      # pool "Network"：复数变体
        _candidate("data centers", 5, 0.7),  # pool "Datacenters"：复数+空格变体
        _candidate("data center", 23, 0.7),  # pool "Datacenters"：单数+空格变体
    ]
    terms = [_term("Network", tier="A"), _term("Datacenters", tier="A")]
    rows = match_candidates(candidates, terms, CFG)
    assert rows == []   # 合法英文形态差异，禁止自动改写，也不进方向 2


def test_match_gray_zone_flag_row():
    candidates = [_candidate("Digestion", 3, 0.7)]
    rows = match_candidates(candidates, [_term("Congestion", tier="A")], CFG)
    assert len(rows) == 1
    assert rows[0]["tier_proposed"] == "C"   # 灰区只 flag
    assert 0.65 <= rows[0]["score"] < 0.85


def test_match_short_term_non_exact_hits_gray():
    candidates = [_candidate("Synt", 3, 0.7)]
    rows = match_candidates(candidates, [_term("syn", tier="A")], CFG)
    assert len(rows) == 1
    assert rows[0]["tier_proposed"] == "C"   # 短术语非精确命中 -> flag


def test_match_pure_case_no_row():
    candidates = [_candidate("IPSec", 3, 1.0)]
    rows = match_candidates(candidates, [_term("IPsec", tier="A")], CFG)
    assert rows == []   # 纯大小写差异：免审自动 apply，不进审核队列


def test_match_containment_suppresses():
    candidates = [
        _candidate("Slow Start Algorithm", 3, 0.7),
        _candidate("Slow Start", 3, 0.7),
    ]
    rows = match_candidates(candidates, [_term("Slow Start", tier="A")], CFG)
    assert rows == []   # 词序列连续包含 -> 已命中，不产行不进方向 2


def test_match_supplement_and_sorting():
    candidates = [
        _candidate("Jacobson", 4, 0.7),
        _candidate("Nagle", 10, 0.7),
    ]
    rows = match_candidates(candidates, [_term("Border Gateway Protocol",
                                              aliases=["BGP"])], CFG)
    assert [row["asr_text"] for row in rows] == ["Nagle", "Jacobson"]  # count×score 降序
    assert all(row["kind"] == "supplement" for row in rows)
    assert all(row["tier_proposed"] == "A" for row in rows)
    assert all(row["decision"] == "" for row in rows)


def test_match_thresholds_from_cfg_r9():
    with pytest.raises(ValueError, match="glossary.auto_apply_score"):
        match_candidates([_candidate("Nagle", 3, 0.7)], [], {"glossary": {}})


# ---------------------------------------------------------------------------
# review：candidates.tsv 生成 / 读回
# ---------------------------------------------------------------------------


def test_review_generate_and_read_roundtrip(tmp_path):
    rows = [
        {"kind": "correction", "asr_text": "Congestion Controls",
         "suggested_term": "Congestion Control", "score": 0.947, "count": 3,
         "context": "we study congestion controls", "tier_proposed": "B",
         "decision": ""},
        {"kind": "supplement", "asr_text": "Nagle", "suggested_term": "Nagle",
         "score": 0.7, "count": 10, "context": "Nagle and Karn",
         "tier_proposed": "A", "decision": "y"},
    ]
    path = tmp_path / "glossary" / "cs168" / "candidates.tsv"
    generate_candidates_tsv(rows, path)

    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert lines[0].startswith("# candidates.tsv 审核点 1")
    assert any("In IP" in line for line in lines)          # 表头审核指引
    assert any("Nagle/Jacobson/TCP/UDP" in line for line in lines)
    assert any("TCP/ECN/DCTCP/BBR/pFabric/MapReduce" in line for line in lines)
    assert "\t".join(COLUMNS) in text                      # 列头

    back = read_candidates_tsv(path)
    assert len(back) == 2
    assert back[0]["kind"] == "correction"
    assert back[0]["suggested_term"] == "Congestion Control"
    assert back[0]["score"] == "0.947"
    assert back[0]["decision"] == ""
    assert back[1]["kind"] == "supplement"
    assert back[1]["decision"] == "y"                      # decision 原样保留


def test_review_cells_sanitize_tabs_and_newlines(tmp_path):
    rows = [{"kind": "supplement", "asr_text": "bad\ttext", "suggested_term": "x",
             "score": 1.0, "count": 2, "context": "a\nb", "tier_proposed": "A",
             "decision": ""}]
    path = tmp_path / "t.tsv"
    generate_candidates_tsv(rows, path)
    back = read_candidates_tsv(path)
    assert len(back) == 1              # 制表符/换行被替换，不串行
    assert back[0]["asr_text"] == "bad text"
    assert back[0]["context"] == "a b"


# ---------------------------------------------------------------------------
# build 编排：mine -> match 链路（tmp 注入，全离线）
# ---------------------------------------------------------------------------


class _FakePlugin:
    course_id = "cs168"


def test_build_mine_requires_video(tmp_path):
    with pytest.raises(ValueError, match="--video"):
        build_mine(_FakePlugin(), tmp_path, video=None)


def test_build_match_requires_mine_first(tmp_path):
    with pytest.raises(FileNotFoundError, match="mine_candidates.json"):
        build_match(tmp_path, cfg=CFG)


def test_build_mine_and_match_end_to_end(tmp_path):
    transcript_root = tmp_path / "transcript"
    (transcript_root / "v1").mkdir(parents=True)
    (transcript_root / "v1" / "full.txt").write_text(
        "we study Nagle today. the Nagle rule waits. "
        "we compared Nagle and Karn. Nagle and Karn published together.",
        encoding="utf-8")

    course_dir = tmp_path / "glossary" / "cs168"
    course_dir.mkdir(parents=True)
    pool = {
        "course": "cs168",
        "source_repo": "",
        "source_commit": "abc123",
        "terms": [_term("Border Gateway Protocol", aliases=["BGP"])],
    }
    (course_dir / "term_pool.json").write_text(
        json.dumps(pool, ensure_ascii=False), encoding="utf-8")

    build_mine(_FakePlugin(), course_dir, video="v1",
               transcript_dir=transcript_root,
               cfg={"mining": {"min_freq": 3, "stopwords": sorted(STOP)}})
    state = json.loads(
        (course_dir / "mine_candidates.json").read_text(encoding="utf-8"))
    assert state["course"] == "cs168"
    nagle = [c for c in state["videos"]["v1"] if c["text"] == "Nagle"]
    assert nagle and nagle[0]["video"] == "v1"

    # 既有审核表：同 key 的 y 必须保留；本次未命中的已审行也必须保留。
    tsv = course_dir / "candidates.tsv"
    generate_candidates_tsv([
        {"kind": "supplement", "asr_text": "Nagle", "suggested_term": "Nagle",
         "score": 0.7, "count": 3, "context": "old", "tier_proposed": "A",
         "decision": "y"},
        {"kind": "supplement", "asr_text": "OldTerm",
         "suggested_term": "OldTerm", "score": 0.5, "count": 3,
         "context": "old", "tier_proposed": "A", "decision": "n"},
    ], tsv)

    rows = build_match(course_dir, cfg=CFG)
    texts = {row["asr_text"] for row in rows}
    assert "Nagle" in texts             # 方向 2：pool 没有的候选 -> 补充候选
    assert tsv.is_file()
    back = read_candidates_tsv(tsv)
    nagle = next(row for row in back if row["asr_text"] == "Nagle"
                 and row["kind"] == "supplement")
    assert nagle["decision"] == "y"     # 既有 decision 保留
    old = next(row for row in back if row["asr_text"] == "OldTerm")
    assert old["decision"] == "n"       # 未再命中也不丢既有已审行


def test_merge_manual_supplements_adds_missing_and_direct_revision_wins():
    """Part 0：compile 并入既有 manual:supplement；人工直接修订覆盖提案。"""
    compiled = [
        {"term": "Layers", "zh": "", "policy": "", "tier": "A",
         "source": "glossary.md", "aliases": [], "type": "term"},
        {"term": "north-south traffic", "zh": "旧提案", "policy": "translate",
         "tier": "B", "source": "candidates.tsv", "aliases": [], "type": "term"},
    ]
    glossary = {"terms": [
        {"term": "north-south traffic", "zh": "南北向流量", "policy": "translate",
         "tier": "A", "source": "manual:supplement", "aliases": [],
         "type": "term"},
        {"term": "east-west traffic", "zh": "东西向流量", "policy": "translate",
         "tier": "A", "source": "manual:supplement", "aliases": [],
         "type": "term"},
    ]}
    merged, manual = merge_manual_supplements(compiled, glossary)
    by_name = {term["term"]: term for term in merged}
    assert set(by_name) == {"Layers", "north-south traffic", "east-west traffic"}
    assert by_name["north-south traffic"]["zh"] == "南北向流量"
    assert by_name["east-west traffic"]["zh"] == "东西向流量"
    assert by_name["east-west traffic"]["tier"] == "A"
    assert set(manual) == {"north-south traffic", "east-west traffic"}


# ---------------------------------------------------------------------------
# M8 Phase 2：compile 决策矩阵
# ---------------------------------------------------------------------------

def _row(kind: str, asr: str, suggested: str, decision: str = "",
         tier_proposed: str = "A") -> dict:
    return {"kind": kind, "asr_text": asr, "suggested_term": suggested,
            "score": "0.900", "count": "3", "context": "",
            "tier_proposed": tier_proposed, "decision": decision}


def test_compile_correction_matrix():
    pool = [_term("Network", tier="B"), _term("Internet", tier="A")]
    rows = [
        _row("correction", "internetwork", "Network", "y"),   # y：升 A + 加 alias
        _row("correction", "network", "Network", "y"),        # y：仅大小写差异 -> 不加 alias
        _row("correction", "internal", "Internet", "n"),      # n：术语保持原状
        _row("correction", "connecting", "Internet", ""),     # 留空：术语保持原状
    ]
    compiled, stats = compile_candidates(rows, pool)

    network = next(t for t in compiled if t["term"] == "Network")
    assert network["tier"] == "A"
    assert network["aliases"] == ["internetwork"]   # network(大小写变体) 不入 alias
    internet = next(t for t in compiled if t["term"] == "Internet")
    assert internet["tier"] == "A"                  # pool 原 tier 不受 n/留空影响
    assert internet["aliases"] == []

    assert stats["correction_y"] == 2
    assert stats["correction_n"] == 1
    assert stats["correction_blank"] == 1
    assert stats["promoted"] == ["Network", "Network"]  # 两行 y 各计一次升 A
    assert stats["aliases_added"] == 1


def test_compile_supplement_matrix():
    pool = [_term("Network", tier="B")]
    rows = [
        _row("supplement", "Facebook", "Facebook", "y"),
        _row("supplement", "Facebook Inc", "Facebook", "y"),  # 同术语第二变体 -> 追加 alias
        _row("supplement", "Berkeley", "Berkeley", "n"),      # n -> 不纳入
        _row("supplement", "YouTube", "YouTube", ""),         # 留空 -> 不纳入
    ]
    compiled, stats = compile_candidates(rows, pool)

    names = [t["term"] for t in compiled]
    assert names == ["Network", "Facebook"]         # 保序：pool 顺序 + 追加
    facebook = compiled[-1]
    assert facebook["tier"] == "A"
    assert facebook["source"] == "candidates.tsv"
    assert facebook["type"] == "term"
    # 首行 asr_text 与术语本身相同 -> 不加 alias；第二行变体 -> alias
    assert facebook["aliases"] == ["Facebook Inc"]
    assert facebook["zh"] == "" and facebook["policy"] == ""

    assert stats["supplement_y"] == 2
    assert stats["supplement_n"] == 1
    assert stats["supplement_blank"] == 1
    assert stats["supplements_added"] == ["Facebook"]
    assert stats["aliases_added"] == 1


def test_compile_supplement_casefold_variant_no_alias():
    rows = [_row("supplement", "facebook", "Facebook", "y")]
    compiled, stats = compile_candidates(rows, [])
    assert compiled[0]["aliases"] == []
    assert stats["aliases_added"] == 0


def test_compile_inputs_untouched_and_deterministic():
    pool = [_term("Network", tier="B", aliases=["net"])]
    rows = [_row("correction", "internetwork", "Network", "y")]
    compile_candidates(rows, pool)
    assert pool[0]["tier"] == "B"                   # 纯函数不改输入
    assert pool[0]["aliases"] == ["net"]
    again, _ = compile_candidates(rows, pool)
    assert again == compile_candidates(rows, pool)[0]  # 重编译确定性（Phase 3 复用）


def test_compile_rejects_bad_rows():
    with pytest.raises(ValueError, match="decision 非法"):
        compile_candidates([_row("correction", "x", "Network", "Y;")], [_term("Network")])
    with pytest.raises(ValueError, match="不在 term_pool"):
        compile_candidates([_row("correction", "x", "Ghost", "y")], [_term("Network")])
    with pytest.raises(ValueError, match="kind 非法"):
        compile_candidates([_row("typo", "x", "Network", "y")], [_term("Network")])
    with pytest.raises(ValueError, match="suggested_term 为空"):
        compile_candidates([_row("supplement", "x", "", "y")], [])


# ---------------------------------------------------------------------------
# M8 Phase 2：zh_review.tsv（审核点 2 表）
# ---------------------------------------------------------------------------

def test_zh_review_tsv_roundtrip(tmp_path):
    terms = [
        _term("Network", tier="B", aliases=["internetwork"]),
        {"term": "MTU", "aliases": [], "type": "acronym", "source": "glossary.md",
         "tier": "A", "definition": "", "zh": "", "policy": ""},
        _term("Facebook", tier="A"),
    ]
    proposals = {
        "Network": {"zh": "网络", "policy": "translate"},
        "MTU": {"zh": "MTU", "policy": "keep"},
        # Facebook 提案缺失 -> 空单元格（失败项待人工填写）
    }
    path = tmp_path / "glossary" / "cs168" / "zh_review.tsv"
    generate_zh_review_tsv(terms, proposals, path)

    text = path.read_text(encoding="utf-8")
    assert text.splitlines()[0].startswith("# zh_review.tsv 审核点 2")
    lines = [line for line in text.splitlines() if line and not line.startswith("#")]
    assert lines[0].split("\t") == ZH_COLUMNS
    assert len(lines) == 4

    back = read_zh_review_tsv(path)
    assert [r["term"] for r in back] == ["Network", "MTU", "Facebook"]
    assert back[0]["policy_proposed"] == "translate"
    assert back[0]["zh_proposed"] == "网络"
    assert back[1]["zh_proposed"] == "MTU" and back[1]["policy_proposed"] == "keep"
    assert back[2]["zh_proposed"] == "" and back[2]["policy_proposed"] == ""
    assert all(r["decision"] == "" for r in back)


# ---------------------------------------------------------------------------
# M8 Phase 2：zh_compile（Ollama 契约 §11；HTTP 薄函数 monkeypatch）
# ---------------------------------------------------------------------------

LLM_CFG = {
    "llm": {
        "base_url": "http://localhost:11434",
        "model": "test-model",
        "num_ctx": 4096,
        "temperature": 0,
        "seed": 42,
        "num_predict_zh": 800,
        "zh_batch_size": 2,
        "keep_alive": "5m",
        "timeout_first": 120,
        "timeout_normal": 60,
        "max_retries": 2,
    },
}

_PENDING_TERMS = ["congestion control", "data center", "flow control"]


def _plain_term(name: str, definition: str = "") -> dict:
    return {"term": name, "aliases": [], "type": "concept", "source": "glossary.md",
            "tier": "B", "definition": definition, "zh": "", "policy": ""}


def _acro_term(name: str) -> dict:
    return {"term": name, "aliases": [], "type": "acronym", "source": "glossary.md",
            "tier": "A", "definition": "", "zh": "", "policy": ""}


def _tmp_template(tmp_path):
    path = tmp_path / "templates" / "zh_proposal.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("批次：\n{{terms}}\n", encoding="utf-8")
    return path


def _fake_llm(names):
    """返回 fake _generate：按 prompt 中出现的术语名给提案（记录调用与超时）。"""
    calls = {"prompts": [], "timeouts": []}

    def fake_generate(prompt, cfg, timeout):
        calls["prompts"].append(prompt)
        calls["timeouts"].append(timeout)
        items = [{"term": name, "zh": f"译-{name}", "policy": "translate"}
                 for name in names if name in prompt]
        return json.dumps({"translations": items}, ensure_ascii=False)

    return fake_generate, calls


def test_propose_zh_mechanical_keep_no_llm(monkeypatch, tmp_path):
    def boom(*args, **kwargs):
        raise AssertionError("缩写/全大写术语不应调用 LLM")

    monkeypatch.setattr(zh_compile, "_generate", boom)
    monkeypatch.setattr(zh_compile, "_unload", boom)
    proposals = zh_compile.propose_zh(
        [_acro_term("MTU"), _plain_term("AXE")],   # 全为机械项 -> pending 为空
        LLM_CFG, template_path=_tmp_template(tmp_path))
    # MTU: type=acronym；AXE: 全大写（type=concept 也按缩写处理）-> keep/zh=term
    assert proposals["MTU"] == {"zh": "MTU", "policy": "keep"}
    assert proposals["AXE"] == {"zh": "AXE", "policy": "keep"}


def test_propose_zh_batching_timeouts_and_merge(monkeypatch, tmp_path):
    fake_generate, calls = _fake_llm(_PENDING_TERMS)
    monkeypatch.setattr(zh_compile, "_generate", fake_generate)
    unloaded = []
    monkeypatch.setattr(zh_compile, "_unload",
                        lambda base_url, model: unloaded.append((base_url, model)))

    terms = [_plain_term(name) for name in _PENDING_TERMS]
    proposals = zh_compile.propose_zh(terms, LLM_CFG, template_path=_tmp_template(tmp_path))

    # 批大小 2 -> 2 个请求；首次 timeout_first（冷加载）、后续 timeout_normal（§11）
    assert len(calls["timeouts"]) == 2
    assert calls["timeouts"] == [120, 60]
    assert all(proposals[name] == {"zh": f"译-{name}", "policy": "translate"}
               for name in _PENDING_TERMS)
    # 批次 prompt 含批次术语 JSON（R10 外置模板 + {{terms}} 注入）
    assert '"term": "congestion control"' in calls["prompts"][0]
    # 显式卸载：base_url + model（§11）
    assert unloaded == [("http://localhost:11434", "test-model")]


def test_propose_zh_parse_failure_retries_then_blank(monkeypatch, tmp_path):
    calls = {"n": 0}

    def fake_generate(prompt, cfg, timeout):
        calls["n"] += 1
        return "not-json"

    monkeypatch.setattr(zh_compile, "_generate", fake_generate)
    monkeypatch.setattr(zh_compile, "_unload", lambda *a, **k: None)
    proposals = zh_compile.propose_zh(
        [_plain_term("data center")], LLM_CFG, template_path=_tmp_template(tmp_path))
    # 1 次调用 + max_retries 次重试（§11：解析失败重试 ≤ 2）
    assert calls["n"] == 3
    assert proposals["data center"] == {"zh": "", "policy": ""}  # 留空待人工填写


def test_propose_zh_missing_term_retries_then_blank(monkeypatch, tmp_path):
    calls = {"n": 0}

    def fake_generate(prompt, cfg, timeout):
        calls["n"] += 1
        # 批次含 2 术语但只回 1 项 -> 缺失 -> ValueError -> 重试
        return json.dumps({"translations": [
            {"term": "congestion control", "zh": "拥塞控制", "policy": "translate"}]})

    monkeypatch.setattr(zh_compile, "_generate", fake_generate)
    monkeypatch.setattr(zh_compile, "_unload", lambda *a, **k: None)
    proposals = zh_compile.propose_zh(
        [_plain_term("congestion control"), _plain_term("data center")],
        LLM_CFG, template_path=_tmp_template(tmp_path))
    assert calls["n"] == 3
    assert proposals["data center"] == {"zh": "", "policy": ""}


def test_merge_batch_validation():
    batch = [_plain_term("data center")]
    with pytest.raises(ValueError, match="不是数组"):
        zh_compile._merge_batch(batch, {"translations": []})
    with pytest.raises(ValueError, match="policy 非法"):
        zh_compile._merge_batch(batch, [{"term": "data center", "zh": "x", "policy": "y"}])
    with pytest.raises(ValueError, match="zh 为空"):
        zh_compile._merge_batch(batch, [{"term": "data center", "zh": " ", "policy": "keep"}])
    with pytest.raises(ValueError, match="缺失术语提案"):
        zh_compile._merge_batch(batch, [{"term": "other", "zh": "x", "policy": "keep"}])


def test_generate_payload_contract(monkeypatch):
    captured = {}

    class _Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"response": "ok"}

    def fake_post(url, json=None, timeout=None, **kwargs):
        captured.update({"url": url, "payload": json, "timeout": timeout})
        return _Response()

    monkeypatch.setattr(zh_compile.httpx, "post", fake_post)
    assert zh_compile._generate("P", LLM_CFG, timeout=120) == "ok"

    payload = captured["payload"]
    assert captured["url"] == "http://localhost:11434/api/generate"
    assert captured["timeout"] == 120
    assert payload["model"] == "test-model"
    assert payload["stream"] is False
    assert payload["keep_alive"] == "5m"
    assert payload["format"] == zh_compile._OUTPUT_SCHEMA   # §11：format 传 JSON Schema
    assert payload["options"] == {"num_ctx": 4096, "temperature": 0,
                                  "seed": 42, "num_predict": 800}  # R9：全部来自 config


def test_unload_contract(monkeypatch):
    captured = {}

    class _Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {}

    def fake_post(url, json=None, timeout=None, **kwargs):
        captured.update({"url": url, "payload": json})
        return _Response()

    monkeypatch.setattr(zh_compile.httpx, "post", fake_post)
    zh_compile._unload("http://localhost:11434/", "test-model")
    assert captured["url"] == "http://localhost:11434/api/generate"
    assert captured["payload"] == {"model": "test-model", "keep_alive": 0}  # §11 显式卸载


def test_check_llm_ready_matrix(monkeypatch):
    # model 为占位符/空 -> RuntimeError 且不触网
    touched = []

    def guard(*args, **kwargs):
        touched.append(1)
        raise AssertionError("占位符 model 不应触网")

    monkeypatch.setattr(zh_compile, "_list_models", guard)
    sentinel = {"llm": {**LLM_CFG["llm"], "model": "FILL_ME_OLLAMA_TAG"}}
    with pytest.raises(RuntimeError, match="占位符"):
        zh_compile.check_llm_ready(sentinel)
    empty = {"llm": {**LLM_CFG["llm"], "model": " "}}
    with pytest.raises(RuntimeError, match="为空"):
        zh_compile.check_llm_ready(empty)
    assert touched == []

    # Ollama 不可达 -> RuntimeError（前置检查指引启动 Ollama）
    import httpx as _httpx

    def unreachable(base_url):
        raise _httpx.ConnectError("connection refused")

    monkeypatch.setattr(zh_compile, "_list_models", unreachable)
    with pytest.raises(RuntimeError, match="不可达"):
        zh_compile.check_llm_ready(LLM_CFG)

    # 模型未拉取 -> RuntimeError
    monkeypatch.setattr(zh_compile, "_list_models", lambda base_url: ["other-model"])
    with pytest.raises(RuntimeError, match="未拉取"):
        zh_compile.check_llm_ready(LLM_CFG)

    # 模型已在 /api/tags -> 通过
    monkeypatch.setattr(zh_compile, "_list_models",
                        lambda base_url: ["test-model", "other"])
    zh_compile.check_llm_ready(LLM_CFG)


def test_r9_missing_llm_keys_rejected(monkeypatch, tmp_path):
    monkeypatch.setattr(zh_compile, "_generate", lambda *a, **k: "[]")
    broken = {k: v for k, v in LLM_CFG.items()}
    broken["llm"] = {k: v for k, v in LLM_CFG["llm"].items() if k != "zh_batch_size"}
    with pytest.raises(ValueError, match="zh_batch_size"):
        zh_compile.propose_zh([_plain_term("x")], broken, template_path=_tmp_template(tmp_path))

    no_url = {"llm": {k: v for k, v in LLM_CFG["llm"].items() if k != "base_url"}}
    with pytest.raises(ValueError, match="base_url"):
        zh_compile.check_llm_ready(no_url)


def test_real_zh_template_contract():
    """R10：真实模板存在、以显式批次标记 + {{terms}} 占位符结尾。

    M8 实测：模板末尾无批次标记时，模型不把注入的 JSON 当作待处理批次，
    凭记忆自造术语列表直至 num_predict 截断（34 批全灭的根因）。
    """
    from pipeline.config import SCRIPT_DIR
    template = (SCRIPT_DIR / "templates" / "zh_proposal.md").read_text(encoding="utf-8")
    assert template.rstrip().endswith("{{terms}}")
    rendered = zh_compile._render_prompt(
        [_plain_term("data center", "d")], template)
    assert '"term": "data center"' in rendered
    assert rendered.rstrip().endswith("]")   # {{terms}} 注入的 JSON 数组收尾


# ---------------------------------------------------------------------------
# M8 Phase 2：build_compile 编排
# ---------------------------------------------------------------------------

def _write_review_inputs(course_dir):
    course_dir.mkdir(parents=True, exist_ok=True)
    pool = {
        "course": "cs168",
        "source_repo": "",
        "source_commit": "abc123",
        "terms": [_term("Network", tier="B")],
    }
    (course_dir / "term_pool.json").write_text(
        json.dumps(pool, ensure_ascii=False), encoding="utf-8")
    generate_candidates_tsv(
        [_row("supplement", "Facebook", "Facebook", "y"),
         _row("correction", "internal", "Network", "n")],
        course_dir / "candidates.tsv")


def test_build_compile_end_to_end(tmp_path, monkeypatch, capsys):
    course_dir = tmp_path / "glossary" / "cs168"
    _write_review_inputs(course_dir)

    monkeypatch.setattr(build_mod, "check_llm_ready", lambda cfg: None)
    monkeypatch.setattr(build_mod, "propose_zh",
                        lambda terms, cfg, **kwargs: {
                            t["term"]: {"zh": f"译-{t['term']}", "policy": "translate"}
                            for t in terms})

    compiled = build_compile(course_dir, force=True, cfg=CFG)
    assert [t["term"] for t in compiled] == ["Network", "Facebook"]  # y 补充纳入

    review_path = course_dir / "zh_review.tsv"
    back = read_zh_review_tsv(review_path)
    assert [r["term"] for r in back] == ["Network", "Facebook"]
    assert back[1]["zh_proposed"] == "译-Facebook"
    assert all(r["decision"] == "" for r in back)   # decision 留空待人工审核
    out = capsys.readouterr().out
    assert "审核点 2" in out
    assert "补充 y/n/未审 = 1/0/0" in out

    # 断点续跑（§12）：zh_review.tsv 已存在 -> 跳过 LLM，返回编译术语
    compiled_again = build_compile(course_dir, cfg=CFG)
    assert [t["term"] for t in compiled_again] == ["Network", "Facebook"]
    assert "跳过" in capsys.readouterr().out


def test_build_compile_precheck_stops_before_llm(tmp_path, monkeypatch):
    course_dir = tmp_path / "glossary" / "cs168"
    _write_review_inputs(course_dir)

    def boom(*args, **kwargs):
        raise AssertionError("前置检查未通过不应进入 zh 提案")

    def fake_check(cfg):
        raise RuntimeError("前置检查未通过")

    monkeypatch.setattr(build_mod, "check_llm_ready", fake_check)
    monkeypatch.setattr(build_mod, "propose_zh", boom)
    with pytest.raises(RuntimeError, match="前置检查未通过"):
        build_compile(course_dir, force=True, cfg=CFG)


# ---------------------------------------------------------------------------
# M8 Phase 3：apply_zh_review（zh_review 决策 -> 最终 zh/policy）
# ---------------------------------------------------------------------------


def test_apply_zh_review_y_blank_and_no_mutation():
    terms = [_term("Network", tier="B"), _term("Facebook", tier="A")]
    rows = [
        {"term": "Network", "tier": "B", "policy_proposed": "translate",
         "zh_proposed": "网络", "decision": "y"},
        {"term": "Facebook", "tier": "A", "policy_proposed": "keep",
         "zh_proposed": "Facebook", "decision": ""},  # 未审默认采纳提案
    ]
    out = apply_zh_review(terms, rows)
    assert out[0]["zh"] == "网络" and out[0]["policy"] == "translate"
    assert out[1]["zh"] == "Facebook" and out[1]["policy"] == "keep"
    # 输入不被改写（重编译确定性）
    assert terms[0]["zh"] == "" and terms[0]["policy"] == ""
    assert [t["term"] for t in out] == ["Network", "Facebook"]  # 保序


def test_apply_zh_review_edited_cell_and_n_fallback():
    terms = [_term("Network", tier="B"), _term("Bad things", tier="A")]
    rows = [
        # y 行单元格被人工改写 -> 按单元格现值采纳
        {"term": "Network", "tier": "B", "policy_proposed": "translate",
         "zh_proposed": "网络（人工改）", "decision": "y"},
        # n = 弃用提案 -> 兜底 zh=term、policy=keep（宁缺勿错）
        {"term": "Bad things", "tier": "A", "policy_proposed": "translate",
         "zh_proposed": "提案译文", "decision": "n"},
    ]
    out = apply_zh_review(terms, rows)
    assert out[0]["zh"] == "网络（人工改）"
    assert out[1]["zh"] == "Bad things" and out[1]["policy"] == "keep"


def test_apply_zh_review_llm_failure_blank_proposal_falls_back():
    terms = [_term("Nagle")]
    rows = [{"term": "Nagle", "tier": "A", "policy_proposed": "",
             "zh_proposed": "", "decision": ""}]
    out = apply_zh_review(terms, rows)
    assert out[0]["zh"] == "Nagle" and out[0]["policy"] == "keep"


@pytest.mark.parametrize("decision", ["x", "maybe", "yn"])
def test_apply_zh_review_rejects_bad_decision(decision):
    terms = [_term("Network")]
    rows = [{"term": "Network", "tier": "B", "policy_proposed": "translate",
             "zh_proposed": "网络", "decision": decision}]
    with pytest.raises(ValueError, match="decision 非法"):
        apply_zh_review(terms, rows)


def test_apply_zh_review_rejects_bad_policy_and_partial_proposal():
    terms = [_term("Network")]
    rows = [{"term": "Network", "tier": "B", "policy_proposed": "auto",
             "zh_proposed": "网络", "decision": "y"}]
    with pytest.raises(ValueError, match="policy_proposed 非法"):
        apply_zh_review(terms, rows)
    rows[0]["policy_proposed"] = "translate"
    rows[0]["zh_proposed"] = ""
    with pytest.raises(ValueError, match="zh_proposed 为空"):
        apply_zh_review(terms, rows)


def test_apply_zh_review_requires_full_coverage():
    terms = [_term("Network"), _term("Facebook")]
    rows = [{"term": "Network", "tier": "B", "policy_proposed": "keep",
             "zh_proposed": "Network", "decision": "y"}]
    with pytest.raises(ValueError, match="缺少术语行"):
        apply_zh_review(terms, rows)
    with pytest.raises(ValueError, match="术语重复"):
        apply_zh_review(terms, [rows[0], dict(rows[0])])


# ---------------------------------------------------------------------------
# M8 Phase 3：运行期术语匹配（nlp_a.scan_glossary，§7.2/§7.4）
# ---------------------------------------------------------------------------


def _words(texts):
    words = []
    for k, text in enumerate(texts):
        gs = 100.0 + k * 0.5
        words.append(Word(
            text=text, start_time=0.1, end_time=0.6,
            global_start_time=gs, global_end_time=gs + 0.5))
    return words


def _gterm(term: str, tier: str = "A", aliases=None, zh=None, policy=None) -> dict:
    return {
        "term": term,
        "aliases": aliases if aliases is not None else [],
        "type": "acronym" if term.isupper() else "term",
        "source": "glossary.md",
        "tier": tier,
        "definition": "",
        "zh": zh if zh is not None else term,
        "policy": policy or "keep",
    }


def _glossary(*terms) -> dict:
    return {
        "course": "cs168", "source_repo": "test", "source_commit": "abc",
        "terms": list(terms),
    }


def test_scan_glossary_matched_no_op_paths():
    """精确（raw 相等）/纯大小写差异/形态变体 -> 维持 no-op；短缩写 case
    差异在满足 Part 0 条件时恢复规范大写（bgp -> BGP）。

    运行期 no-op 依据：显示文本是 ASR 原文切片（§9.5），大小写与合法形态
    差异非 ASR 错误；翻译期 zh 命中走 casefold 不受影响（§13）。
    各用例独立词流：长多词 surface 的 InDel 距离对邻近窗口过宽（如
    "gateway protocol" 中缀），分组同流会互相落入灰区，与守卫语义无关。
    """
    # W1 组："berkeley"（surface 非全大写 -> 禁止标题化）、"networks"
    # （形态变体）维持 no-op；"bgp"（surface "BGP" 全大写 + term "MTU"
    # 全大写/type=acronym + 非 stopword）-> 恢复规范大写（Part 0）
    glossary = _glossary(
        _gterm("Berkeley"),
        _gterm("Network"),
        _gterm("MTU", aliases=["BGP"]),
    )
    words = _words(["berkeley", "networks", "bgp"])
    edits, flags = scan_glossary(words, glossary, CFG)
    assert flags == []
    assert [(e.span, e.text) for e in edits] == [((2, 2), "BGP")]
    assert edits[0].reason == "glossary:A:MTU"  # reason 记 canonical term

    # 多词精确：raw 与规范形态一致
    glossary = _glossary(_gterm("Border Gateway Protocol"))
    words = _words(["border", "gateway", "protocol"])
    edits, flags = scan_glossary(words, glossary, CFG)
    assert edits == []
    assert flags == []


def test_scan_glossary_tier_a_multiword_fuzzy_flags_by_default():
    """B1/B2：Tier A 多词 fuzzy >= auto 默认不再自动 replace，改产
    glossary_ambiguous 交 LLM 仲裁；显式 fuzzy_auto_apply=true 保留旧路径。"""
    glossary = _glossary(_gterm("Congestion Control", zh="拥塞控制",
                                policy="translate"))
    words = _words(["the", "conestion", "control", "problem"])
    diagnostics: dict = {}
    edits, flags = scan_glossary(
        words, glossary, CFG, diagnostics=diagnostics)
    assert edits == []
    assert len(flags) == 1
    assert flags[0]["type"] == "glossary_ambiguous"
    assert flags[0]["word_span"] == [1, 2]
    assert "Congestion Control" in flags[0]["evidence"]
    assert diagnostics["fuzzy_auto_applied"] == 0

    auto_cfg = {
        **CFG,
        "glossary": {**CFG["glossary"], "fuzzy_auto_apply": True},
    }
    diagnostics = {}
    edits, flags = scan_glossary(
        words, glossary, auto_cfg, diagnostics=diagnostics)
    assert flags == []
    assert len(edits) == 1
    assert diagnostics["fuzzy_auto_applied"] == 1
    edit = edits[0]
    assert edit.op == "replace"
    assert edit.span == (1, 2)
    assert edit.text == "Congestion Control"
    assert edit.source == "glossary"
    assert edit.reason == "glossary:A:Congestion Control"
    assert glossary_tier_a_spans(edits) == {(1, 2)}


def test_scan_glossary_single_word_tier_a_flags_tier_b_silent():
    """A2 纠错通道 Tier 限定（R9）：Tier B/C fuzzy 命中一律静默（不产
    flag、不产 replace）；Tier A 单词 surface（policy=keep）在 lev 门内
    仍产 glossary_ambiguous（§13 M10 修正前 Tier B 照常 flag，现收紧）。

    "berkelley"≈"Berkeley" lev 1/9≈0.111 ≤ flag_max_distance；
    "slow startt"≈"Slow Start" tier B 命中分值充足但被 A2 抑制。
    """
    glossary = _glossary(
        _gterm("Berkeley"),              # tier A 但单词 surface
        _gterm("Slow Start", tier="B"),  # tier B 多词：A2 静默
    )
    words = _words(["berkelley", "slow", "startt"])
    edits, flags = scan_glossary(words, glossary, CFG)
    assert edits == []
    assert [f["word_span"] for f in flags] == [[0, 0]]
    assert all(f["type"] == "glossary_ambiguous" for f in flags)
    assert all(f["sentence_id"] is None for f in flags)
    assert "Berkeley" in flags[0]["evidence"]
    assert "tier A" in flags[0]["evidence"]
    assert flags[0]["context"]


def test_scan_glossary_flag_lev_gate_and_tier_c_silent():
    """M10 修正 A1/A2：flag 通道 lev 门 + Tier 限定。

    "routerr"≈"Router"（tier A keep，lev 1/7≈0.143 ≤ 0.15）仍产 flag；
    "hubb"≈"Hub"（lev 1/4=0.25 > 0.15，M10 修正前产 flag）被 A1 抑制；
    "corex"≈"Core"（tier C，分值 0.889 ≥ flag_min_score）被 A2 抑制；
    "packag" 0.667 < flag_min_score 维持规则 b 抑制。
    """
    glossary = _glossary(
        _gterm("Packet", tier="B"),  # 0.667 < flag_min_score -> 规则 b
        _gterm("Hub", tier="A"),     # lev 0.25 > flag_max_distance -> A1
        _gterm("Core", tier="C"),    # tier C -> A2
        _gterm("Router", tier="A"),  # 对照：lev 门内正常产 flag
    )
    words = _words(["packag", "hubb", "corex", "routerr"])
    edits, flags = scan_glossary(words, glossary, CFG)
    assert edits == []
    assert [f["word_span"] for f in flags] == [[3, 3]]
    assert "Router" in flags[0]["evidence"]
    for name in ("Hub", "Core", "Packet"):
        assert name not in flags[0]["evidence"]


def test_scan_glossary_levenshtein_guard_blocks_function_word_overlap():
    """fuzz >= auto 但 §6 同式 Levenshtein > 1-auto -> 禁止自动改写；
    M10 修正 A1 后该命中 lev 同样超出 flag_max_distance，flag 通道同门
    抑制（真实误替换回归："this network"≈"ISP Network" lev 0.27）。"""
    glossary = _glossary(_gterm("ISP Network"))
    words = _words(["this", "network"])
    edits, flags = scan_glossary(words, glossary, CFG)
    assert edits == []  # "this network"≈"ISP Network"（fuzz 0.87 / lev 0.27）不得自动改写
    assert flags == []  # A1：lev 0.27 > 0.15，flag 通道同门抑制（M10 修正前产 flag）


def test_scan_glossary_short_window_not_scored():
    """窗口去空格长度 < min_fuzzy_term_len 不做 fuzzy 打分（"or"≈"Core" 噪声）。"""
    glossary = _glossary(_gterm("Core", tier="A"))
    words = _words(["or"])
    edits, flags = scan_glossary(words, glossary, CFG)
    assert edits == []
    assert flags == []


def test_scan_glossary_overlap_longer_wins():
    """同起点重叠候选：长 surface（多词）胜出，短候选被占位丢弃。

    B1/B2 后 fuzzy 默认只产 glossary_ambiguous，因此以 flag span 验证
    重叠消解仍由更长 surface 优先。
    """
    glossary = _glossary(
        _gterm("Border Gateway Protocol"),
        _gterm("Border Gateway"),
    )
    words = _words(["border", "gatewy", "protocol"])
    edits, flags = scan_glossary(words, glossary, CFG)
    assert edits == []
    assert len(flags) == 1
    assert flags[0]["word_span"] == [0, 2]
    assert "Border Gateway Protocol" in flags[0]["evidence"]


def test_scan_glossary_subgray_and_punct_tokens_are_ignored():
    glossary = _glossary(_gterm("Berkeley"), _gterm("Packet", tier="B"))
    words = _words(["xyzzy", "-", "xqzt"])
    edits, flags = scan_glossary(words, glossary, CFG)
    assert edits == []
    assert flags == []


def test_scan_glossary_wrappers_and_empty_table():
    empty = _glossary()
    words = _words(["conestion", "control"])
    assert build_glossary_edits(words, [], empty, CFG) == []
    assert build_glossary_flags(words, empty, CFG) == []

    glossary = _glossary(_gterm("Congestion Control"))
    assert build_glossary_edits(words, [], glossary, CFG) == []
    flags = build_glossary_flags(words, glossary, CFG)
    assert len(flags) == 1 and flags[0]["word_span"] == [0, 1]


def test_exact_correction_passes_validate_edits_with_tier_a_spans():
    """B4：人工审定 exact correction 以 reason=exact_correction 编码 Tier A
    豁免，即使原始相似度超 §6 门也能通过 validate_edits。"""
    full = load_config()  # 真实 config.yaml（R9：校验门阈值唯一来源）
    words = _words(["close", "network"] + [f"pad{k:02d}" for k in range(48)])
    edits, flags = scan_glossary(words, _glossary(), CFG)
    assert flags == []
    assert len(edits) == 1
    assert edits[0].span == (0, 1)
    assert edits[0].text == "Clos network"
    assert edits[0].source == "glossary"
    assert edits[0].reason == "exact_correction"
    accepted, rejected = validate_edits(
        edits, words, tier_a_spans=glossary_tier_a_spans(edits), config=full)
    assert accepted == edits
    assert rejected == []


def test_exact_correction_single_token_bissection():
    """Part 0：人工审定单 token 精确纠错 bissection -> bisection。"""
    words = _words(["bissection", "bandwidth"])
    edits, flags = scan_glossary(words, _glossary(), CFG)
    assert flags == []
    assert len(edits) == 1
    assert edits[0].span == (0, 0)
    assert edits[0].text == "bisection"
    assert edits[0].source == "glossary"
    assert edits[0].reason == "exact_correction"


def test_surface_stopword_guard_skips_without_edit_or_flag():
    """B3：surface/命中窗口任一 token ∈ mining.stopwords -> 静默 no-op
    并计数；不得自动改写，也不得产 glossary_ambiguous。"""
    glossary = _glossary(_gterm("The Network"))
    words = _words(["the", "netwurk"])
    diagnostics: dict = {}
    edits, flags = scan_glossary(words, glossary, CFG, diagnostics=diagnostics)
    assert edits == []
    assert flags == []
    assert diagnostics["glossary_stopword_skips"] >= 1

    glossary = _glossary(_gterm("Network Bits"))
    words = _words(["network,", "it's"])
    diagnostics = {}
    edits, flags = scan_glossary(words, glossary, CFG, diagnostics=diagnostics)
    assert edits == []
    assert flags == []
    assert diagnostics["glossary_stopword_skips"] >= 1


def test_exact_correction_precedes_glossary_tier_and_never_bare_close():
    """B4：exact corrections 先于 glossary fuzzy/形态匹配，reason 固定；
    裸 close 不在审定条目内，不做任何改写。"""
    glossary = _glossary(_gterm("Clos Networks", tier="B"))
    words = _words(["close", "networks"])
    edits, flags = scan_glossary(words, glossary, CFG)
    assert flags == []
    assert len(edits) == 1
    assert edits[0].span == (0, 1)
    assert edits[0].text == "Clos networks"
    assert edits[0].source == "glossary"
    assert edits[0].reason == "exact_correction"

    edits, flags = scan_glossary(_words(["close", "the", "door"]),
                                 _glossary(), CFG)
    assert edits == [] and flags == []


# ---------------------------------------------------------------------------
# M9 Part 0：flag 降噪（规则 a/b/c/d）与缩写大小写恢复
# ---------------------------------------------------------------------------


def test_part0_rule_a_single_word_translate_suppressed():
    """规则 a：单词 surface 且 policy=translate -> 静默 no-op；keep 仍 flag。"""
    glossary = _glossary(
        _gterm("Berkeley", policy="translate"),
        _gterm("Kahneman", policy="keep"),
    )
    words = _words(["berkelley", "kahnemann"])
    edits, flags = scan_glossary(words, glossary, CFG)
    assert edits == []
    assert [f["word_span"] for f in flags] == [[1, 1]]
    assert "Kahneman" in flags[0]["evidence"]
    assert "Berkeley" not in flags[0]["evidence"]


def test_part0_rule_a_multiword_translate_not_suppressed():
    """规则 a 只抑制单词 surface：多词 translate 术语仍进入灰区候选。

    B1/B2 后 Tier A 多词 fuzzy（"slow startt" lev 1/10=0.1）默认不再
    自动 replace，而产 glossary_ambiguous 交 LLM 仲裁。
    """
    glossary = _glossary(_gterm("Slow Start", policy="translate"))
    words = _words(["slow", "startt"])
    edits, flags = scan_glossary(words, glossary, CFG)
    assert edits == []
    assert len(flags) == 1
    assert flags[0]["word_span"] == [0, 1]
    assert "Slow Start" in flags[0]["evidence"]


def test_part0_rule_b_flag_min_score():
    """规则 b：score < flag_min_score（0.75）不产 flag；>= 0.75 且过
    A1/A2 门（tier A、lev ≤ 0.15）保留（M10 修正后正例改用 tier A，
    tier B 命中被 A2 静默）。"""
    glossary = _glossary(_gterm("Packet", tier="A"))  # "packag" 0.667
    words = _words(["packag"])
    assert scan_glossary(words, glossary, CFG) == ([], [])

    glossary = _glossary(_gterm("Router", tier="A"))  # "routerr" 0.857, lev 0.143
    words = _words(["routerr"])
    edits, flags = scan_glossary(words, glossary, CFG)
    assert edits == []
    assert len(flags) == 1


def test_part0_rule_c_skips_question_and_long_terms():
    """规则 c：以 ? 结尾或词数 > max_term_words 的整个术语跳过匹配。

    "datacentr" 若问题式标题未被跳过必然命中灰区（同窗口形态），用对照
    术语 "Router" 证明同一词流里扫描器仍在正常产 flag。
    """
    glossary = _glossary(
        _gterm("What is a Datacenter?"),                        # 4 词 ? 结尾 -> 跳过
        _gterm("Sharing Resources: Circuit Switching vs. Packet Switching"),
        _gterm("Router"),                                       # 对照：正常产 flag
    )
    words = _words(["what", "is", "a", "datacentr", "routerr"])
    edits, flags = scan_glossary(words, glossary, CFG)
    assert edits == []
    assert [f["word_span"] for f in flags] == [[4, 4]]
    assert "Router" in flags[0]["evidence"]


def test_part0_rule_d_per_term_cap():
    """规则 d：同 term 保留分值最高的 max_occurrences_per_term=3 条。

    四处对 "Berkeley" 的偏差均在 A1 lev 门内（dist ≤ 1，lev ≤ 0.125）：
    "berkelley" 0.941 / "berkley" 0.933 / "berkelfy" 0.875 / "berkelay"
    0.875（与 berkelfy 同分，平分按 word_span 升序 -> 后者被截断，
    保留前三）；对照："berkeleley" lev 2/10=0.2 超 A1 门直接抑制。
    """
    glossary = _glossary(_gterm("Berkeley", policy="keep"))
    words = _words(["berkelley", "pad00",   # 0.941
                    "berkley", "pad01",     # 0.933
                    "berkelfy", "pad02",    # 0.875
                    "berkelay", "pad03"])   # 0.875 同分靠后被截断
    edits, flags = scan_glossary(words, glossary, CFG)
    assert edits == []
    assert len(flags) == 3
    assert [f["word_span"][0] for f in flags] == [0, 2, 4]


def test_part0_rule_d_global_cap():
    """规则 d：全视频按分值截断至 max_flags_per_video=80。

    90 个互不相似的 7 字符 1 词术语（policy=keep），各命中一次
    （"tterm000"≈"term000" lev 1/7≈0.143 过 A1 门）-> 90 flag -> 截 80。
    """
    terms = [_gterm(f"term{k:03d}", policy="keep") for k in range(90)]
    glossary = _glossary(*terms)
    texts = []
    for k in range(90):
        texts.append(f"tterm{k:03d}")
        texts.append(f"pad{k:02d}")
    edits, flags = scan_glossary(_words(texts), glossary, CFG)
    assert edits == []
    assert len(flags) == 80
    # 截断保留分值最高者（1/15 InDel 同分 -> 平分按 span 升序保留前 80）
    spans = [tuple(f["word_span"]) for f in flags]
    assert spans == sorted(spans)
    assert (0, 0) in spans and (178, 178) not in spans


def test_part0_acronym_casing_restore_paths():
    """缩写大小写恢复矩阵（Part 0）：
    - "mtu" -> "MTU"：term 全大写 + surface 全大写 + 非 stopword -> 恢复；
    - "ack"（type=term 但 term 全大写）-> "ACK" 恢复；
    - "maximum transmission unit"（别名全称 surface 非全大写）-> no-op；
    - "am"（stopword 重合，实测文本破坏）-> no-op；
    - "autonomous system"（term 非全大写且 type=term）-> no-op；
    - "MTU"（raw 与规范形态一致）-> no-op。
    """
    glossary = _glossary(
        _gterm("MTU", aliases=["Maximum Transmission Unit"],
               policy="keep"),
        _gterm("ACK", policy="keep"),
        _gterm("AM", policy="keep"),
        _gterm("Autonomous System", policy="translate"),
    )
    words = _words(["mtu", "ack", "am", "MTU"])
    edits, flags = scan_glossary(words, glossary, CFG)
    assert flags == []
    assert [(e.span, e.text) for e in edits] == [((0, 0), "MTU"), ((1, 1), "ACK")]

    # 别名全称 + 普通术语：散文维持 no-op
    words = _words(["maximum", "transmission", "unit", "autonomous", "system"])
    edits, flags = scan_glossary(words, glossary, CFG)
    assert edits == []
    assert flags == []


def test_part0_restore_edit_passes_validate_edits():
    """恢复 edit 过 M1 全部门（casefold 相等 -> 归一化距离 0，无需豁免）。"""
    full = load_config()
    glossary = _glossary(_gterm("BGP", policy="keep"))
    words = _words(["bgp", "speaks"] + [f"pad{k:02d}" for k in range(28)])
    edits, flags = scan_glossary(words, glossary, CFG)
    assert len(edits) == 1 and flags == []
    accepted, rejected = validate_edits(edits, words, config=full)
    assert accepted == edits
    assert rejected == []


def test_m10_correction_tier_gate_case_restore():
    """A2：Tier B 术语的缩写大小写恢复被关闭（纠错通道 Tier 限定）。

    "mtu" 对 tier B "MTU"：casefold 精确相等但 tier ∉ correction_tiers
    -> 不产 replace（M10 修正前产），也不产 flag（精确分支无 flag）；
    tier A 对照恢复规范大写。
    """
    words = _words(["mtu"])
    glossary_b = _glossary(_gterm("MTU", tier="B"))
    assert scan_glossary(words, glossary_b, CFG) == ([], [])

    glossary_a = _glossary(_gterm("MTU", tier="A"))
    edits, flags = scan_glossary(words, glossary_a, CFG)
    assert flags == []
    assert [(e.span, e.text) for e in edits] == [((0, 0), "MTU")]


# ---------------------------------------------------------------------------
# M8 Phase 3：build_glossary 编排（zh_review 决策 -> glossary.json）
# ---------------------------------------------------------------------------


def _write_zh_review(course_dir, rows):
    lines = ["# 审核点 2 模拟表", "\t".join(ZH_COLUMNS)]
    for row in rows:
        lines.append("\t".join(row))
    path = course_dir / "zh_review.tsv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_build_glossary_end_to_end(tmp_path, capsys):
    course_dir = tmp_path / "glossary" / "cs168"
    _write_review_inputs(course_dir)
    _write_zh_review(course_dir, [
        ["Network", "B", "translate", "网络", "y"],
        ["Facebook", "A", "keep", "Facebook", "n"],  # n -> 兜底 keep/term
    ])

    glossary = build_glossary(course_dir)
    assert glossary["course"] == "cs168"
    assert [t["term"] for t in glossary["terms"]] == ["Network", "Facebook"]
    assert glossary["terms"][0]["zh"] == "网络"
    assert glossary["terms"][0]["policy"] == "translate"
    assert glossary["terms"][1]["zh"] == "Facebook"
    assert glossary["terms"][1]["policy"] == "keep"

    data = json.loads((course_dir / "glossary.json").read_text(encoding="utf-8"))
    validate_glossary(data)
    out = capsys.readouterr().out
    assert "y=1" in out and "n=1" in out

    # 断点续跑（§12）：已存在 -> 校验后跳过；--force 重算结果一致
    again = build_glossary(course_dir)
    assert "跳过" in capsys.readouterr().out
    assert again["terms"] == glossary["terms"]
    forced = build_glossary(course_dir, force=True)
    assert forced["terms"] == glossary["terms"]


def test_build_glossary_preserves_existing_zh_policy_all_sources(tmp_path):
    """B4：既有 glossary 的 zh/policy 对全部 source 优先于 zh_review 提案。"""
    course_dir = tmp_path / "glossary" / "cs168"
    course_dir.mkdir(parents=True)
    names = ["Layers", "ASes Want Autonomy and Privacy", "DHCP Servers",
             "Duals", "Step 1: DHCP"]
    baseline = {"Layers": ("\u5c42", "translate"),
                "ASes Want Autonomy and Privacy": ("AS \u5e0c\u671b\u81ea\u6cbb\u4e0e\u9690\u79c1", "translate"),
                "DHCP Servers": ("DHCP \u670d\u52a1\u5668", "translate"),
                "Duals": ("\u5bf9\u5076", "translate"),
                "Step 1: DHCP": ("\u6b65\u9aa41\uff1aDHCP", "translate")}
    pool = {"course": "cs168", "source_repo": "", "source_commit": "abc123",
            "terms": [_term(n) for n in names]}
    (course_dir / "term_pool.json").write_text(
        json.dumps(pool, ensure_ascii=False), encoding="utf-8")
    generate_candidates_tsv([], course_dir / "candidates.tsv")
    (course_dir / "glossary.json").write_text(
        json.dumps({"course": "cs168", "source_repo": "", "source_commit": "abc123",
                    "terms": [{**_term(n), "zh": baseline[n][0],
                               "policy": baseline[n][1]} for n in names]},
                   ensure_ascii=False), encoding="utf-8")
    _write_zh_review(course_dir, [
        [n, "A", "keep", "PROPOSED-"+n, "y", ""] for n in names])

    forced = build_glossary(course_dir, force=True)
    for term in forced["terms"]:
        assert (term["zh"], term["policy"]) == baseline[term["term"]]


def test_build_glossary_requires_zh_review(tmp_path):
    course_dir = tmp_path / "glossary" / "cs168"
    course_dir.mkdir(parents=True)
    with pytest.raises(FileNotFoundError, match="zh_review.tsv"):
        build_glossary(course_dir)


def test_build_glossary_requires_candidates(tmp_path):
    course_dir = tmp_path / "glossary" / "cs168"
    course_dir.mkdir(parents=True)
    _write_zh_review(course_dir, [["Network", "B", "keep", "Network", "y"]])
    with pytest.raises(FileNotFoundError, match="candidates.tsv"):
        build_glossary(course_dir)
