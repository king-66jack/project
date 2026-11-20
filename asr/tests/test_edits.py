"""pipeline.edits 单测：校验门（§6 顺序）+ apply_edits + rejected.json（R6）。

- 全部内存 fixture，不依赖 GPU / Ollama / 网络 / 真实视频数据。
- 阈值来自 config.yaml 基线（其一致性由 test_config_baseline.py 保证），
  本文件不硬编码数值参数。
"""

import json

import pytest

from pipeline.edits import (
    _max_window_edited_ratio,
    apply_edits,
    normalize_text,
    validate_edits,
    write_rejected,
)
from pipeline.schema import DisplayUnit, Edit, Word


def make_words(texts, base=100.0, step=0.5, dur=0.5):
    """按词序构造词流；词 k 占用 [base + k*step, base + k*step + dur]（二进制精确值）。"""
    words = []
    for k, text in enumerate(texts):
        gs = base + k * step
        words.append(Word(
            text=text,
            start_time=0.1,
            end_time=0.1 + dur,
            global_start_time=gs,
            global_end_time=gs + dur,
        ))
    return words


def edit_delete(i, j, reason="test"):
    return Edit(op="delete", span=(i, j), text=None, source="nlp", reason=reason)


def edit_replace(i, j, text, reason="test", source="nlp"):
    return Edit(op="replace", span=(i, j), text=text, source=source, reason=reason)


def pad_words(words, total):
    """在词流末尾追加中性词至 total 长度。

    中性词不在任何白名单内：只用于把有效滑窗 w=min(density_window, N)
    稀释到不干扰本测试所验证的门，不参与任何编辑。
    """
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


# ---------------------------------------------------------------------------
# normalize_text
# ---------------------------------------------------------------------------


def test_normalize_text_keeps_letters_and_digits_only():
    assert normalize_text("Kahneman's") == "kahnemans"
    assert normalize_text("U.S.") == "us"
    assert normalize_text("Don't") == "dont"
    assert normalize_text("Hello, World!") == "helloworld"
    assert normalize_text("3.14") == "314"
    assert normalize_text("") == ""


# ---------------------------------------------------------------------------
# 校验门 1：越界
# ---------------------------------------------------------------------------


def test_range_gates_rejected():
    words = make_words(["hello", "world", "today"])
    for span in [(-1, 0), (0, 3), (2, 1)]:
        accepted, rejected = validate_edits([edit_delete(*span)], words)
        assert accepted == []
        assert len(rejected) == 1
        assert rejected[0]["reject_reason"].startswith("out_of_range")


# ---------------------------------------------------------------------------
# 校验门 2：不重叠
# ---------------------------------------------------------------------------


def test_overlap_gate_rejected():
    words = pad_words(make_words(["um", "um", "um", "um"]), 30)
    accepted, rejected = validate_edits(
        [edit_delete(1, 2), edit_delete(2, 3)], words)
    assert [e.span for e in accepted] == [(1, 2)]
    assert len(rejected) == 1
    assert rejected[0]["reject_reason"].startswith("overlap")


def test_replace_and_delete_overlap_rejected():
    words = pad_words(make_words(["um", "um", "um"]), 30)
    accepted, rejected = validate_edits(
        [
            edit_replace(1, 1, "anythinggoes", source="llm"),
            edit_delete(1, 1),
        ],
        words,
        tier_a_spans={(1, 1)},  # 让 replace 绕过相似度门，专测重叠门
    )
    assert [e.span for e in accepted] == [(1, 1)]
    assert accepted[0].op == "replace"
    assert len(rejected) == 1
    assert rejected[0]["reject_reason"].startswith("overlap")


# ---------------------------------------------------------------------------
# 校验门 3：相似度（rapidfuzz Levenshtein，作用于 normalize_text 后文本）
# ---------------------------------------------------------------------------


def test_similarity_over_limit_rejected():
    words = make_words(["the", "router", "table"])
    accepted, rejected = validate_edits(
        [edit_replace(1, 1, "xyzzyplugh")], words)
    assert accepted == []
    assert rejected[0]["reject_reason"].startswith("similarity")


def test_similarity_within_limit_accepted():
    words = pad_words(make_words(["the", "router", "table"]), 30)
    accepted, rejected = validate_edits([edit_replace(1, 1, "rooter")], words)
    assert rejected == []
    assert [e.span for e in accepted] == [(1, 1)]
    assert accepted[0].text == "rooter"


def test_similarity_n_to_1_join_and_normalize():
    # 原文 "Kahneman 's" 归一化后与 "Kahneman's" 相同，距离 0
    words = pad_words(make_words(["Kahneman", "'s", "spoke"]), 30)
    accepted, rejected = validate_edits(
        [edit_replace(0, 1, "Kahneman's", source="glossary")], words)
    assert rejected == []
    assert [(e.span, e.text) for e in accepted] == [((0, 1), "Kahneman's")]


def test_tier_a_span_exempt_from_similarity():
    words = pad_words(make_words(["the", "Kahneman", "spoke"]), 30)
    edit = edit_replace(1, 1, "totally_different_xxx", source="glossary")

    accepted, rejected = validate_edits([edit], words)
    assert accepted == []
    assert rejected[0]["reject_reason"].startswith("similarity")

    accepted, rejected = validate_edits(
        [edit], words, tier_a_spans={(1, 1)})
    assert rejected == []
    assert [e.span for e in accepted] == [(1, 1)]


def test_tier_a_only_exempt_for_listed_spans():
    words = make_words(["the", "Kahneman", "spoke"])
    accepted, rejected = validate_edits(
        [edit_replace(2, 2, "totally_different_xxx")],
        words,
        tier_a_spans={(1, 1)},  # 只有 span (1,1) 豁免
    )
    assert accepted == []
    assert rejected[0]["reject_reason"].startswith("similarity")


# ---------------------------------------------------------------------------
# 校验门 4：delete 白名单（语气词 / dedup 白名单内的相邻重复词，排除 that）
# ---------------------------------------------------------------------------


def test_delete_filler_um_accepted():
    words = pad_words(make_words(["hello", "um", "world"]), 30)
    accepted, rejected = validate_edits([edit_delete(1, 1)], words)
    assert rejected == []
    assert [e.span for e in accepted] == [(1, 1)]


def test_delete_non_whitelisted_word_rejected():
    words = make_words(["hello", "router", "world"])
    accepted, rejected = validate_edits([edit_delete(1, 1)], words)
    assert accepted == []
    assert rejected[0]["reject_reason"].startswith("delete_whitelist")


def test_delete_adjacent_duplicate_the_the_accepted():
    words = pad_words(make_words(["the", "the", "cat"]), 30)
    accepted, rejected = validate_edits([edit_delete(1, 1)], words)
    assert rejected == []
    assert [e.span for e in accepted] == [(1, 1)]


def test_delete_duplicate_case_insensitive():
    words = pad_words(make_words(["The", "the", "cat"]), 30)
    accepted, rejected = validate_edits([edit_delete(1, 1)], words)
    assert rejected == []
    assert [e.span for e in accepted] == [(1, 1)]


def test_delete_that_that_rejected():
    # 重复词白名单严禁包含 that（ARCHITECTURE §6）
    words = make_words(["that", "that", "cat"])
    accepted, rejected = validate_edits([edit_delete(1, 1)], words)
    assert accepted == []
    assert rejected[0]["reject_reason"].startswith("delete_whitelist")


def test_delete_mixed_span_requires_every_word_whitelisted():
    words = make_words(["um", "um", "router", "um"])
    accepted, rejected = validate_edits([edit_delete(0, 2)], words)
    assert accepted == []
    assert rejected[0]["reject_reason"].startswith("delete_whitelist")


# ---------------------------------------------------------------------------
# 校验门 5：密度（滑窗内被编辑词占比 <= max_density）
# ---------------------------------------------------------------------------


def test_density_gate_rejects_clustered_edits():
    # N=100，基线 density_window=50、max_density=0.10：
    # 词 0-4 连续 5 个语气词可全部接受（5/50=0.10），第 6 个触发密度门；
    # 词 99 远离簇，不落进同一满窗，仍被接受。
    texts = ["um"] * 6 + [f"tok{k}" for k in range(6, 99)] + ["eh"]
    words = make_words(texts)
    edits = [edit_delete(k, k, reason=f"filler:um{k}") for k in range(6)]
    edits.append(edit_delete(99, 99, reason="filler:eh"))

    accepted, rejected = validate_edits(edits, words)

    assert [e.span for e in accepted] == [
        (0, 0), (1, 1), (2, 2), (3, 3), (4, 4), (99, 99),
    ]
    assert len(rejected) == 1
    assert rejected[0]["reject_reason"].startswith("density")
    assert rejected[0]["span"] == [5, 5]


def test_density_gate_local_window_ignores_remote_cluster():
    """C：只看包含当前 span 的窗口；远处密集簇不拦住无关编辑。"""
    edited = list(range(6)) + [99]
    assert _max_window_edited_ratio(edited, 100, 50, (99, 99)) == 1 / 50
    # 本地密集仍应拦：span 0 的窗口覆盖 0-5。
    assert _max_window_edited_ratio(edited, 100, 50, (0, 0)) == 6 / 50


def test_density_gate_short_stream_rejects_dense_edits():
    # Part 0 修正：有效窗口 w = min(density_window, N)，
    # 短词流（N=30 < density_window=50）同样受密度门保护。
    # 20 个 replace 全部走 Tier A 豁免，使密度门成为唯一拦截点。
    texts = [f"tok{k:02d}" for k in range(30)]
    words = make_words(texts)
    edits = [edit_replace(k, k, f"z{k:02d}", source="glossary") for k in range(20)]

    accepted, rejected = validate_edits(
        edits, words, tier_a_spans={(k, k) for k in range(20)})

    # 贪心：3/30=0.10 可接受，第 4 个起 4/30>0.10 拒绝
    assert [e.span for e in accepted] == [(0, 0), (1, 1), (2, 2)]
    assert len(rejected) == 17
    assert all(item["reject_reason"].startswith("density") for item in rejected)


def test_density_gate_short_stream_allows_sparse_edits():
    # 同为 N=30，仅 2 个稀疏 replace（相似度合法）：2/30 <= 0.10 全部通过
    texts = [f"tok{k:02d}" for k in range(30)]
    words = make_words(texts)
    edits = [
        edit_replace(5, 5, "tok05x", source="glossary"),
        edit_replace(20, 20, "tok20x", source="glossary"),
    ]

    accepted, rejected = validate_edits(edits, words)

    assert rejected == []
    assert [e.span for e in accepted] == [(5, 5), (20, 20)]


def test_exact_corrections_excluded_from_density_numerator():
    """D：同句 3 处 exact_correction 后，邻近重复词删除仍应通过。"""
    texts = ["close", "networks"] * 3 + ["the", "the"] + [
        f"tok{k:02d}" for k in range(22)]
    words = make_words(texts)  # N=30
    exact = [
        edit_replace(0, 1, "Clos networks", reason="exact_correction",
                     source="glossary"),
        edit_replace(2, 3, "Clos networks", reason="exact_correction",
                     source="glossary"),
        edit_replace(4, 5, "Clos networks", reason="exact_correction",
                     source="glossary"),
    ]
    duplicate = edit_delete(7, 7, reason="dup:the")
    accepted, rejected = validate_edits(
        [*exact, duplicate], words,
        tier_a_spans={tuple(e.span) for e in exact})

    assert rejected == []
    assert [e.span for e in accepted] == [(0, 1), (2, 3), (4, 5), (7, 7)]


# ---------------------------------------------------------------------------
# 每条拒绝必须带 reject_reason（R6）
# ---------------------------------------------------------------------------


def test_rejections_always_carry_reason():
    words_short = make_words(
        ["hello", "world", "um", "um", "the", "the", "that", "that"])
    words_padded = pad_words(words_short, 30)  # 稀释密度门，专测重叠门
    probes = [
        (words_short, [edit_delete(-1, 0)], 1),          # 越界
        (words_short, [edit_delete(0, 8)], 1),           # j >= N
        (words_short, [edit_delete(2, 1)], 1),           # i > j
        (words_padded, [edit_delete(2, 4), edit_delete(3, 3)], 1),
        # (2,4) 合法接受（3/30=0.10），(3,3) 重叠拒绝
        (words_short, [edit_replace(0, 0, "xyzzy")], 1),  # 相似度
        (words_short, [edit_delete(0, 0)], 1),           # delete 白名单
        (words_short, [Edit(op="insert", span=(0, 0), text=None,
                            source="nlp", reason="x")], 1),  # schema 非法
    ]

    rejected_all = []
    for words, edits, want_rejected in probes:
        accepted, rejected = validate_edits(edits, words)
        assert len(rejected) == want_rejected, (edits, rejected)
        rejected_all.extend(rejected)

    assert len(rejected_all) == sum(want for _, _, want in probes)
    for item in rejected_all:
        assert isinstance(item["reject_reason"], str)
        assert item["reject_reason"]
        # 记录必须保留补丁本身的可审计字段
        assert {"op", "span", "source", "reason"} <= set(item)


# ---------------------------------------------------------------------------
# apply_edits：纯函数，时间继承 / delete / atomic / 零时长 / 顺序
# ---------------------------------------------------------------------------


def test_apply_replace_n_to_1_time_inheritance():
    words = make_words(["Kahneman", "'s", "spoke"])
    units = apply_edits(words, [edit_replace(0, 1, "Kahneman's", source="glossary")])

    assert len(units) == 2
    first = units[0]
    assert isinstance(first, DisplayUnit)
    assert first.text == "Kahneman's"          # 显示文本用 edit.text
    assert first.word_span == (0, 1)
    assert first.atomic is True
    assert first.start == pytest.approx(words[0].global_start_time)
    assert first.end == pytest.approx(words[1].global_end_time)

    second = units[1]
    assert second.text == "spoke"
    assert second.word_span == (2, 2)
    assert second.atomic is False
    assert second.start == pytest.approx(words[2].global_start_time)
    assert second.end == pytest.approx(words[2].global_end_time)


def test_apply_delete_removes_words():
    words = make_words(["hello", "um", "world"])
    units = apply_edits(words, [edit_delete(1, 1)])
    assert [(u.text, u.word_span, u.atomic) for u in units] == [
        ("hello", (0, 0), False),
        ("world", (2, 2), False),
    ]


def test_apply_atomic_flag_correct():
    words = make_words(["in", "the", "lab"])
    units = apply_edits(words, [edit_replace(1, 2, "the lab", source="glossary")])
    assert [(u.text, u.atomic) for u in units] == [("in", False), ("the lab", True)]


def test_apply_zero_duration_word_kept():
    words = [
        Word("hello", 0.0, 0.4, 100.0, 100.4),
        Word("x", 0.5, 0.5, 100.5, 100.5),      # 零时长词
        Word("world", 0.6, 1.0, 100.6, 101.0),
    ]
    units = apply_edits(words, [])
    assert len(units) == 3                       # 不丢弃
    zero = units[1]
    assert zero.text == "x"                      # 文本保留
    assert zero.start == pytest.approx(100.5)    # 时间原样继承
    assert zero.end == pytest.approx(100.5)
    assert zero.word_span == (1, 1)
    assert zero.atomic is False


def test_apply_unit_order_matches_word_order():
    words = make_words(["um", "b", "c", "d", "e"])
    units = apply_edits(words, [
        edit_replace(2, 3, "CD", source="glossary"),
        edit_delete(0, 0),
    ])
    assert [(u.word_span, u.text, u.atomic) for u in units] == [
        ((1, 1), "b", False),
        ((2, 3), "CD", True),
        ((4, 4), "e", False),
    ]


def test_apply_accepts_dict_inputs():
    # full.json / edits.json 的原始 dict 形态直接可用
    words = [
        {"text": "hello", "start_time": 0.0, "end_time": 0.4,
         "global_start_time": 10.0, "global_end_time": 10.4},
        {"text": "um", "start_time": 0.5, "end_time": 0.9,
         "global_start_time": 10.5, "global_end_time": 10.9},
        {"text": "world", "start_time": 1.0, "end_time": 1.4,
         "global_start_time": 11.0, "global_end_time": 11.4},
    ]
    edits = [{"op": "delete", "span": [1, 1], "source": "nlp", "reason": "filler:um"}]
    units = apply_edits(words, edits)
    assert [u.text for u in units] == ["hello", "world"]
    assert [u.word_span for u in units] == [(0, 0), (2, 2)]


def test_apply_rejects_overlapping_edits():
    words = make_words(["a", "b", "c"])
    with pytest.raises(ValueError, match="重叠"):
        apply_edits(words, [
            edit_replace(0, 1, "xx"),
            edit_replace(1, 2, "yy"),
        ])


def test_apply_rejects_insert_op():
    words = make_words(["a", "b"])
    edit = Edit(op="insert", span=(0, 0), text="x", source="nlp", reason="r")
    with pytest.raises(ValueError, match="insert"):
        apply_edits(words, [edit])


def test_apply_rejects_out_of_range_span():
    words = make_words(["a", "b"])
    with pytest.raises(ValueError, match="越界"):
        apply_edits(words, [edit_delete(5, 5)])


def test_apply_is_pure_no_files_written(tmp_path):
    words = make_words(["hello", "um", "world"])
    before = list(tmp_path.iterdir())
    apply_edits(words, [edit_delete(1, 1)])
    assert list(tmp_path.iterdir()) == before


# ---------------------------------------------------------------------------
# write_rejected（R6）
# ---------------------------------------------------------------------------


def test_write_rejected_roundtrip(tmp_path):
    words = make_words(["hello", "router", "world"])
    accepted, rejected = validate_edits([edit_delete(1, 1, reason="filler:router")], words)
    assert accepted == []
    assert len(rejected) == 1

    out = tmp_path / "sub" / "rejected.json"
    write_rejected(rejected, out)

    raw = out.read_text(encoding="utf-8")
    data = json.loads(raw)
    assert data == rejected
    # ensure_ascii=False：中文原因原样落盘
    assert "语气词" in raw
    assert data[0]["reject_reason"].startswith("delete_whitelist")
    assert data[0]["span"] == [1, 1]
