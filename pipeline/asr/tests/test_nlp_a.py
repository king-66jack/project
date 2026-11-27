"""pipeline.nlp_a 单测：语气词/相邻重复扫描、校验门交互、分区合并写回、
术语接口预留、诊断计数、断点续跑。

全部内存或 tmp_path fixture，不依赖 GPU / Ollama / 网络 / 真实视频数据。
fixture 长度均按密度门语义（有效窗口 w = min(density_window, N)）设计，
使稀疏场景通过、密集簇场景按预期被部分拒绝。
"""

import json
from pathlib import Path

import pytest

from pipeline.config import load_config
from pipeline.edits import validate_edits
from pipeline.nlp_a import (
    build_glossary_edits,
    process_video,
    resolve_glossary,
    scan_candidates,
)
from pipeline.schema import Edit, Word

CFG = load_config()  # 真实 config.yaml：白名单/密度门/filler_warn_ratio 的唯一来源（R9）


def make_words(texts):
    """构造带全局时间的词流（时间与清理判定无关，仅满足 schema）。"""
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


def pad_words(words, total):
    """末尾追加互不相同的中性词至 total 长度（稀释密度门，不触发规则 A/B）。"""
    padded = list(words)
    base = 100.0 + len(words) * 0.5
    for k in range(total - len(words)):
        gs = base + k * 0.5
        padded.append(Word(
            text=f"pad{k:02d}",
            start_time=0.1,
            end_time=0.6,
            global_start_time=gs,
            global_end_time=gs + 0.5,
        ))
    return padded


def write_nlp_fixtures(alignment_dir: Path, refine_dir: Path, texts,
                       punct_afters=None):
    """写 full.json + annotations.json（M2 同构，供 process_video 只读）。"""
    words = make_words(texts)
    video_dir = alignment_dir / "vid"
    video_dir.mkdir(parents=True, exist_ok=True)
    (video_dir / "full.json").write_text(json.dumps({
        "video_name": "vid",
        "language": "English",
        "languages": ["English"],
        "words": [w.to_dict() for w in words],
    }, ensure_ascii=False), encoding="utf-8")

    if punct_afters is None:
        punct_afters = [""] * len(words)
    annotations = [
        {
            "idx": i,
            "text": w.text,
            "asr_span": [i, i + 1],
            "punct_after": punct_afters[i],
            "match": "exact",
            "sentence_id": None,
        }
        for i, w in enumerate(words)
    ]
    video_refine = refine_dir / "vid"
    video_refine.mkdir(parents=True, exist_ok=True)
    (video_refine / "annotations.json").write_text(
        json.dumps(annotations, ensure_ascii=False), encoding="utf-8")
    return words


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 规则 A：语气词
# ---------------------------------------------------------------------------


def test_filler_words_deleted():
    texts = ["um", "hello", "uh", "world", "er", "again", "hmm", "ok"]
    words = pad_words(make_words(texts), 50)  # 4/50=0.08 <= 0.10，密度门放行
    candidates = scan_candidates(words, CFG)
    assert [e.span for e in candidates] == [(0, 0), (2, 2), (4, 4), (6, 6)]
    assert [e.reason for e in candidates] == [
        "filler:um", "filler:uh", "filler:er", "filler:hmm"]
    accepted, rejected = validate_edits(candidates, words, config=CFG)
    assert rejected == []
    assert len(accepted) == 4
    assert all(e.op == "delete" and e.source == "nlp" for e in accepted)


def test_filler_case_insensitive():
    words = pad_words(make_words(["Um", "hello"]), 20)
    candidates = scan_candidates(words, CFG)
    assert [(e.span, e.reason) for e in candidates] == [((0, 0), "filler:Um")]
    accepted, rejected = validate_edits(candidates, words, config=CFG)
    assert rejected == []
    assert len(accepted) == 1


def test_non_whitelisted_word_not_deleted():
    words = pad_words(make_words(["router", "hello"]), 20)
    assert scan_candidates(words, CFG) == []


# ---------------------------------------------------------------------------
# 规则 B：相邻重复
# ---------------------------------------------------------------------------


def test_dup_the_the_deletes_second():
    words = pad_words(make_words(["the", "the", "cat"]), 30)
    candidates = scan_candidates(words, CFG)
    assert [(e.span, e.reason) for e in candidates] == [((1, 1), "dup:the")]
    accepted, rejected = validate_edits(candidates, words, config=CFG)
    assert rejected == []
    assert [e.span for e in accepted] == [(1, 1)]  # 保留首次出现


def test_dup_case_insensitive():
    words = pad_words(make_words(["The", "the", "cat"]), 30)
    candidates = scan_candidates(words, CFG)
    assert [(e.span, e.reason) for e in candidates] == [((1, 1), "dup:the")]


def test_that_that_not_deleted():
    # that 不在 dedup_whitelist（config 基线严禁包含 that）
    words = pad_words(make_words(["that", "that", "cat"]), 30)
    assert scan_candidates(words, CFG) == []


def test_the_the_the_deletes_two():
    words = pad_words(make_words(["the", "the", "the", "cat"]), 30)
    candidates = scan_candidates(words, CFG)
    assert [e.span for e in candidates] == [(1, 1), (2, 2)]
    accepted, rejected = validate_edits(candidates, words, config=CFG)
    assert rejected == []
    assert [e.span for e in accepted] == [(1, 1), (2, 2)]


def test_router_router_not_deleted():
    words = pad_words(make_words(["router", "router", "cat"]), 30)
    assert scan_candidates(words, CFG) == []


def test_non_adjacent_dup_not_deleted():
    # 源流不相邻：the router the -> 第二个 the 不删
    words = pad_words(make_words(["the", "router", "the", "cat"]), 30)
    assert scan_candidates(words, CFG) == []

    # 规则 C：被语气词隔开的重复 the um the -> um 删，第二个 the 不删
    words = pad_words(make_words(["the", "um", "the", "cat"]), 30)
    candidates = scan_candidates(words, CFG)
    assert [(e.span, e.reason) for e in candidates] == [((1, 1), "filler:um")]
    assert not any(e.reason.startswith("dup:") for e in candidates)


# ---------------------------------------------------------------------------
# 密度门交互（预期行为：密集簇部分被拒，保守设计）
# ---------------------------------------------------------------------------


def test_dense_cluster_partially_rejected():
    texts = ["um", "um", "um", "um", "um", "um", "tok0", "tok1", "tok2", "tok3"]
    words = make_words(texts)  # N=10 < density_window=50 -> w=10
    candidates = scan_candidates(words, CFG)
    assert len(candidates) == 6

    accepted, rejected = validate_edits(candidates, words, config=CFG)
    # 贪心：1/10=0.10 可接受，其后 2/10>0.10 逐一拒绝
    assert [e.span for e in accepted] == [(0, 0)]
    assert len(rejected) == 5
    assert all(r["reject_reason"].startswith("density") for r in rejected)


# ---------------------------------------------------------------------------
# 规则 D/E/F：统一过门 + 分区合并写回
# ---------------------------------------------------------------------------


def test_partition_merge_preserves_other_sources(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    # 填充到 20 词：1 个语气词删除 1/20=0.05，密度门放行
    words = pad_words(make_words(["um", "hello"]), 20)
    write_nlp_fixtures(alignment_dir, refine_dir, [w.text for w in words])

    edits_path = refine_dir / "vid" / "edits.json"
    existing = [
        {"op": "delete", "span": [3, 3], "text": None,
         "source": "llm", "reason": "llm:manual"},
        {"op": "delete", "span": [0, 0], "text": None,
         "source": "nlp", "reason": "filler:old"},
        {"op": "replace", "span": [5, 6], "text": "stale",
         "source": "glossary", "reason": "glossary:A:Stale"},
    ]
    edits_path.write_text(json.dumps(existing, ensure_ascii=False),
                          encoding="utf-8")

    summary = process_video("vid", force=True,
                            alignment_dir=alignment_dir, refine_dir=refine_dir)
    assert summary["accepted"] == 1

    data = load_json(edits_path)
    assert len(data) == 2
    assert data[0] == existing[0]  # 非 nlp/glossary 条目原样保留（含顺序）
    assert data[1]["source"] == "nlp"
    assert data[1]["span"] == [0, 0]
    assert data[1]["reason"] == "filler:um"  # 旧 nlp 条目被本次产出替换
    # 旧 glossary 条目同样被替换（source ∈ {nlp, glossary} 均由本步全量重建）
    assert all(e["reason"] != "glossary:A:Stale" for e in data)


def test_all_written_edits_pass_validate(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    texts = ["um", "the", "the", "hello"]
    words = pad_words(make_words(texts), 30)
    # fixture 与 words 逐词一致
    write_nlp_fixtures(alignment_dir, refine_dir, [w.text for w in words])

    summary = process_video("vid", alignment_dir=alignment_dir,
                            refine_dir=refine_dir)
    assert summary["accepted"] == 2  # filler:um + dup:the(第二个)

    edits = [Edit.from_dict(d) for d in load_json(refine_dir / "vid" / "edits.json")]
    assert all(e.op == "delete" and e.source == "nlp" for e in edits)
    accepted, rejected = validate_edits(edits, words, config=CFG)
    assert rejected == []
    assert [e.span for e in accepted] == [e.span for e in edits]


def test_zero_candidates_writes_empty_lists(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    words = pad_words(make_words(["hello", "world"]), 20)
    write_nlp_fixtures(alignment_dir, refine_dir, [w.text for w in words])

    summary = process_video("vid", alignment_dir=alignment_dir,
                            refine_dir=refine_dir)
    assert summary["accepted"] == 0
    assert load_json(refine_dir / "vid" / "edits.json") == []
    assert load_json(refine_dir / "vid" / "rejected.json") == []


# ---------------------------------------------------------------------------
# 规则 G：术语接口预留
# ---------------------------------------------------------------------------


def test_resolve_glossary_missing_glossary_file(tmp_path, capsys):
    courses = tmp_path / "courses.yaml"
    courses.write_text("courses:\n  cs168:\n    videos: [vid]\n", encoding="utf-8")
    result = resolve_glossary(
        "vid", courses_path=courses, glossary_dir=tmp_path / "glossary")
    assert result is None
    assert "警告" in capsys.readouterr().out


def test_resolve_glossary_unmapped_video(tmp_path, capsys):
    courses = tmp_path / "courses.yaml"
    courses.write_text("courses:\n  cs168:\n    videos: [other]\n", encoding="utf-8")
    result = resolve_glossary(
        "vid", courses_path=courses, glossary_dir=tmp_path / "glossary")
    assert result is None
    assert "未映射" in capsys.readouterr().out


def test_resolve_glossary_missing_courses_yaml(tmp_path, capsys):
    result = resolve_glossary(
        "vid", courses_path=tmp_path / "nope.yaml",
        glossary_dir=tmp_path / "glossary")
    assert result is None
    assert "警告" in capsys.readouterr().out


def test_resolve_glossary_empty_courses(tmp_path, capsys):
    courses = tmp_path / "courses.yaml"
    courses.write_text("", encoding="utf-8")
    result = resolve_glossary(
        "vid", courses_path=courses, glossary_dir=tmp_path / "glossary")
    assert result is None
    assert "警告" in capsys.readouterr().out


def _valid_glossary() -> dict:
    """最小合法 glossary.json（过 validate_glossary）。"""
    return {
        "course": "cs168",
        "source_repo": "test",
        "source_commit": "abc",
        "terms": [{
            "term": "MTU", "aliases": ["Maximum Transmission Unit"],
            "type": "acronym", "source": "glossary.md", "tier": "A",
            "definition": "", "zh": "MTU", "policy": "keep",
        }],
    }


def test_resolve_glossary_returns_parsed_dict(tmp_path):
    courses = tmp_path / "courses.yaml"
    courses.write_text("courses:\n  cs168:\n    videos: [vid]\n", encoding="utf-8")
    glossary_dir = tmp_path / "glossary" / "cs168"
    glossary_dir.mkdir(parents=True)
    glossary = _valid_glossary()
    (glossary_dir / "glossary.json").write_text(
        json.dumps(glossary), encoding="utf-8")
    result = resolve_glossary(
        "vid", courses_path=courses, glossary_dir=tmp_path / "glossary")
    assert result == glossary


def test_resolve_glossary_invalid_glossary_warns_and_skips(tmp_path, capsys):
    courses = tmp_path / "courses.yaml"
    courses.write_text("courses:\n  cs168:\n    videos: [vid]\n", encoding="utf-8")
    glossary_dir = tmp_path / "glossary" / "cs168"
    glossary_dir.mkdir(parents=True)
    (glossary_dir / "glossary.json").write_text(
        json.dumps({"terms": [{"term": "MTU"}]}), encoding="utf-8")
    result = resolve_glossary(
        "vid", courses_path=courses, glossary_dir=tmp_path / "glossary")
    assert result is None
    assert "校验失败" in capsys.readouterr().out


def test_build_glossary_edits_empty_table_returns_empty():
    words = make_words(["hello"])
    annotations = [{"idx": 0, "text": "hello", "asr_span": [0, 1],
                    "punct_after": "", "match": "exact", "sentence_id": None}]
    assert build_glossary_edits(words, annotations, {"terms": []}, CFG) == []


def test_literal_disambiguation_prevents_dctcp_dc_tcp_cross_replace():
    """B：DCTCP 与 DC-TCP 归一后同形，但 literal 不同不得互相替换。"""
    glossary = {"terms": [
        {"term": "DC-TCP", "aliases": [], "type": "term", "tier": "A",
         "policy": "keep", "zh": "DC-TCP", "source": "test"},
        {"term": "DCTCP", "aliases": [], "type": "term", "tier": "A",
         "policy": "keep", "zh": "DCTCP", "source": "test"},
    ]}
    # 原文已各自命中自身 literal：不产生任何 replace。
    assert build_glossary_edits(
        make_words(["DCTCP", "DC-TCP"]), [], glossary, CFG) == []

    # 小写原文也只恢复到自己 literal 的规范拼写，不跨术语互换。
    edits = build_glossary_edits(
        make_words(["dctcp", "dc-tcp"]), [], glossary, CFG)
    assert [(e.span, e.text) for e in edits] == [
        ((0, 0), "DCTCP"), ((1, 1), "DC-TCP")]


def _write_glossary_files(tmp_path):
    """写 courses.yaml + 合法 glossary.json（含一个 Tier A 多词纠错术语）。"""
    courses = tmp_path / "courses.yaml"
    courses.write_text("courses:\n  cs168:\n    videos: [vid]\n", encoding="utf-8")
    glossary_dir = tmp_path / "glossary" / "cs168"
    glossary_dir.mkdir(parents=True)
    (glossary_dir / "glossary.json").write_text(json.dumps({
        "course": "cs168", "source_repo": "test", "source_commit": "abc",
        "terms": [{
            "term": "Congestion Control", "aliases": [],
            "type": "term", "source": "glossary.md", "tier": "A",
            "definition": "", "zh": "拥塞控制", "policy": "translate",
        }],
    }, ensure_ascii=False), encoding="utf-8")
    return courses, tmp_path / "glossary"


def test_process_video_glossary_edits_and_flags(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    # "conestion control" 为 "Congestion Control" 的 ASR 变体（fuzz 0.97）
    words = pad_words(make_words(["conestion", "control"]), 20)
    write_nlp_fixtures(alignment_dir, refine_dir, [w.text for w in words])
    courses, glossary_dir = _write_glossary_files(tmp_path)

    summary = process_video(
        "vid", force=True, alignment_dir=alignment_dir, refine_dir=refine_dir,
        courses_path=courses, glossary_dir=glossary_dir)
    assert summary["glossary_edit_candidates"] == 0   # B1/B2：默认不自动改
    assert summary["glossary_flags"] == 1
    stage_metrics = load_json(refine_dir / "vid" / "nlp_a" / "metrics.json")
    assert stage_metrics["elapsed_seconds"] >= 0
    assert stage_metrics["glossary_flags"] == 1

    data = load_json(refine_dir / "vid" / "edits.json")
    assert [e for e in data if e["source"] == "glossary"] == []

    flags = load_json(refine_dir / "vid" / "flags.json")
    assert len(flags) == 1
    assert flags[0]["type"] == "glossary_ambiguous"
    assert flags[0]["word_span"] == [0, 1]
    assert "Congestion Control" in flags[0]["evidence"]


def test_process_video_glossary_rerun_force_partition(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    words = pad_words(make_words(["conestion", "control"]), 20)
    write_nlp_fixtures(alignment_dir, refine_dir, [w.text for w in words])
    courses, glossary_dir = _write_glossary_files(tmp_path)

    process_video("vid", force=True, alignment_dir=alignment_dir,
                  refine_dir=refine_dir, courses_path=courses,
                  glossary_dir=glossary_dir)

    # 模拟后续阶段的分区内容：llm edits + nlp_b 的 4 类 flag 与旧 glossary_ambiguous
    edits_path = refine_dir / "vid" / "edits.json"
    old_edits = [
        {"op": "delete", "span": [3, 3], "text": None,
         "source": "llm", "reason": "llm:keep"},
    ]
    edits_path.write_text(json.dumps(old_edits, ensure_ascii=False),
                          encoding="utf-8")
    flags_path = refine_dir / "vid" / "flags.json"
    flags_path.write_text(json.dumps([
        {"type": "long_run_on", "sentence_id": 0, "word_span": [0, 1],
         "context": "ctx", "evidence": "e"},
        {"type": "glossary_ambiguous", "sentence_id": None, "word_span": [9, 9],
         "context": "old", "evidence": "old"},
    ], ensure_ascii=False), encoding="utf-8")

    summary = process_video("vid", force=True, alignment_dir=alignment_dir,
                            refine_dir=refine_dir, courses_path=courses,
                            glossary_dir=glossary_dir)
    assert summary["accepted"] == 0  # B1/B2：模糊命中只产 flag，不产 edit

    data = load_json(edits_path)
    assert len(data) == 1
    assert data[0] == old_edits[0]           # llm 原样保留；无 glossary 自动改写

    flags = load_json(flags_path)
    # 旧 glossary_ambiguous 被本次扫描替换；nlp_b 的 long_run_on 原样保留
    assert [f["type"] for f in flags] == ["long_run_on", "glossary_ambiguous"]
    assert flags[1]["word_span"] == [0, 1]


def test_process_video_skips_glossary_when_unmapped(tmp_path, capsys):
    # 真实 courses.yaml（cs168.videos 为空）-> 未映射 -> 警告并跳过，不中断
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    words = pad_words(make_words(["um", "hello"]), 20)
    write_nlp_fixtures(alignment_dir, refine_dir, [w.text for w in words])

    summary = process_video("vid", alignment_dir=alignment_dir,
                            refine_dir=refine_dir)
    assert "未映射" in capsys.readouterr().out
    assert summary["accepted"] == 1  # 语气词照常产出


# ---------------------------------------------------------------------------
# 规则 H/I/J：诊断计数、断点续跑、零候选
# ---------------------------------------------------------------------------


def test_sentence_end_punct_diagnostic(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    texts = ["um", "um!", "hello"] + [f"pad{k:02d}" for k in range(27)]
    punct_afters = [".", "", "", "."] + [""] * 26  # idx3 是未删除词，不计入
    write_nlp_fixtures(alignment_dir, refine_dir, texts, punct_afters)

    summary = process_video("vid", alignment_dir=alignment_dir,
                            refine_dir=refine_dir)
    # 被删词 idx0 携带 punct_after="."，idx1 词文本 "um!" 携带 "!"
    assert summary["sentence_end_punct"] == 2
    assert summary["accepted"] == 2  # 2/30=0.067，密度门放行


def test_resume_skips_and_force_rebuilds(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    words = pad_words(make_words(["um", "hello"]), 20)
    write_nlp_fixtures(alignment_dir, refine_dir, [w.text for w in words])

    first = process_video("vid", alignment_dir=alignment_dir,
                          refine_dir=refine_dir)
    assert first["accepted"] == 1

    edits_path = refine_dir / "vid" / "edits.json"
    rejected_path = refine_dir / "vid" / "rejected.json"
    edits_path.write_text("sentinel", encoding="utf-8")
    rejected_path.write_text("sentinel", encoding="utf-8")

    # 断点续跑：edits.json 已存在 -> 整体跳过，产物不被触碰
    assert process_video("vid", alignment_dir=alignment_dir,
                         refine_dir=refine_dir) == {}
    assert edits_path.read_text(encoding="utf-8") == "sentinel"
    assert rejected_path.read_text(encoding="utf-8") == "sentinel"

    # --force 重建（分区合并会读取旧文件，故恢复为合法 JSON 再重建）
    edits_path.write_text("[]", encoding="utf-8")
    rejected_path.write_text("[]", encoding="utf-8")
    rebuilt = process_video("vid", force=True,
                            alignment_dir=alignment_dir, refine_dir=refine_dir)
    assert rebuilt["accepted"] == 1
    data = load_json(edits_path)
    assert len(data) == 1
    assert data[0]["reason"] == "filler:um"
    assert load_json(rejected_path) == []


def test_filler_ratio_warning_printed(tmp_path, capsys):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    texts = ["um", "um", "um", "um", "um", "um", "tok0", "tok1", "tok2", "tok3"]
    write_nlp_fixtures(alignment_dir, refine_dir, texts)

    summary = process_video("vid", alignment_dir=alignment_dir,
                            refine_dir=refine_dir)
    out = capsys.readouterr().out
    assert "显著警告" in out          # 6/10=60% > edits.filler_warn_ratio=0.10
    assert summary["filler_candidates"] == 6
    assert summary["accepted"] == 1   # 密度门保守拒绝，仅告警不中断
