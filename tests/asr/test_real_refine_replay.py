"""真实 refine 产物只读回放：CS168 Lecture 18 的 36 条 dedup delete 现场。

只读打开 cues.json / annotations.json，不写任何文件；产物缺失时 skip。
可用 VERIFY_REFINE_DIR 覆盖目录。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from pipeline.schema import Cue
from pipeline.semantic_units import (
    build_semantic_units,
    build_source_tokens,
    semantic_coverage,
)

DEFAULT_REFINE_DIR = Path(
    r"D:\APP\test1\jobs\20261201200647-eeac808b\work\asr\refine"
    r"\CS168_SU25_Lecture_18_-_Datacenters_1_Datacenter")
REFINE_DIR = Path(os.environ.get("VERIFY_REFINE_DIR", DEFAULT_REFINE_DIR))
CUES_PATH = REFINE_DIR / "cues.json"
ANNOTATIONS_PATH = REFINE_DIR / "annotations.json"

pytestmark = [
    # T-064：真实产物依赖用例统一打 replay 标记，默认 ``-m "not replay"`` 跳过，
    # 归 Lead 手跑。
    pytest.mark.replay,
    pytest.mark.skipif(
        not (CUES_PATH.is_file() and ANNOTATIONS_PATH.is_file()),
        reason="real artifacts, Lead-manual：真实 refine 产物不可用（只读回放跳过）"),
]


def _load():
    cues = [Cue(**item) for item in json.loads(CUES_PATH.read_text(encoding="utf-8"))]
    annotations = json.loads(ANNOTATIONS_PATH.read_text(encoding="utf-8"))
    return cues, annotations


def test_source_tokens_skip_deleted_words_only():
    cues, annotations = _load()
    assert len(cues) == 1234 and len(annotations) == 10332
    tokens, source = build_source_tokens(cues, annotations)
    assert len(tokens) == 10296                      # 10332 - 36 个 delete
    assert [token["index"] for token in tokens if token["cue_id"] == 12] == [
        79] + list(range(81, 92))
    assert sum(1 for token in tokens if not token["annotation_match"]) == 0
    assert source["span_gaps"] == 36
    assert source["cue_span_widths"]["12"] == 13
    assert source["cue_token_counts"]["12"] == 12


def test_semantic_units_and_coverage_report_internal_gaps():
    cues, annotations = _load()
    tokens, _ = build_source_tokens(cues, annotations)
    units = build_semantic_units(cues, None, None, annotations=annotations)
    assert len(units) == 611
    unit = units[8]
    assert unit.unit_id == "unit_0009" and 12 in unit.source_cue_ids
    assert unit.word_span == (47, 92) and len(unit.tokens) == 44
    # 44 个 token 跳过被删的原始词 80，不重排、不压缩。
    assert [token["index"] for token in unit.tokens] == (
        list(range(47, 80)) + list(range(81, 92)))
    coverage = semantic_coverage(units, tokens, cues)
    assert coverage["complete"] is True
    assert coverage["continuous"] is True
    assert coverage["spans_contiguous"] is True
    assert coverage["span_gaps"] == 0
    assert coverage["internal_gap_width"] == 36
