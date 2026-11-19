"""pipeline.nlp_b 单测：显示文本/字符映射、pysbd 断句与缩写注入、
sentence_id 分配（R7 原子防御）、被删词继承、flags 五类、断点续跑。

process_video 路径的 fixture 自 M4a 起为 render_units 的切片渲染输入
（带标点 chunk transcription + 逐块标注）；单元级用例直接构造 DisplayUnit。

全部内存或 tmp_path fixture；pysbd 为纯 CPU 离线库，无网络/模型依赖。
"""

import json
from pathlib import Path

import pytest

from pipeline.config import load_config
from pipeline.nlp_b import (
    FLAG_TYPES,
    assign_unit_sentence_ids,
    build_display_text,
    build_flags,
    map_word_sentence_ids,
    process_video,
    segment_sentences,
)
from pipeline.schema import Annotation, DisplayUnit, Word

CFG = load_config()  # 真实 config.yaml：nlp.* 阈值与缩写表唯一来源（R9）


def make_words(texts):
    """构造带全局时间的词流（时间与断句无关，仅满足 schema）。"""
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


def make_units(texts):
    """单词单元序列（word_span=(k, k)，atomic=False）。"""
    return [
        DisplayUnit(
            text=text,
            start=100.0 + k * 0.5,
            end=100.5 + k * 0.5,
            word_span=(k, k),
            atomic=False,
        )
        for k, text in enumerate(texts)
    ]


def write_b_fixtures(alignment_dir: Path, refine_dir: Path, texts,
                     matches=None, deletes=None, replaces=None):
    """写 render_units 全部只读输入 + annotations.json（M4a 同构，只读输入）。

    M4a 起 NLP-B 的显示文本来自 render_units 切片渲染，fixture 须提供
    带标点的 chunk transcription 与逐块标注：texts 为期望显示文本
    （token + 句末标点），token = 去掉尾部 .!? 的部分；单 chunk 结构。
    """
    tokens = [text.rstrip(".!?") for text in texts]
    puncts = [text[len(token):] for text, token in zip(texts, tokens)]
    n = len(texts)

    video_dir = alignment_dir / "vid"
    video_refine = refine_dir / "vid"
    video_dir.mkdir(parents=True, exist_ok=True)
    (video_refine / "chunks").mkdir(parents=True, exist_ok=True)

    words = make_words(tokens)
    if matches is None:
        matches = ["exact"] * n

    # transcription 与 asr_span：token + punct 以单空格连接，span 取 token 区间
    parts = []
    spans = []
    cursor = 0
    for token, punct in zip(tokens, puncts):
        spans.append([cursor, cursor + len(token)])
        parts.append(token + punct)
        cursor += len(token) + len(punct) + 1
    transcription = " ".join(parts)

    (video_dir / "full.json").write_text(json.dumps({
        "video_name": "vid",
        "language": "English",
        "languages": ["English"],
        "words": [w.to_dict() for w in words],
    }, ensure_ascii=False), encoding="utf-8")
    (video_dir / "chunk_0001.json").write_text(json.dumps({
        "video_name": "vid",
        "chunk_name": "chunk_0001",
        "language": "English",
        "transcription": transcription,
        "chunk_start_seconds": 0.0,
        "words": [w.to_dict() for w in words],
    }, ensure_ascii=False), encoding="utf-8")

    annotations = [
        {
            "idx": i,
            "text": tokens[i],
            "asr_span": None if matches[i] == "fallback" else spans[i],
            "punct_after": "" if matches[i] == "fallback" else puncts[i],
            "match": matches[i],
            "sentence_id": None,
        }
        for i in range(n)
    ]
    (video_refine / "annotations.json").write_text(
        json.dumps(annotations, ensure_ascii=False), encoding="utf-8")
    (video_refine / "chunks" / "chunk_0001.json").write_text(
        json.dumps({
            "video_name": "vid",
            "chunk_name": "chunk_0001",
            "annotations": annotations,
            "stats": {},
        }, ensure_ascii=False), encoding="utf-8")

    edits = []
    for i, j in (deletes or []):
        edits.append({"op": "delete", "span": [i, j],
                      "source": "nlp", "reason": f"filler:{texts[i]}"})
    for i, j, text in (replaces or []):
        edits.append({"op": "replace", "span": [i, j], "text": text,
                      "source": "llm", "reason": "llm:test"})
    (video_refine / "edits.json").write_text(
        json.dumps(edits, ensure_ascii=False), encoding="utf-8")


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 显示文本与字符映射
# ---------------------------------------------------------------------------


def test_build_display_text_char_map():
    units = make_units(["Hello", "atomic world", "tail"])
    display, char_to_du = build_display_text(units)
    assert display == "Hello atomic world tail"
    assert len(char_to_du) == len(display)
    # "Hello" -> 单元0；其后空格归单元0；"atomic world" -> 单元1；空格归单元1
    assert char_to_du[0] == 0 and char_to_du[4] == 0 and char_to_du[5] == 0
    assert char_to_du[6] == 1 and char_to_du[17] == 1 and char_to_du[18] == 1
    assert char_to_du[19] == 2 and char_to_du[22] == 2


# ---------------------------------------------------------------------------
# pysbd 断句与缩写注入（卡片 D）
# ---------------------------------------------------------------------------


def test_abbreviations_not_split():
    texts = ["Dr.", "Smith", "works", "at", "the", "U.S.", "lab,", "e.g.",
             "the", "one", "near", "MIT.", "The", "value", "is", "3.14",
             "here.", "See", "J.", "R.", "Oppenheimer", "speak."]
    display, _ = build_display_text(make_units(texts))
    boundaries = segment_sentences(display, CFG)
    slices = [display[s:e] for s, e in boundaries]
    for probe in ["Dr. Smith", "U.S.", "e.g.", "3.14", "J. R. Oppenheimer"]:
        assert any(probe in sl for sl in slices), f"被误切: {probe}"


def test_abbreviation_injection_covers_config_terms():
    # eq/ch/vol/approx 不在 pysbd 内置表，依赖 config extra_abbreviations 注入
    texts = ["Read", "Eq.", "MTU", "and", "Ch.", "3,", "see", "Vol.", "2",
             "and", "approx.", "50", "pages."]
    display, _ = build_display_text(make_units(texts))
    boundaries = segment_sentences(display, CFG)
    assert len(boundaries) == 1  # 注入后整句不切


def test_segment_boundaries_monotonic_and_exact():
    display = "Okay. Next. Fine."
    boundaries = segment_sentences(display, CFG)
    assert [display[s:e] for s, e in boundaries] == [
        "Okay. ", "Next. ", "Fine."]
    prev = 0
    for s, e in boundaries:
        assert s >= prev and e <= len(display)
        prev = e


# ---------------------------------------------------------------------------
# sentence_id 分配（R7 原子防御）
# ---------------------------------------------------------------------------


def test_atomic_unit_not_cut():
    # 原子单元文本内含句界：pysbd 在其内部切开 -> 整体归前句，不拆原子 span
    units = [
        DisplayUnit(text="Hello there. Next part", start=100.0, end=101.0,
                    word_span=(0, 1), atomic=True),
        DisplayUnit(text="tail", start=101.5, end=102.0,
                    word_span=(2, 2), atomic=False),
    ]
    display, char_to_du = build_display_text(units)
    boundaries = segment_sentences(display, CFG)
    assert len(boundaries) == 2  # pysbd 确实在原子文本内切了一刀

    sent_of_unit, sentence_infos = assign_unit_sentence_ids(
        units, char_to_du, boundaries)
    assert sent_of_unit == [0, 1]  # 原子单元整体归句0，未被拆分
    assert [(i["sentence_id"], i["du_start"], i["du_end"])
            for i in sentence_infos] == [(0, 0, 0), (1, 1, 1)]


def test_word_map_inherits_atomic_words():
    units = [
        DisplayUnit(text="Hello there. Next part", start=100.0, end=101.0,
                    word_span=(0, 1), atomic=True),
        DisplayUnit(text="tail", start=101.5, end=102.0,
                    word_span=(2, 2), atomic=False),
    ]
    sent_of_unit = [0, 1]
    assert map_word_sentence_ids(units, sent_of_unit, 3) == [0, 0, 1]


# ---------------------------------------------------------------------------
# 被删词继承（卡片 F）
# ---------------------------------------------------------------------------


def test_deleted_word_inherits_next(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    texts = ["Okay.", "um", "Next.", "um", "Fine."]
    write_b_fixtures(alignment_dir, refine_dir, texts,
                     deletes=[(1, 1), (3, 3)])

    process_video("vid", alignment_dir=alignment_dir, refine_dir=refine_dir)
    ids = [a["sentence_id"]
           for a in load_json(refine_dir / "vid" / "annotations.json")]
    # 被删词 1/3 均继承"后一个有效词"：词1 -> Next.(1)，词3 -> Fine.(2)
    assert ids == [0, 1, 1, 2, 2]


def test_tail_deleted_word_inherits_prev(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    texts = ["Okay.", "Next.", "um"]
    write_b_fixtures(alignment_dir, refine_dir, texts, deletes=[(2, 2)])

    process_video("vid", alignment_dir=alignment_dir, refine_dir=refine_dir)
    ids = [a["sentence_id"]
           for a in load_json(refine_dir / "vid" / "annotations.json")]
    # 词3 无后继有效词 -> 继承前一个有效词 Next.(1)
    assert ids == [0, 1, 1]


# ---------------------------------------------------------------------------
# flags 五类（卡片 G / §8.1）
# ---------------------------------------------------------------------------


def test_long_run_on_flagged(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    texts = [f"Word{k:02d}" for k in range(46)]  # 46 词无句末标点
    write_b_fixtures(alignment_dir, refine_dir, texts)

    summary = process_video("vid", alignment_dir=alignment_dir,
                            refine_dir=refine_dir)
    assert summary["total_sentences"] == 1
    assert summary["flag_counts"]["long_run_on"] == 1
    assert summary["flag_counts"]["case_conflict"] == 0
    flags = load_json(refine_dir / "vid" / "flags.json")
    assert flags[0]["word_span"] == [0, 45]
    assert "46" in flags[0]["evidence"]
    stage_metrics = load_json(refine_dir / "vid" / "nlp_b" / "metrics.json")
    assert stage_metrics["elapsed_seconds"] >= 0
    assert stage_metrics["total_flags"] == 1
    ids = [a["sentence_id"]
           for a in load_json(refine_dir / "vid" / "annotations.json")]
    assert ids == [0] * 46


def test_case_conflict_flagged(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    texts = ["the", "quick", "brown", "fox", "jumps."]
    write_b_fixtures(alignment_dir, refine_dir, texts)

    summary = process_video("vid", alignment_dir=alignment_dir,
                            refine_dir=refine_dir)
    assert summary["flag_counts"]["case_conflict"] == 1
    flags = load_json(refine_dir / "vid" / "flags.json")
    assert flags[0]["sentence_id"] == 0
    assert flags[0]["word_span"] == [0, 4]
    assert flags[0]["context"] == "the quick brown fox jumps."
    assert "the" in flags[0]["evidence"]


def test_case_conflict_allowlist_suppresses_common_sentence_start(tmp_path):
    """D1：句首词 casefold 命中 allowlist -> 不产 case_conflict。"""
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    write_b_fixtures(alignment_dir, refine_dir,
                     ["and", "this", "is", "fine."])

    summary = process_video("vid", alignment_dir=alignment_dir,
                            refine_dir=refine_dir)
    assert summary["flag_counts"]["case_conflict"] == 0


def test_build_flags_skips_inserted_sentence_start():
    """D2：skip_case_conflict_at 传入自插句界起点 -> 不产 case_conflict。"""
    texts = ["wuzzle", "is", "fine."]
    units = make_units(texts)
    words = make_words(texts)
    annotations = [
        Annotation(idx=k, text=word.text, asr_span=(0, 1), sentence_id=0)
        for k, word in enumerate(words)
    ]
    infos = [{"sentence_id": 0, "du_start": 0, "du_end": 2}]
    assert any(
        flag["type"] == "case_conflict"
        for flag in build_flags(units, infos, annotations, CFG))
    assert not any(
        flag["type"] == "case_conflict"
        for flag in build_flags(
            units, infos, annotations, CFG, skip_case_conflict_at={0}))


def test_long_run_on_flags_despite_internal_url_punct(tmp_path):
    """C：106 词句含 facebook.com，内部句点不得否决 long_run_on。"""
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    texts = ["We"] + [f"word{k:02d}" for k in range(103)] + [
        "facebook.com,", "today."]
    assert len(texts) == 106
    write_b_fixtures(alignment_dir, refine_dir, texts)

    summary = process_video("vid", alignment_dir=alignment_dir,
                            refine_dir=refine_dir)
    assert summary["total_sentences"] == 1
    assert summary["flag_counts"]["long_run_on"] == 1
    flags = load_json(refine_dir / "vid" / "flags.json")
    long_flag = next(f for f in flags if f["type"] == "long_run_on")
    assert long_flag["word_span"] == [0, 105]
    assert "facebook.com," in long_flag["context"]


def test_tiny_sentence_flagged(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    write_b_fixtures(alignment_dir, refine_dir, ["Okay.", "Cool."])

    summary = process_video("vid", alignment_dir=alignment_dir,
                            refine_dir=refine_dir)
    assert summary["total_sentences"] == 2
    assert summary["flag_counts"]["tiny_sentence"] == 2
    flags = load_json(refine_dir / "vid" / "flags.json")
    assert [f["sentence_id"] for f in flags] == [0, 1]
    assert all(f["context"].endswith(".") for f in flags)


def test_unmapped_region_flagged(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    texts = ["Okay.", "wuzzle", "wompus", "next."]
    write_b_fixtures(alignment_dir, refine_dir, texts,
                     matches=["exact", "fallback", "fallback", "exact"])

    summary = process_video("vid", alignment_dir=alignment_dir,
                            refine_dir=refine_dir)
    # 该版本 pysbd 在 ". + 小写" 后也切句：Okay. | wuzzle wompus next.
    assert summary["flag_counts"]["unmapped_region"] == 1
    assert summary["flag_counts"]["case_conflict"] == 1
    assert summary["flag_counts"]["tiny_sentence"] == 1
    flags = load_json(refine_dir / "vid" / "flags.json")
    unmapped = next(f for f in flags if f["type"] == "unmapped_region")
    assert "idx=1 'wuzzle'" in unmapped["evidence"]
    assert "idx=2 'wompus'" in unmapped["evidence"]
    assert unmapped["word_span"] == [1, 3]  # 该句首词是 wuzzle（Okay. 属句0）
    assert unmapped["sentence_id"] == 1


# ---------------------------------------------------------------------------
# 边界与断点续跑（卡片 H）
# ---------------------------------------------------------------------------


def test_all_words_deleted_no_units(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    write_b_fixtures(alignment_dir, refine_dir, ["um", "uh"],
                     deletes=[(0, 1)])

    summary = process_video("vid", alignment_dir=alignment_dir,
                            refine_dir=refine_dir)
    assert summary["total_sentences"] == 0
    assert load_json(refine_dir / "vid" / "flags.json") == []
    ids = [a["sentence_id"]
           for a in load_json(refine_dir / "vid" / "annotations.json")]
    assert ids == [None, None]  # 无有效词可继承，保持为空（schema 允许）


def test_resume_skips_and_force_rebuilds(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    write_b_fixtures(alignment_dir, refine_dir, ["Okay.", "Next."])

    first = process_video("vid", alignment_dir=alignment_dir,
                          refine_dir=refine_dir)
    assert first["total_sentences"] == 2

    flags_path = refine_dir / "vid" / "flags.json"
    annotations_path = refine_dir / "vid" / "annotations.json"
    flags_path.write_text("sentinel", encoding="utf-8")

    # 断点续跑：sentence_id 非空且 flags.json 存在 -> 跳过，产物不被触碰
    assert process_video("vid", alignment_dir=alignment_dir,
                         refine_dir=refine_dir) == {}
    assert flags_path.read_text(encoding="utf-8") == "sentinel"

    # --force 重建
    rebuilt = process_video("vid", force=True,
                            alignment_dir=alignment_dir, refine_dir=refine_dir)
    assert rebuilt["total_sentences"] == 2
    assert isinstance(load_json(flags_path), list)
    ids = [a["sentence_id"] for a in load_json(annotations_path)]
    assert ids == [0, 1]


def test_integration_mixed_fixture(tmp_path, capsys):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    texts = ["Okay.", "um", "Next.", "word", "here.", "lower", "start.", "um"]
    write_b_fixtures(alignment_dir, refine_dir, texts,
                     deletes=[(1, 1), (7, 7)])

    summary = process_video("vid", alignment_dir=alignment_dir,
                            refine_dir=refine_dir)
    annotations = load_json(refine_dir / "vid" / "annotations.json")
    ids = [a["sentence_id"] for a in annotations]

    # 继承语义：被删词 1 与其后有效词同句；句尾被删词 7 与前一有效词同句
    assert ids[1] == ids[2]
    assert ids[7] == ids[6]
    # 有效词全部有句号
    for k, text in enumerate(texts):
        if text != "um":
            assert ids[k] is not None

    flags = load_json(refine_dir / "vid" / "flags.json")
    assert isinstance(flags, list)
    assert all(f["type"] in FLAG_TYPES for f in flags)
    assert set(summary["flag_counts"]) == set(FLAG_TYPES)
    assert summary["total_sentences"] >= 2

    out = capsys.readouterr().out
    assert "NLP-B 完成" in out
    assert "句子总数" in out
    for flag_type in FLAG_TYPES:
        assert flag_type in out  # 各类 flag 计数逐行打印（含 0）


def test_process_video_preserves_glossary_ambiguous_flags(tmp_path):
    """M8 分区合并：nlp_a 写入的 glossary_ambiguous 保留，本步只重建其余 4 类。"""
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    texts = ["Okay.", "Next.", "word", "here.", "lower", "start."]
    write_b_fixtures(alignment_dir, refine_dir, texts)
    flags_path = refine_dir / "vid" / "flags.json"
    flags_path.write_text(json.dumps([
        {"type": "glossary_ambiguous", "sentence_id": None, "word_span": [2, 2],
         "context": "ctx", "evidence": "nlp_a"},
        {"type": "tiny_sentence", "sentence_id": 0, "word_span": [0, 0],
         "context": "ctx", "evidence": "stale"},
    ], ensure_ascii=False), encoding="utf-8")

    summary = process_video("vid", force=True,
                            alignment_dir=alignment_dir, refine_dir=refine_dir)
    flags = load_json(flags_path)
    # nlp_a 成果保留在最前（word_span 原样）；旧 4 类条目被本步重建替换
    assert flags[0]["type"] == "glossary_ambiguous"
    assert flags[0]["word_span"] == [2, 2]
    assert flags[0]["evidence"] == "nlp_a"
    assert all(f["type"] in FLAG_TYPES for f in flags)
    assert summary["flag_counts"]["glossary_ambiguous"] == 1
