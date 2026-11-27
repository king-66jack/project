"""pipeline.schema 单测：契约示例 roundtrip + 非法输入拒绝。

示例字典均取自 ARCHITECTURE.md §2.1/§2.2/§2.3/§2.4/§7.1。
不依赖 GPU / Ollama / 网络 / 真实数据。
"""

import pytest

from pipeline.schema import Annotation, Cue, DisplayUnit, Edit, Term, Word

# ---------------------------------------------------------------------------
# 契约示例
# ---------------------------------------------------------------------------

WORD_DICT = {
    "text": "today",
    "start_time": 1.0,
    "end_time": 1.25,
    "global_start_time": 800.0,
    "global_end_time": 800.25,
}

ANNOTATION_DICT = {
    "idx": 1,
    "text": "today",
    "asr_span": [3, 8],
    "punct_after": ",",
    "match": "exact",
    "sentence_id": 17,
}

EDIT_REPLACE_DICT = {
    "op": "replace",
    "span": [44, 45],
    "text": "Kahneman's",
    "source": "glossary",
    "reason": "term:Kahneman",
}

EDIT_DELETE_DICT = {
    "op": "delete",
    "span": [42, 42],
    "source": "nlp",
    "reason": "filler:um",
}

CUE_DICT = {
    "cue_id": 128,
    "sentence_id": 17,
    "word_span": [1520, 1533],
    "start": 812.34,
    "end": 816.90,
    "en_lines": ["So the router looks up the destination", "in its forwarding table."],
    "zh_lines": ["路由器会查一下目的地址", "在它自己的转发表里"],
}

TERM_DICT = {
    "term": "MTU",
    "aliases": ["Maximum Transmission Unit"],
    "type": "acronym",
    "source": "glossary.md",
    "tier": "A",
    "definition": "The largest number of bits a link can transfer...",
    "zh": "MTU",
    "policy": "keep",
}

DISPLAY_UNIT_DICT = {
    "text": "Kahneman's",
    "start": 12.0,
    "end": 12.6,
    "word_span": [44, 45],
    "atomic": True,
}

# ---------------------------------------------------------------------------
# roundtrip：to_dict(from_dict(d)) == d，且 from_dict(to_dict(obj)) == obj
# ---------------------------------------------------------------------------


def test_word_roundtrip():
    word = Word.from_dict(WORD_DICT)
    assert word.to_dict() == WORD_DICT
    assert Word.from_dict(word.to_dict()) == word


def test_annotation_roundtrip():
    annotation = Annotation.from_dict(ANNOTATION_DICT)
    assert annotation.to_dict() == ANNOTATION_DICT
    assert Annotation.from_dict(annotation.to_dict()) == annotation


def test_edit_replace_roundtrip():
    edit = Edit.from_dict(EDIT_REPLACE_DICT)
    assert edit.to_dict() == EDIT_REPLACE_DICT
    assert Edit.from_dict(edit.to_dict()) == edit


def test_edit_delete_roundtrip_without_text():
    delete = Edit.from_dict(EDIT_DELETE_DICT)
    # delete 不带 text：to_dict 省略该键，与 §2.3 示例一致
    assert delete.to_dict() == EDIT_DELETE_DICT
    assert Edit.from_dict(delete.to_dict()) == delete


def test_cue_roundtrip():
    cue = Cue.from_dict(CUE_DICT)
    assert cue.to_dict() == CUE_DICT
    assert Cue.from_dict(cue.to_dict()) == cue


def test_term_roundtrip():
    term = Term.from_dict(TERM_DICT)
    assert term.to_dict() == TERM_DICT
    assert Term.from_dict(term.to_dict()) == term


def test_display_unit_roundtrip():
    unit = DisplayUnit.from_dict(DISPLAY_UNIT_DICT)
    assert unit.to_dict() == DISPLAY_UNIT_DICT
    assert DisplayUnit.from_dict(unit.to_dict()) == unit


def test_word_times_normalized_to_float():
    word = Word.from_dict({**WORD_DICT, "start_time": 1, "end_time": 2})
    assert isinstance(word.start_time, float) and word.start_time == 1.0
    assert isinstance(word.end_time, float) and word.end_time == 2.0


# ---------------------------------------------------------------------------
# Annotation 校验
# ---------------------------------------------------------------------------


def test_annotation_asr_span_none_is_valid():
    data = {**ANNOTATION_DICT, "asr_span": None, "punct_after": ""}
    annotation = Annotation.from_dict(data)
    assert annotation.asr_span is None
    assert annotation.to_dict()["asr_span"] is None


def test_annotation_match_invalid_rejected():
    with pytest.raises(ValueError, match="match"):
        Annotation.from_dict({**ANNOTATION_DICT, "match": "approx"})


def test_annotation_fallback_requires_empty_punct_after():
    with pytest.raises(ValueError, match="fallback"):
        Annotation.from_dict({**ANNOTATION_DICT, "match": "fallback"})
    ok = Annotation.from_dict({**ANNOTATION_DICT, "match": "fallback", "punct_after": ""})
    assert ok.match == "fallback"
    assert ok.punct_after == ""


def test_annotation_unknown_key_rejected():
    with pytest.raises(ValueError, match="未知字段"):
        Annotation.from_dict({**ANNOTATION_DICT, "extra": 1})


# ---------------------------------------------------------------------------
# Edit 校验
# ---------------------------------------------------------------------------


def test_edit_insert_op_rejected():
    with pytest.raises(ValueError, match="insert"):
        Edit.from_dict({**EDIT_DELETE_DICT, "op": "insert"})


def test_edit_op_invalid_rejected():
    with pytest.raises(ValueError, match="op"):
        Edit.from_dict({**EDIT_DELETE_DICT, "op": "patch"})


def test_edit_replace_without_text_rejected():
    data = {k: v for k, v in EDIT_REPLACE_DICT.items() if k != "text"}
    with pytest.raises(ValueError, match="text"):
        Edit.from_dict(data)


def test_edit_replace_blank_text_rejected():
    with pytest.raises(ValueError, match="text"):
        Edit.from_dict({**EDIT_REPLACE_DICT, "text": "   "})


def test_edit_missing_reason_rejected():
    data = {k: v for k, v in EDIT_DELETE_DICT.items() if k != "reason"}
    with pytest.raises(ValueError, match="reason"):
        Edit.from_dict(data)


def test_edit_blank_reason_rejected():
    with pytest.raises(ValueError, match="reason"):
        Edit.from_dict({**EDIT_DELETE_DICT, "reason": "   "})


def test_edit_source_invalid_rejected():
    with pytest.raises(ValueError, match="source"):
        Edit.from_dict({**EDIT_DELETE_DICT, "source": "human"})


def test_edit_span_must_be_two_ints():
    with pytest.raises(ValueError, match="span"):
        Edit.from_dict({**EDIT_DELETE_DICT, "span": [1, 2, 3]})
    with pytest.raises(ValueError, match="span"):
        Edit.from_dict({**EDIT_DELETE_DICT, "span": "42"})


def test_edit_span_booleans_rejected():
    with pytest.raises(ValueError, match="span"):
        Edit.from_dict({**EDIT_DELETE_DICT, "span": [True, True]})


# ---------------------------------------------------------------------------
# 其他类校验
# ---------------------------------------------------------------------------


def test_word_missing_field_rejected():
    data = {k: v for k, v in WORD_DICT.items() if k != "global_end_time"}
    with pytest.raises(ValueError, match="global_end_time"):
        Word.from_dict(data)


def test_word_non_numeric_time_rejected():
    with pytest.raises(ValueError, match="end_time"):
        Word.from_dict({**WORD_DICT, "end_time": "1.25"})


def test_cue_end_before_start_rejected():
    with pytest.raises(ValueError, match="start"):
        Cue.from_dict({**CUE_DICT, "end": 100.0})


def test_cue_bad_word_span_rejected():
    with pytest.raises(ValueError, match="word_span"):
        Cue.from_dict({**CUE_DICT, "word_span": [5, 2]})


def test_term_tier_invalid_rejected():
    with pytest.raises(ValueError, match="tier"):
        Term.from_dict({**TERM_DICT, "tier": "S"})


def test_term_policy_invalid_rejected():
    with pytest.raises(ValueError, match="policy"):
        Term.from_dict({**TERM_DICT, "policy": "auto"})


def test_term_policy_unset_allowed():
    term = Term.from_dict({**TERM_DICT, "policy": ""})
    term.validate()  # "" = 未定（term_pool 中间态，M8 填充）


def test_term_policy_none_rejected():
    with pytest.raises(ValueError, match="policy"):
        Term.from_dict({**TERM_DICT, "policy": None})


def test_term_policy_valid_enums_accepted():
    for policy in ("keep", "translate"):
        Term.from_dict({**TERM_DICT, "policy": policy})


def test_display_unit_atomic_must_be_bool():
    with pytest.raises(ValueError, match="atomic"):
        DisplayUnit.from_dict({**DISPLAY_UNIT_DICT, "atomic": 1})


def test_from_dict_rejects_non_dict():
    with pytest.raises(ValueError):
        Word.from_dict(["today"])
    with pytest.raises(ValueError):
        Edit.from_dict(None)
