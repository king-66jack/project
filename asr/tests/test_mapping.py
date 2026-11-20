"""pipeline.mapping 单测：归一化 / 字符流 / 快路径 / 慢路径 / fallback /
标注生成（punct_after）/ 落盘与合并断言 / 断点续跑。

全部内存或 tmp_path fixture，不依赖 GPU / Ollama / 网络 / 真实视频数据。
覆盖卡片要求的场景：缩写、连字符、数字、失配、fallback。
"""

import json
from pathlib import Path

import pytest

from pipeline.mapping import (
    _norm,
    annotate_chunk,
    build_asr_stream,
    build_word_stream,
    fast_path_spans,
    map_chunk_words,
    process_video,
    slow_path_spans,
)
from pipeline.schema import Word


def make_words(texts):
    """构造带全局时间的词流（时间与映射判定无关，仅满足 schema）。"""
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


# ---------------------------------------------------------------------------
# A. 归一化
# ---------------------------------------------------------------------------


def test_norm_casefold_and_alnum_only():
    assert _norm("Kahneman's") == "kahnemans"
    assert _norm("U.S.-based") == "usbased"
    assert _norm("Don't") == "dont"
    assert _norm("3.14") == "314"
    assert _norm("Hello, World!") == "helloworld"
    assert _norm("") == ""


def test_build_asr_stream_records_original_indices():
    a_str, a_orig = build_asr_stream("a, b")
    assert a_str == "ab"
    assert a_orig == [0, 3]

    a_str, a_orig = build_asr_stream("Don't stop")
    assert a_str == "dontstop"
    # D o n t s t o p -> 原始下标撇号被跳过
    assert a_orig == [0, 1, 2, 4, 6, 7, 8, 9]


def test_build_asr_stream_casefold_shared_index():
    # casefold 展开字符共享同一原始下标
    a_str, a_orig = build_asr_stream("ß")
    assert a_str == "ss"
    assert a_orig == [0, 0]


def test_build_word_stream_offsets():
    words = make_words(["Hello,", "world."])
    b_str, offsets = build_word_stream(words)
    assert b_str == "helloworld"
    assert offsets == [(0, 5), (5, 10)]


def test_build_word_stream_empty_norm_token():
    words = make_words(["hello", ",,,"])
    b_str, offsets = build_word_stream(words)
    assert b_str == "hello"
    assert offsets == [(0, 5), (5, 5)]


# ---------------------------------------------------------------------------
# C. 快路径（含缩写 / 连字符 / 数字 / 撇号 / 大小写恢复）
# ---------------------------------------------------------------------------


def test_fast_path_exact_with_case_and_punctuation():
    transcription = "Hello, world. It's Dr. Smith's U.S.-based lab."
    words = make_words(transcription.split())  # 对齐器词与原文逐 token 一致

    a_str, a_orig = build_asr_stream(transcription)
    b_str, b_offsets = build_word_stream(words)
    spans = fast_path_spans(a_str, a_orig, b_str, b_offsets)

    assert spans is not None  # 快路径命中
    expected_slices = ["Hello", "world", "It's", "Dr", "Smith's",
                       "U.S.-based", "lab"]
    for span, want in zip(spans, expected_slices):
        s, e = span
        assert transcription[s:e] == want


def test_fast_path_all_exact_match_values():
    transcription = "The router forwards 3 packets."
    words = make_words(transcription.split())
    classified = map_chunk_words(transcription, words)
    assert [match for match, _ in classified] == ["exact"] * 5


def test_fast_path_returns_none_on_mismatch():
    a_str, a_orig = build_asr_stream("the quick brown fox")
    b_str, b_offsets = build_word_stream(make_words(["the", "brown", "fox"]))
    assert fast_path_spans(a_str, a_orig, b_str, b_offsets) is None


def test_fast_path_empty_norm_word_yields_none():
    # 快路径成立但空归一化词无锚定字符 -> 该词 span 为 None
    a_str, a_orig = build_asr_stream("hello world")
    b_str, b_offsets = build_word_stream(make_words(["hello", "world", ",,,"]))
    spans = fast_path_spans(a_str, a_orig, b_str, b_offsets)
    assert spans == [(0, 5), (6, 11), None]


# ---------------------------------------------------------------------------
# D/E. 慢路径与 fallback
# ---------------------------------------------------------------------------


def test_slow_path_fuzzy_and_fallback():
    # 对齐器把数字 "3" 转写成 "three"：快路径失配，走慢路径
    transcription = "The router forwards 3 packets."
    words = make_words(["The", "router", "forwards", "three", "packets"])

    classified = map_chunk_words(transcription, words)

    matches = [match for match, _ in classified]
    assert matches == ["fuzzy", "fuzzy", "fuzzy", "fallback", "fuzzy"]

    spans = [span for _, span in classified]
    assert transcription[spans[0][0]:spans[0][1]] == "The"
    assert transcription[spans[1][0]:spans[1][1]] == "router"
    assert transcription[spans[2][0]:spans[2][1]] == "forwards"
    assert spans[3] is None                       # fallback：asr_span = null
    assert transcription[spans[4][0]:spans[4][1]] == "packets"


def test_slow_path_word_straddling_blocks_is_fallback():
    # 词的 B 区间跨越两个不连续匹配块 -> A 位置不连续 -> fallback。
    # 注：A、B 两侧都相邻的匹配块会被 difflib 合并为一个块，
    # 因此"跨块但 A 位置连续"的场景不会出现，连续递增检查是安全网。
    a_str, a_orig = build_asr_stream("abXYcd")
    b_str, b_offsets = build_word_stream(make_words(["abcd"]))
    spans = slow_path_spans(a_str, a_orig, b_str, b_offsets)
    assert spans == [None]


def test_map_chunk_words_all_fallback_when_nothing_matches():
    transcription = "totally different text"
    words = make_words(["zzz", "yyy"])
    classified = map_chunk_words(transcription, words)
    assert classified == [("fallback", None), ("fallback", None)]


def test_map_chunk_words_empty_inputs():
    assert map_chunk_words("", []) == []
    # 有词无 A 流：全部 fallback
    assert map_chunk_words(".,;!", make_words(["hello"])) == [("fallback", None)]


# ---------------------------------------------------------------------------
# 标注生成（punct_after / R5 / idx 偏移）
# ---------------------------------------------------------------------------


def test_annotate_chunk_punct_after_on_fast_path():
    # 缩写 "Dr." 的句点在词后间隙 -> punct_after 恢复；词内标点由切片恢复
    transcription = "Hello, world. It's Dr. Smith's U.S.-based lab."
    annotations = annotate_chunk(transcription, make_words(transcription.split()))

    expected = [
        ("Hello,", (0, 5), ","),      # 间隙 ", "
        ("world.", (7, 12), "."),     # 间隙 ". "
        ("It's", (14, 18), ""),       # 间隙 " "
        ("Dr.", (19, 21), "."),       # 缩写句点在间隙中
        ("Smith's", (23, 30), ""),
        ("U.S.-based", (31, 41), ""),
        ("lab.", (42, 45), "."),      # 文末句点
    ]
    assert [(a.text, a.asr_span, a.punct_after) for a in annotations] == expected
    assert all(a.match == "exact" for a in annotations)
    assert [a.idx for a in annotations] == list(range(7))
    assert all(a.sentence_id is None for a in annotations)


def test_annotate_chunk_fallback_keeps_punct_empty():
    # 对齐器把数字 "3" 转写成 "three"：该词 fallback，
    # 其 punct_after 必须为空（R5），且前词间隙中的数字不算标点
    transcription = "The router forwards 3 packets."
    annotations = annotate_chunk(
        transcription, make_words(["The", "router", "forwards", "three", "packets"]))

    assert annotations[3].match == "fallback"
    assert annotations[3].asr_span is None
    assert annotations[3].punct_after == ""
    # "forwards" 的间隙 " 3 "：数字是字母数字，不进 punct_after
    assert annotations[2].punct_after == ""
    assert annotations[4].punct_after == "."      # 最后一个可映射词 -> 文末
    assert annotations[0].match == "fuzzy"


def test_annotate_chunk_quotes_and_dashes_in_gap():
    # 间隙中的引号与连字符逐字照抄，不做猜测
    transcription = 'He said "hi" -- ok.'
    annotations = annotate_chunk(
        transcription, make_words(["He", "said", "hi", "ok"]))

    puncts = [a.punct_after for a in annotations]
    assert puncts == ["", '"', '"--', "."]


def test_annotate_chunk_idx_offset():
    annotations = annotate_chunk("Hi.", make_words(["Hi"]), idx_offset=10)
    assert [a.idx for a in annotations] == [10]


# ---------------------------------------------------------------------------
# process_video：落盘 / 合并断言 / 断点续跑
# ---------------------------------------------------------------------------


def write_alignment_fixtures(alignment_dir: Path, chunks):
    """写 chunk json + full.json（词按块序拼接，与真实管线同构）。"""
    video_dir = alignment_dir / "vid"
    video_dir.mkdir(parents=True, exist_ok=True)
    full_words = []
    for name, transcription, texts in chunks:
        words = make_words(texts)
        payload = {
            "video_name": "vid",
            "chunk_name": name,
            "language": "English",
            "transcription": transcription,
            "chunk_start_seconds": 0.0,
            "words": [w.to_dict() for w in words],
        }
        (video_dir / f"{name}.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        full_words.extend(w.to_dict() for w in words)
    full = {
        "video_name": "vid",
        "language": "English",
        "languages": ["English"],
        "words": full_words,
    }
    (video_dir / "full.json").write_text(
        json.dumps(full, ensure_ascii=False), encoding="utf-8")


def read_annotations(refine_dir: Path) -> list[dict]:
    path = refine_dir / "vid" / "annotations.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_process_video_writes_refine_artifacts(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    write_alignment_fixtures(alignment_dir, [
        ("chunk_0001", "Hello, world.", ["Hello,", "world."]),
        ("chunk_0002", "Ok, bye.", ["Ok,", "bye."]),
    ])

    summary = process_video(
        "vid", alignment_dir=alignment_dir, refine_dir=refine_dir)

    annotations = read_annotations(refine_dir)
    assert [a["text"] for a in annotations] == ["Hello,", "world.", "Ok,", "bye."]
    assert [a["idx"] for a in annotations] == [0, 1, 2, 3]
    assert annotations[0]["asr_span"] == [0, 5]     # T[0:5] == "Hello"
    assert annotations[0]["punct_after"] == ","
    assert annotations[1]["punct_after"] == "."
    assert annotations[2]["asr_span"] == [0, 2]     # 第二块自己的 transcription
    assert annotations[3]["punct_after"] == "."
    assert all(a["match"] == "exact" for a in annotations)
    assert all(a["sentence_id"] is None for a in annotations)

    chunk1 = json.loads(
        (refine_dir / "vid" / "chunks" / "chunk_0001.json")
        .read_text(encoding="utf-8"))
    assert chunk1["stats"] == {"exact": 2, "fuzzy": 0, "fallback": 0}
    assert len(chunk1["annotations"]) == 2
    assert chunk1["annotations"][0]["idx"] == 0

    assert summary["chunk_total"] == 2
    assert summary["word_total"] == 4
    assert summary["exact"] == 4
    mapping_metrics = json.loads(
        (refine_dir / "vid" / "mapping" / "metrics.json")
        .read_text(encoding="utf-8"))
    assert mapping_metrics["elapsed_seconds"] >= 0
    assert mapping_metrics["word_total"] == 4


def test_process_video_fallback_stats(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    write_alignment_fixtures(alignment_dir, [
        ("chunk_0001", "The router forwards 3 packets.",
         ["The", "router", "forwards", "three", "packets"]),
    ])

    summary = process_video(
        "vid", alignment_dir=alignment_dir, refine_dir=refine_dir)

    annotations = read_annotations(refine_dir)
    assert annotations[3]["match"] == "fallback"
    assert annotations[3]["asr_span"] is None
    assert annotations[3]["punct_after"] == ""      # R5
    assert summary["fallback"] == 1
    assert summary["fuzzy"] == 4

    chunk1 = json.loads(
        (refine_dir / "vid" / "chunks" / "chunk_0001.json")
        .read_text(encoding="utf-8"))
    assert chunk1["stats"] == {"exact": 0, "fuzzy": 4, "fallback": 1}


def test_process_video_merge_assertion_length_mismatch(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    write_alignment_fixtures(alignment_dir, [
        ("chunk_0001", "Hello, world.", ["Hello,", "world."]),
    ])
    # 篡改 full.json：少一个词 -> 长度断言失败即报错（R12 唯一例外）
    full_path = alignment_dir / "vid" / "full.json"
    full = json.loads(full_path.read_text(encoding="utf-8"))
    full["words"] = full["words"][:1]
    full_path.write_text(json.dumps(full, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(ValueError, match="合并断言失败"):
        process_video("vid", alignment_dir=alignment_dir, refine_dir=refine_dir)
    assert not (refine_dir / "vid" / "annotations.json").exists()


def test_process_video_merge_assertion_text_mismatch(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    write_alignment_fixtures(alignment_dir, [
        ("chunk_0001", "Hello, world.", ["Hello,", "world."]),
    ])
    full_path = alignment_dir / "vid" / "full.json"
    full = json.loads(full_path.read_text(encoding="utf-8"))
    full["words"][1]["text"] = "mismatched"
    full_path.write_text(json.dumps(full, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(ValueError, match="合并断言失败"):
        process_video("vid", alignment_dir=alignment_dir, refine_dir=refine_dir)
    assert not (refine_dir / "vid" / "annotations.json").exists()


def test_process_video_resume_skips_existing(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    write_alignment_fixtures(alignment_dir, [
        ("chunk_0001", "Hello, world.", ["Hello,", "world."]),
    ])

    assert process_video(
        "vid", alignment_dir=alignment_dir, refine_dir=refine_dir) != {}

    # 断点续跑：annotations.json 已存在 -> 整体跳过，产物不被触碰
    annotations_path = refine_dir / "vid" / "annotations.json"
    annotations_path.write_text("sentinel", encoding="utf-8")
    chunk_path = refine_dir / "vid" / "chunks" / "chunk_0001.json"
    chunk_payload = json.loads(chunk_path.read_text(encoding="utf-8"))
    chunk_payload["stats"] = "sentinel"
    chunk_path.write_text(json.dumps(chunk_payload), encoding="utf-8")

    assert process_video(
        "vid", alignment_dir=alignment_dir, refine_dir=refine_dir) == {}
    assert annotations_path.read_text(encoding="utf-8") == "sentinel"
    assert json.loads(chunk_path.read_text(encoding="utf-8"))["stats"] == "sentinel"

    # --force：全部重算并覆盖
    summary = process_video(
        "vid", force=True, alignment_dir=alignment_dir, refine_dir=refine_dir)
    assert summary["word_total"] == 2
    assert [a["text"] for a in read_annotations(refine_dir)] == ["Hello,", "world."]
    restored = json.loads(chunk_path.read_text(encoding="utf-8"))
    assert restored["stats"] == {"exact": 2, "fuzzy": 0, "fallback": 0}


def test_process_video_force_warns_sentence_id_cleared(tmp_path, capsys):
    """E2：mapping --force 前显著警告 sentence_id 清空及下游重跑。"""
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    write_alignment_fixtures(alignment_dir, [
        ("chunk_0001", "Hello, world.", ["Hello,", "world."]),
    ])
    process_video("vid", alignment_dir=alignment_dir, refine_dir=refine_dir)
    capsys.readouterr()

    process_video(
        "vid", force=True, alignment_dir=alignment_dir, refine_dir=refine_dir)
    out = capsys.readouterr().out
    assert "警告" in out
    assert "sentence_id" in out
    assert "nlp_b / arbitrate / split / translate" in out


def test_process_video_missing_chunks_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        process_video(
            "nope",
            alignment_dir=tmp_path / "empty",
            refine_dir=tmp_path / "refine")

