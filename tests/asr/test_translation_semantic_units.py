"""T-027 formal acceptance: whole semantic units and deterministic cue mapping.

Filesystem fixtures stay under tests/asr/.tmp/. No real model or package install.
"""
from __future__ import annotations

import copy
import json
import re
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from pipeline import translate
from pipeline.config import load_config
from pipeline.ollama_client import OllamaError
from pipeline.payload import estimate_tokens
from pipeline.schema import Cue
from pipeline.semantic_units import (
    SEMANTIC_SCHEMA_VERSION,
    TranslationError,
    build_semantic_units,
    build_source_tokens,
    glossary_build_status,
    map_unit_to_cues,
    numeric_occurrences,
    semantic_coverage,
)
from pipeline.srt import write_en_srt
from pipeline.translate_validate import validate_semantic_response

TESTS_DIR = Path(__file__).resolve().parent
VIDEO = "t027-unit"


@pytest.fixture
def case_dir():
    root = TESTS_DIR / ".tmp" / "pytest" / "t027-semantic"
    root.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="case-", dir=root))


def _cfg(**overrides):
    cfg = load_config()
    for dotted, value in overrides.items():
        section, key = dotted.split("__", 1)
        cfg[section][key] = value
    return cfg


def _term(name, zh, policy="translate"):
    return {"term": name, "aliases": [], "type": "term", "source": "verify",
            "tier": "A", "definition": "", "zh": zh, "policy": policy}


def _glossary(*terms):
    return {"course": "verify-course", "terms": list(terms)}


def _cues(groups, *, duration=4.0):
    result, word_index, start = [], 0, 0.0
    for sentence_id, lines_per_cue in enumerate(groups):
        for lines in lines_per_cue:
            words = " ".join(lines).split()
            result.append(Cue(
                cue_id=len(result), sentence_id=sentence_id,
                word_span=(word_index, word_index + len(words) - 1),
                start=start, end=start + duration,
                en_lines=list(lines), zh_lines=[]))
            word_index += len(words)
            start += duration
    return result


def _default_groups():
    return [
        [["When a client sends", "a request to the server"],
         ["the router forwards it", "without dropping packets"]],
        [["Then the client", "receives a response"]],
    ]


def _default_translations():
    return {"unit_0001": "客户端向服务器发送请求路由器转发它而不丢弃数据包",
            "unit_0002": "然后客户端收到响应"}


def _response(unit_id, zh_text):
    return {"translations": [{"unit_id": unit_id, "zh_text": zh_text}]}


def _assert_schema(instance, schema, path="$"):
    """Validate the JSON-Schema keywords used by the frozen response schema."""
    kind = schema.get("type")
    if kind == "object":
        assert isinstance(instance, dict), (path, instance)
        assert set(schema.get("required", ())) <= set(instance), path
        properties = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            assert set(instance) <= set(properties), (path, set(instance) - set(properties))
        for key, value in instance.items():
            if key in properties:
                _assert_schema(value, properties[key], f"{path}.{key}")
    elif kind == "array":
        assert isinstance(instance, list), (path, instance)
        assert len(instance) >= schema.get("minItems", 0), path
        assert len(instance) <= schema.get("maxItems", len(instance)), path
        for index, value in enumerate(instance):
            _assert_schema(value, schema.get("items", {}), f"{path}[{index}]")
    elif kind == "string":
        assert isinstance(instance, str), (path, instance)
        assert len(instance) >= schema.get("minLength", 0), path
        if "pattern" in schema:
            assert re.search(schema["pattern"], instance), (path, instance)
    elif kind is not None:
        raise AssertionError(f"unsupported test schema type: {kind}")


class RecordingClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls, self.call_log, self.retries, self.unloads = 0, [], 0, 0

    def chat_json(self, prompt, schema, *, num_predict=None):
        self.calls += 1
        self.call_log.append({"prompt": prompt, "schema": schema, "num_predict": num_predict})
        if not self.responses:
            raise AssertionError("canned response exhausted")
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        parsed, raw = item if isinstance(item, tuple) else (
            item, json.dumps(item, ensure_ascii=False))
        return parsed, raw

    def unload(self):
        self.unloads += 1


def _make_env(case_dir, groups=None, glossary=None, cfg=None):
    groups, cfg = groups or _default_groups(), cfg or _cfg()
    cues = _cues(groups)
    refine, subtitle = case_dir / "refine", case_dir / "subtitle"
    video_dir = refine / VIDEO
    video_dir.mkdir(parents=True)
    subtitle.mkdir(parents=True, exist_ok=True)
    (video_dir / "cues.json").write_text(
        json.dumps([cue.to_dict() for cue in cues], ensure_ascii=False), encoding="utf-8")
    en_path = subtitle / f"{VIDEO}.en.srt"
    write_en_srt(cues, en_path)
    courses = case_dir / "courses.yaml"
    courses.write_text('courses:\n  verify-course:\n    videos: ["t027-unit"]\n'
                       '    domain: 测试域\n', encoding="utf-8")
    glossary_path = case_dir / "glossary" / "verify-course" / "glossary.json"
    glossary_path.parent.mkdir(parents=True)
    glossary_path.write_text(json.dumps(
        glossary if glossary is not None else _glossary(), ensure_ascii=False), encoding="utf-8")
    return SimpleNamespace(
        root=case_dir, cues=cues, cfg=cfg, refine=refine, subtitle=subtitle,
        en_path=en_path, en_bytes=en_path.read_bytes(), translate_dir=video_dir / "translate",
        bilingual=subtitle / f"{VIDEO}.srt")


def _process(env, client, **kwargs):
    return translate.process_video(
        VIDEO, cfg=env.cfg, refine_dir=env.refine, subtitle_dir=env.subtitle,
        courses_path=env.root / "courses.yaml", glossary_dir=env.root / "glossary",
        client=client, **kwargs)


def _failure(env):
    audit = json.loads((env.translate_dir / "failure.json").read_text(encoding="utf-8"))
    assert audit["status"] == "failed"
    assert audit["error"]["code"] == "translation_failed"
    assert audit["word_span_convention"] == "half_open"
    assert audit["units"] and audit["source_coverage"]["complete"]
    return audit


# 注：旧辅助 ``_assert_no_success_publication``（单元失败绝不发布）随 T-059
# completed_partial 语义删除；「失败不覆盖上一轮 SRT」的原子性取证改由
# ``test_atomic_publish_failure_leaves_no_partial_srt_or_temp``（srt_missing）承担。


def _assert_number_warning(warnings, *, type, value, source_count,
                           translated_count, hits, singular_article=None):
    """T-033：数字不符只出告警；精确核对三类口径与 singular_article 标注。"""
    matches = [w for w in warnings if w["type"] == type and w["value"] == value]
    assert len(matches) == 1, (type, value, warnings)
    item = matches[0]
    assert item["source_count"] == source_count
    assert item["translated_count"] == translated_count
    assert item["hits"] == hits
    if singular_article is None:
        assert "singular_article" not in item
    else:
        assert item["singular_article"] is singular_article


def test_response_schema_exact_unit_contract():
    schema = translate._load_translation_schema()
    _assert_schema(_response("unit_0001", "完整译文"), schema)
    assert schema["properties"]["translations"]["minItems"] == 1
    assert schema["properties"]["translations"]["maxItems"] == 1
    invalid = [
        {"translations": []},
        {"translations": [{"unit_id": "unit_0001", "zh_text": "甲"},
                          {"unit_id": "unit_0002", "zh_text": "乙"}]},
        {"translations": [{"cue_id": 0, "zh": "旧协议"}]},
        {"translations": [{"unit_id": "unit_0001", "zh_text": "甲", "token_spans": [[0, 1]]}]},
        {"translations": [{"unit_id": "unit_1", "zh_text": "甲"}]},
        {"translations": [{"unit_id": "unit_0001", "zh_text": ""}]},
    ]
    for item in invalid:
        with pytest.raises(AssertionError):
            _assert_schema(item, schema)


def test_unit_four_fields_and_full_source_text(case_dir):
    env = _make_env(case_dir)
    units = build_semantic_units(env.cues, _glossary(), env.cfg,
                                 courses_path=env.root / "courses.yaml")
    assert [unit.unit_id for unit in units] == ["unit_0001", "unit_0002"]
    first = units[0].audit_dict()
    assert {"unit_id", "word_span", "source_cue_ids", "en_text"} <= set(first)
    assert first["word_span"] == [0, 16]
    assert first["source_cue_ids"] == [0, 1]
    expected = " ".join(line for cue in env.cues[:2] for line in cue.en_lines)
    assert first["en_text"] == expected
    assert first["payload"]["unit_id"] == "unit_0001"
    assert first["payload"]["en_text"] == expected


def test_token_and_cue_coverage_exact_half_open(case_dir):
    env = _make_env(case_dir)
    tokens, source = build_source_tokens(env.cues)
    units = build_semantic_units(env.cues, _glossary(), env.cfg,
                                 courses_path=env.root / "courses.yaml")
    coverage = semantic_coverage(units, tokens, env.cues)
    assert source["word_span_convention"] == coverage["word_span_convention"] == "half_open"
    assert coverage["unit_spans"] == [[0, 16], [16, 22]]
    assert coverage["covered_token_indices"] == list(range(22))
    assert coverage["source_cue_ids"] == [0, 1, 2]
    assert coverage["continuous"] and coverage["non_overlapping"] and coverage["complete"]
    assert len(coverage["covered_token_indices"]) == len(set(coverage["covered_token_indices"]))
    assert len(coverage["source_cue_ids"]) == len(set(coverage["source_cue_ids"]))


@pytest.mark.parametrize("defect", ["gap", "overlap", "duplicate_cue", "missing_token"])
def test_semantic_coverage_rejects_gap_overlap_duplicate_and_missing(case_dir, defect):
    env = _make_env(case_dir)
    tokens, _ = build_source_tokens(env.cues)
    units = build_semantic_units(env.cues, _glossary(), env.cfg,
                                 courses_path=env.root / "courses.yaml")
    if defect == "gap":
        units[1].word_span = (17, 19)
    elif defect == "overlap":
        units[1].word_span = (15, 19)
    elif defect == "duplicate_cue":
        units[1].source_cue_ids = [1, 2]
    else:
        units[0].tokens.pop()
    with pytest.raises(TranslationError) as caught:
        semantic_coverage(units, tokens, env.cues)
    assert caught.value.code == "translation_failed"
    assert caught.value.violations[0]["check"] == "source_coverage"


@pytest.mark.parametrize("defect", ["overlap", "reversed_span", "empty_cue",
                                    "duplicate_id", "annotation_index",
                                    "display_wider_than_span",
                                    "gap_without_annotations",
                                    "annotations_short"])
def test_source_token_builder_rejects_invalid_alignment(case_dir, defect):
    env = _make_env(case_dir)
    cues, annotations = copy.deepcopy(env.cues), None
    if defect == "overlap":
        cues[1].word_span = (13, 20)  # 与 cue2 的 [16, 21] 重叠
    elif defect == "reversed_span":
        cues[0].word_span = (8, 3)
    elif defect == "empty_cue":
        cues[0].en_lines = []
    elif defect == "duplicate_id":
        cues[1].cue_id = 0
    elif defect == "display_wider_than_span":
        # replace 扩张未在上游重编号：8 个显示词 > cue1 span [9,15] 宽 7。
        cues[1].en_lines = ["a b c d", "e f g h"]
    elif defect == "gap_without_annotations":
        # 存在 delete 间隙（6 词 < 宽 7）却无 annotations：禁止静默回退 lo+offset。
        cues[1].en_lines = ["the router forwards", "without dropping packets"]
    elif defect == "annotations_short":
        # annotations 只到索引 14，不足以覆盖 max(word_span[1])=21。
        annotations = [{"idx": index, "text": f"w{index}", "punct_after": ""}
                       for index in range(15)]
    else:
        tokens, _ = build_source_tokens(cues)
        annotations = [{"idx": index, "text": token["text"]}
                       for index, token in enumerate(tokens)]
        annotations[3]["idx"] = 99
    with pytest.raises(TranslationError):
        build_source_tokens(cues, annotations)


def test_dedup_deleted_word_gap_is_translatable(case_dir):
    """refine 的 dedup delete 使 cue 显示词数少于 word_span 宽度，不得判失败。

    与 CS168 Lecture 18 现场一致：cue 的 word_span 处于原始词索引空间，
    delete 掉的重复词没有显示文本；semantic 层只要求 span 有序不重叠。
    被删词必须落在 span 中部（原始索引 12），否则 lo+offset 快路径也能
    偶然对齐，测试会变成假绿。
    """
    env = _make_env(case_dir)
    # cue[1] span [9, 15]（宽 7），dedup 删除原始词 12（"it"）后只剩 6 个显示词
    env.cues[1].en_lines = ["the router forwards", "without dropping packets"]
    display = [word for cue in env.cues for line in cue.en_lines
               for word in line.split()]
    original = display[:12] + ["it"] + display[12:]
    annotations = [{"idx": index, "text": word, "punct_after": ""}
                   for index, word in enumerate(original)]
    annotations[15]["punct_after"] = "."

    tokens, source = build_source_tokens(env.cues, annotations)
    assert [token["index"] for token in tokens if token["cue_id"] == 1] == [
        9, 10, 11, 13, 14, 15]
    assert 12 not in [token["index"] for token in tokens]
    assert all(token["annotation_match"] for token in tokens)
    # punct 取自存活末词自身的 annotation，而不是显示序号错位后的那个。
    assert [token for token in tokens if token["index"] == 15][0]["punct_after"] == "."
    assert source["span_gaps"] == 1
    assert source["cue_token_counts"]["1"] == 6
    assert source["cue_span_widths"]["1"] == 7

    units = build_semantic_units(env.cues, _glossary(), env.cfg,
                                 annotations=annotations,
                                 courses_path=env.root / "courses.yaml")
    assert units[0].word_span == (0, 16)
    assert [token["index"] for token in units[0].tokens] == (
        list(range(0, 12)) + [13, 14, 15])
    assert [token["index"] for token in units[1].tokens] == list(range(16, 22))
    coverage = semantic_coverage(units, tokens, env.cues)
    assert coverage["complete"] and coverage["continuous"]
    # 间隙发生在单元内部（原始词 12 无显示词），单元级 span 仍首尾相接
    assert coverage["spans_contiguous"] is True and coverage["span_gaps"] == 0
    assert coverage["internal_gap_width"] == 1

    # 端到端：把带间隙的 cues/annotations 落盘，翻译流程仍须产出双语字幕。
    (env.refine / VIDEO / "cues.json").write_text(
        json.dumps([cue.to_dict() for cue in env.cues], ensure_ascii=False),
        encoding="utf-8")
    (env.refine / VIDEO / "annotations.json").write_text(
        json.dumps(annotations, ensure_ascii=False), encoding="utf-8")
    client = RecordingClient([
        _response("unit_0001", _default_translations()["unit_0001"]),
        _response("unit_0002", _default_translations()["unit_0002"])])
    metrics = _process(env, client)
    assert metrics["units_total"] == 2 and metrics["llm_calls"] == 2
    assert env.bilingual.exists()


def test_cross_cue_sentence_is_one_llm_request_and_neighbor_is_not_context(case_dir):
    env = _make_env(case_dir)
    client = RecordingClient([
        _response("unit_0001", _default_translations()["unit_0001"]),
        _response("unit_0002", _default_translations()["unit_0002"])])
    metrics = _process(env, client)
    assert metrics["units_total"] == 2 and metrics["llm_calls"] == 2
    first, second = (call["prompt"] for call in client.call_log)
    expected = " ".join(line for cue in env.cues[:2] for line in cue.en_lines)
    assert first.count('"unit_id": "unit_0001"') == 1
    assert '"source_cue_ids": [0, 1]' in first and expected in first
    assert env.cues[2].en_lines[0] not in first
    assert '"source_cue_ids": [2]' in second
    audit = json.loads((env.translate_dir / "units" / "unit_0001.json").read_text(encoding="utf-8"))
    assert audit["source_cue_ids"] == [0, 1]
    assert audit["mapping"]["source_token_coverage_complete"]
    assert env.bilingual.is_file()


@pytest.mark.parametrize("response", [
    {"translations": []},
    {"translations": [{"unit_id": "unit_0001", "zh_text": "   "}]},
    {"translations": [{"unit_id": "unit_0001", "zh_text": "甲", "alignment": []}]},
    {"translations": [{"cue_id": 0, "zh": "旧协议"}]},
    {"translations": [{"unit_id": "unit_0001", "zh_text": 7}]},
    {"translations": [{"unit_id": "unit_0001", "zh_text": "甲"}], "extra": True},
])
def test_unit_id_exact_match_and_response_shape_hard_gate(case_dir, response):
    env = _make_env(case_dir)
    unit = build_semantic_units(env.cues[:2], _glossary(), env.cfg,
                                courses_path=env.root / "courses.yaml")[0]
    ok, violations, _ = validate_semantic_response(unit, response, env.cfg)
    assert not ok and any(item["level"] == "error" for item in violations)


@pytest.mark.parametrize("response,check", [
    # 错单元号：按本单元解释、只记录
    ({"translations": [{"unit_id": "unit_0002", "zh_text": "错单元号也照译"}]},
     "unit_id_set"),
    # 每单元应恰好一项：取首项、只记录
    ({"translations": [{"unit_id": "unit_0001", "zh_text": "第一项译文"},
                       {"unit_id": "unit_0001", "zh_text": "第二项译文"}]},
     "unit_id_set"),
])
def test_unit_id_form_gate_is_record_only(case_dir, response, check):
    """T-066：``unit_id`` 形式门（精确匹配/每单元一项）降 warning + record_only。

    ok=True、不出 error、不驱动重试；按首项/本单元解释后仍能确定性回映射出片。
    """
    env = _make_env(case_dir)
    unit = build_semantic_units(env.cues[:2], _glossary(), env.cfg,
                                courses_path=env.root / "courses.yaml")[0]
    ok, violations, mapping = validate_semantic_response(unit, response, env.cfg)
    assert ok is True, violations
    assert not any(item["level"] == "error" for item in violations)
    hits = [item for item in violations if item["check"] == check]
    assert hits and all(item["level"] == "warning"
                        and item["record_only"] is True for item in hits)
    assert set(mapping["applied"]) == set(unit.source_cue_ids)


def test_deterministic_number_term_anchor_mapping_is_complete(case_dir):
    cues = _cues([[["At 8 am the router sends"], ["two packets to the BGP peer"]]])
    glossary = _glossary(_term("router", "路由器"), _term("BGP", "BGP", "keep"))
    unit = build_semantic_units(cues, glossary, _cfg(),
                                courses_path=case_dir / "missing-courses.yaml")[0]
    zh = "早上8点路由器发送2个数据包给BGP对端"
    ok, violations, mapping = validate_semantic_response(unit, _response(unit.unit_id, zh), _cfg())
    assert ok, violations
    assert mapping["target_spans"][0][1] == mapping["target_spans"][1][0]
    assert mapping["target_spans"][0][0] == 0
    assert mapping["target_spans"][-1][1] == len(mapping["target_text"])
    assert all(left < right for left, right in mapping["target_spans"])
    assert "".join(item["raw_text"] for item in mapping["fragments"]) == mapping["target_text"]
    assert [item["index"] for item in mapping["source_token_coverage"]] == list(range(unit.word_span[1]))
    assert "8" in mapping["applied"][0]
    assert "2" in mapping["applied"][1] and "BGP" in mapping["applied"][1]
    again = map_unit_to_cues(unit, "  " + zh + "  ")
    assert again["target_text"] == mapping["target_text"]
    assert again["target_spans"] == mapping["target_spans"]
    assert again["fragments"] == mapping["fragments"]


def test_smoke30_cues_6_8_golden_mapping_has_no_swallowed_or_misattached_clause():
    cues = _cues([[
        ["Now, here what I've done is we've made"],
        ["the YouTube server as one single host,"],
        ["and it's not possible."],
    ]])
    unit = build_semantic_units(cues, _glossary(), _cfg())[0]
    zh = "现在我做的就是把 YouTube 服务器设为一个主机，这是不可能的"
    ok, violations, mapping = validate_semantic_response(
        unit, _response(unit.unit_id, zh), _cfg())
    assert ok, violations
    assert mapping["applied"][0] == "现在我做的"
    assert mapping["applied"][1] == "就是把 YouTube 服务器设为一个主机，"
    assert mapping["applied"][2] == "这是不可能的"
    assert "不可能" not in mapping["applied"][1]
    assert "".join(mapping["applied"].values()).replace("\n", "") == zh


def test_unmappable_empty_cue_fragment_is_rejected(case_dir):
    """T-066：无锚点可用的切点只记 ``unmappable`` warning + record_only。

    切点退化为源 cue/token 边界投影，片段仍可出片（旧“unmappable → error”
    已被映射缺陷降级取代）。
    """
    cues = _cues([[["This is source cue alpha"], ["This is source cue beta"]]])
    unit = build_semantic_units(cues, _glossary(), _cfg())[0]
    ok, violations, mapping = validate_semantic_response(
        unit, _response(unit.unit_id, "好"), _cfg())
    assert ok is True, violations
    unmappable = [item for item in violations if item["check"] == "unmappable"]
    assert unmappable
    assert all(item["level"] == "warning" and item["record_only"] is True
               for item in unmappable)
    assert not any(item["level"] == "error" for item in violations)
    assert set(mapping["applied"]) == set(unit.source_cue_ids)
    assert all(str(text).strip() for text in mapping["applied"].values())


@pytest.mark.parametrize("zh,expected", [
    # 源 5,5,12 → 译 5,12：值 5 次数不足
    ("我们看到5和12个项目", [("count", "5", 2, 1)]),
    # 源 5,5,12 → 译 5,5,5,12：值 5 多余
    ("我们看到5、5、5和12个项目", [("extra", "5", 2, 3, False)]),
    # 源 5,5,12 → 译 5,12,12：值 5 次数不足 + 值 12 多余（互不吞并）
    ("我们看到5和12和12个项目", [("count", "5", 2, 1), ("extra", "12", 1, 2, False)]),
    # 源 5,5,12 → 译 6,5,12：值 5 次数不足 + 值 6 多余
    ("我们看到6、5和12个项目", [("count", "5", 2, 1), ("extra", "6", 0, 1, False)]),
    # 源 5,5,12 → 译 5,5,13：值 12 缺失 + 值 13 多余
    ("我们看到5、5和13个项目", [("missing", "12", 1, 0), ("extra", "13", 0, 1, False)]),
])
def test_number_missing_extra_and_count_are_warnings_not_hard_failures(case_dir, zh, expected):
    """T-033：数字门只告警不阻断；多重集三类口径保留为告警判定。"""
    unit = build_semantic_units(_cues([[["We saw 5 then 5 and 12 items."]]]), _glossary(), _cfg())[0]
    warnings_path = case_dir / "warnings.json"
    ok, violations, mapping = validate_semantic_response(
        unit, _response(unit.unit_id, zh), _cfg(), warnings_path=warnings_path)
    assert ok and not any(v["level"] == "error" for v in violations)
    assert not any(v["check"] == "number_sequence" for v in violations)
    warnings = mapping["number_warnings"]
    assert len(warnings) == len(expected)
    for spec in expected:
        kind, value, sc, tc = spec[:4]
        singular = spec[4] if len(spec) > 4 else None
        _assert_number_warning(warnings, type=kind, value=value,
                               source_count=sc, translated_count=tc,
                               hits=[value], singular_article=singular)
    audit = json.loads(warnings_path.read_text(encoding="utf-8"))
    assert audit["schema_version"] == 1 and audit["unit_id"] == unit.unit_id
    # 审计按 type 排序（missing<extra<count），与 mapping 返回序无关。
    rank = {"missing": 0, "extra": 1, "count": 2}
    assert [item["type"] for item in audit["items"]] == sorted(
        (spec[0] for spec in expected), key=lambda k: rank[k])


@pytest.mark.parametrize("source,zh", [
    ("We saw 5 then 5 and 12 items.", "我们看到12、5和5个项目"),
    ("We saw 5 then 5 and 12 items.", "我们看到5、12和5个项目"),
    ("We saw 1 then 2 items.", "我们看到2和1个项目"),
])
def test_number_reorder_is_multiset_equal_and_maps_deterministically(source, zh):
    """T-030：源序 [5,5,12] 与译文 [12,5,5] 多重集相等即通过，不再核对出现顺序。"""
    unit = build_semantic_units(_cues([[[source]]]), _glossary(), _cfg())[0]
    ok, violations, mapping = validate_semantic_response(
        unit, _response(unit.unit_id, zh), _cfg())
    assert ok, violations
    assert mapping["algorithm"] == "ordered_number_term_literal_anchors_v1"
    assert mapping["target_coverage_complete"] and mapping["monotonic"]
    assert "".join(item["raw_text"] for item in mapping["fragments"]) == mapping["target_text"]


def test_repeated_number_anchors_are_assigned_kth_to_kth_monotonically():
    """同值第 k 次源出现配第 k 次目标出现，锚点按目标序单调。"""
    unit = build_semantic_units(
        _cues([[["We saw 5 then 5 and 12 items."]]]), _glossary(), _cfg())[0]
    ok, violations, mapping = validate_semantic_response(
        unit, _response(unit.unit_id, "我们看到5、5和12个项目"), _cfg())
    assert ok, violations
    anchors = [item for item in mapping["anchors"] if item["kind"] == "number"]
    assert [item["value"] for item in anchors] == ["5", "5", "12"]
    assert anchors[0]["target_start"] < anchors[1]["target_start"] < anchors[2]["target_start"]
    assert all(left["target_end"] <= right["target_start"]
               for left, right in zip(anchors, anchors[1:]))
    # 数字锚整组乱序时降级为提示锚，仍确定性映射成功、不判失败。
    ok, violations, mapping = validate_semantic_response(
        unit, _response(unit.unit_id, "我们看到12、5和5个项目"), _cfg())
    assert ok, violations
    assert mapping["demoted_anchors"] and all(
        item["kind"] == "number" for item in mapping["demoted_anchors"])


@pytest.mark.parametrize("text", ["我们一起完成", "一并处理", "一直保持",
                                  "一起、一并、一直都保留"])
def test_qi_yi_bing_zhi_are_not_numeric(text):
    """T-030：固定表达“一起/一并/一直”不计数字，也不引入硬门失败。"""
    assert numeric_occurrences(text) == []
    unit = build_semantic_units(
        _cues([[["This is a complete source sentence."]]]), _glossary(), _cfg())[0]
    ok, violations, _ = validate_semantic_response(unit, _response(unit.unit_id, text), _cfg())
    assert ok, violations


def test_literal_anchor_conflicting_with_term_anchor_is_a_recorded_warning():
    """锚序宽容化：字面锚（HTTP）与术语锚（router→路由器）目标序冲突只记
    ``level="warning"`` + ``record_only``，不重试、不中止，单元照常 ok。"""
    cues = _cues([[["We use HTTP with router today"]]])
    glossary = _glossary(_term("router", "路由器"))
    unit = build_semantic_units(cues, glossary, _cfg())[0]
    # 源序 HTTP(cue 内靠前) → router(靠后)；译文把“路由器”放到 HTTP 之前 → 冲突。
    ok, violations, mapping = validate_semantic_response(
        unit, _response(unit.unit_id, "路由器配合HTTP使用"), _cfg())
    assert ok and not any(item["level"] == "error" for item in violations)
    anchor_warnings = [item for item in violations if item["check"] == "unmappable"]
    assert len(anchor_warnings) == 1
    assert anchor_warnings[0]["level"] == "warning"
    assert anchor_warnings[0]["record_only"] is True
    assert anchor_warnings[0]["reason"] == "目标锚点顺序与源序冲突"
    assert mapping["applied"][0] == "路由器配合HTTP使用"
    # 顺序一致时正常通过且不产生锚序 warning。
    ok, violations, _ = validate_semantic_response(
        unit, _response(unit.unit_id, "使用HTTP配合路由器"), _cfg())
    assert ok and not any(item["check"] == "unmappable" for item in violations)


@pytest.mark.parametrize("source,terms,zh", [
    # 真实现场（作业 unit_0006）：term×term 中文语序重排，术语被移到句前。
    ("addressing in data centers",
     [_term("data center", "数据中心"), _term("addressing", "寻址")],
     "数据中心的寻址"),
    # 同一倒装形态下字面锚（ASCII 专名）被术语挤到后面。
    ("We use HTTP with router today",
     [_term("router", "路由器")],
     "路由器配合HTTP使用"),
])
def test_chinese_inverted_order_records_exactly_one_warning(source, terms, zh):
    """中文倒装（术语前置）不得报错：ok=True 且恰 1 条锚序 warning。"""
    unit = build_semantic_units(
        _cues([[[source]]]), _glossary(*terms), _cfg())[0]
    ok, violations, mapping = validate_semantic_response(
        unit, _response(unit.unit_id, zh), _cfg())
    assert ok, violations
    assert not any(item["level"] == "error" for item in violations)
    warnings = [item for item in violations if item["level"] == "warning"]
    assert len(warnings) == 1
    assert warnings[0]["check"] == "unmappable"
    assert warnings[0]["record_only"] is True
    assert "".join(item["raw_text"] for item in mapping["fragments"]) == zh


def test_anchor_order_warning_drives_no_retry_and_publishes(case_dir):
    """锚序 warning 不在整体重试驱动集合内：首调即成功、retries=0、照常发布。"""
    glossary = _glossary(_term("data center", "数据中心"), _term("addressing", "寻址"))
    env = _make_env(case_dir, [[["addressing in data centers"]]], glossary=glossary)
    response = _response("unit_0001", "数据中心的寻址")
    client = RecordingClient([response, response, response])
    metrics = _process(env, client)
    assert len(client.call_log) == 1
    assert metrics["compress_retry_units"] == 0
    assert env.bilingual.exists() and not (env.translate_dir / "failure.json").exists()
    audit = json.loads(
        (env.translate_dir / "units" / "unit_0001.json").read_text(encoding="utf-8"))
    assert audit["status"] == "ok" and audit["retries"] == 0
    anchor_warnings = [item for item in audit["violations"]
                       if item["check"] == "unmappable"]
    assert len(anchor_warnings) == 1
    assert anchor_warnings[0]["level"] == "warning"
    assert anchor_warnings[0]["record_only"] is True


def test_two_terms_with_same_translation_record_exactly_one_warning():
    """两术语规定同一译文（术语表质量缺陷）→ 同一目标锚归属冲突在单元映射层
    只记恰 1 条 ``level="warning"`` + ``record_only``（降级前是 error 级
    ``锚点冲突或乱序`` 受控失败）；作业不因术语表质量而死，被丢弃的冲突锚
    由源 cue/token 边界投影兜底，映射仍完整、确定、无空片段。"""
    cues = _cues([[["The router is cheap"], ["The gateway is fast"]]])
    glossary = _glossary(_term("router", "路由器"), _term("gateway", "路由器"))
    unit = build_semantic_units(cues, glossary, _cfg())[0]
    # 两术语各自次数一致，但都只命中译文里同一个「路由器」→ 同一目标锚、
    # 不同 cue 归属 → _merge_anchor_targets 归属冲突。
    zh = "路由器很便宜也很快"
    mapping = map_unit_to_cues(unit, zh, cfg=_cfg())
    anchor_warnings = mapping["anchor_warnings"]
    assert len(anchor_warnings) == 1
    assert anchor_warnings[0]["check"] == "unmappable"
    assert anchor_warnings[0]["reason"] == "同一目标锚归属冲突"
    assert anchor_warnings[0]["record_only"] is True
    assert "".join(item["raw_text"] for item in mapping["fragments"]) == zh
    assert all(item["zh_text"] for item in mapping["fragments"]), "无空片段"
    # 整单元校验同口径：ok=True、无 error 级条目（重试/失败驱动集只看 error）。
    ok, violations, checked = validate_semantic_response(
        unit, _response(unit.unit_id, zh), _cfg())
    assert ok and not any(item["level"] == "error" for item in violations)
    conflict = [item for item in violations
                if item.get("reason") == "同一目标锚归属冲突"]
    assert len(conflict) == 1 and conflict[0]["record_only"] is True


def test_number_semantic_formatting_and_word_number_normalization(case_dir):
    for source, zh in (("There were 1,200 packets.", "有1200个数据包"),
                       ("Remember five twenty one.", "记住521")):
        unit = build_semantic_units(_cues([[[source]]]), _glossary(), _cfg())[0]
        ok, violations, _ = validate_semantic_response(unit, _response(unit.unit_id, zh), _cfg())
        assert ok, violations
    assert [item["value"] for item in numeric_occurrences("有一千五百个项目")] == ["1500"]


@pytest.mark.parametrize("source,zh", [
    ("You have your own personal computer.", "你有一台个人电脑"),
    ("This is a complete source sentence.", "这是一个完整句子"),
])
def test_implicit_singular_classifier_is_not_a_numeric_addition(source, zh):
    """No source number: a weak '一+有限量词' may be added without becoming a hard digit."""
    unit = build_semantic_units(_cues([[[source]]]), _glossary(), _cfg())[0]
    weak = numeric_occurrences(zh)
    assert len(weak) == 1 and weak[0]["value"] == "1" and weak[0]["weak"] is True
    ok, violations, _ = validate_semantic_response(
        unit, _response(unit.unit_id, zh), _cfg())
    assert ok, violations


@pytest.mark.parametrize("source,hit", [("There is one machine.", "one"),
                                       ("There is 1 machine.", "1")])
def test_explicit_one_accepts_weak_classifier_but_missing_is_a_warning(source, hit):
    unit = build_semantic_units(_cues([[[source]]]), _glossary(), _cfg())[0]
    ok, violations, _ = validate_semantic_response(
        unit, _response(unit.unit_id, "有一台机器"), _cfg())
    assert ok, violations
    ok, violations, mapping = validate_semantic_response(
        unit, _response(unit.unit_id, "有机器"), _cfg())
    assert ok and not any(v["level"] == "error" for v in violations)
    assert not any(v["check"] == "number_sequence" for v in violations)
    _assert_number_warning(mapping["number_warnings"], type="missing", value="1",
                           source_count=1, translated_count=0, hits=[hit])


def test_weak_classifier_does_not_authorize_numeric_addition():
    unit = build_semantic_units(
        _cues([[["A personal computer is available."]]]), _glossary(), _cfg())[0]
    ok, violations, mapping = validate_semantic_response(
        unit, _response(unit.unit_id, "有1台个人电脑"), _cfg())
    assert ok and not any(v["level"] == "error" for v in violations)
    assert not any(v["check"] == "number_sequence" for v in violations)
    _assert_number_warning(mapping["number_warnings"], type="extra", value="1",
                           source_count=0, translated_count=1, hits=["1"],
                           singular_article=False)


@pytest.mark.parametrize("source,zh,value,hit", [
    ("There are eleven items.", "有11个项目", "11", "eleven"),
    ("There are one hundred items.", "有100个项目", "100", "one hundred"),
])
def test_eleven_and_hundred_remain_strong_numbers(source, zh, value, hit):
    unit = build_semantic_units(_cues([[[source]]]), _glossary(), _cfg())[0]
    target = numeric_occurrences(zh)
    assert [item["value"] for item in target] == [value]
    assert not any(item.get("weak") for item in target)
    ok, violations, _ = validate_semantic_response(
        unit, _response(unit.unit_id, zh), _cfg())
    assert ok, violations
    ok, violations, mapping = validate_semantic_response(
        unit, _response(unit.unit_id, "有项目"), _cfg())
    assert ok and not any(v["level"] == "error" for v in violations)
    assert not any(v["check"] == "number_sequence" for v in violations)
    _assert_number_warning(mapping["number_warnings"], type="missing", value=value,
                           source_count=1, translated_count=0, hits=[hit])


@pytest.mark.parametrize("text", ["一些内容", "一旦完成", "保持同一结构", "另一台设备"])
def test_non_numeric_one_expressions_produce_no_number(text):
    assert numeric_occurrences(text) == []
    unit = build_semantic_units(
        _cues([[["This is a complete source sentence."]]]), _glossary(), _cfg())[0]
    ok, violations, _ = validate_semantic_response(
        unit, _response(unit.unit_id, text), _cfg())
    assert ok, violations


@pytest.mark.parametrize("lines,zh,expected", [
    (["one machine sends", "8 packets at", "2 am"],
     "一台机器在8点发送2个数据包", [("1", 0), ("8", 1), ("2", 2)]),
    (["At 8 am", "the router sends one machine", "and two packets"],
     "早上8点路由器发送一台机器和2个数据包", [("8", 0), ("1", 1), ("2", 2)]),
    (["the router sends 8 packets", "to one BGP peer"],
     "路由器发送8个数据包给一个BGP对端", [("8", 0), ("1", 1)]),
])
def test_weak_singular_before_between_and_after_explicit_numbers_keeps_anchors(
        lines, zh, expected):
    cues = _cues([[[line] for line in lines]])
    unit = build_semantic_units(cues, _glossary(), _cfg())[0]
    ok, violations, mapping = validate_semantic_response(
        unit, _response(unit.unit_id, zh), _cfg())
    assert ok, violations
    anchors = [item for item in mapping["anchors"] if item["kind"] == "number"]
    assert [(item["value"], item["cue_id"]) for item in anchors] == expected
    assert [item["cue_id"] for item in mapping["fragments"]] == list(range(len(lines)))
    assert "".join(item["raw_text"] for item in mapping["fragments"]) == mapping["target_text"]


@pytest.mark.parametrize("zh,expected", [
    # 弱项 1 次数不符（源 1,1,12 → 译 1,1,1,12），命中弱单数 annotation
    ("我们看到一台然后一台和一台和12个项目", [("extra", "1", 2, 3, ["一"], True)]),
    # 弱项改值 1→2（源 1,1,12 → 译 2,1,12）
    ("我们看到两台然后一台和12个项目",
     [("count", "1", 2, 1, ["one"], None), ("extra", "2", 0, 1, ["两"], False)]),
])
def test_weak_singular_still_enforces_value_and_count_as_warnings(case_dir, zh, expected):
    """T-033：弱单数的次数/改值也只告警，三类口径可并存、singular_article 仅信息标注。"""
    unit = build_semantic_units(
        _cues([[["We saw one then one and 12 items."]]]), _glossary(), _cfg())[0]
    ok, violations, mapping = validate_semantic_response(
        unit, _response(unit.unit_id, zh), _cfg())
    assert ok and not any(v["level"] == "error" for v in violations)
    assert not any(v["check"] == "number_sequence" for v in violations)
    assert len(mapping["number_warnings"]) == len(expected)
    for kind, value, sc, tc, hits, singular in expected:
        _assert_number_warning(mapping["number_warnings"], type=kind, value=value,
                               source_count=sc, translated_count=tc,
                               hits=hits, singular_article=singular)


def test_weak_singular_reorder_is_multiset_equal():
    """T-030：弱单数项同为多重集匹配，乱序不再失败。"""
    unit = build_semantic_units(
        _cues([[["We saw one then one and 12 items."]]]), _glossary(), _cfg())[0]
    ok, violations, _ = validate_semantic_response(
        unit, _response(unit.unit_id, "我们看到12然后一台和一台个项目"), _cfg())
    assert ok, violations


@pytest.mark.parametrize("zh,check", [
    ("发送更新", "term_zh"), ("路由器路由器发送BGP更新", "term_zh"),
    ("路由器发送更新", "term_keep"), ("路由器发送BGP BGP更新", "term_keep")])
def test_term_missing_duplicate_and_keep_warn_only(case_dir, zh, check):
    """T-056：术语表可选资源，缺译/次数不一致只 warning + record_only，不失败。

    片段层（violations）与单元层（mapping.term_warnings）任一通道记录即可。
    """
    cues = _cues([[["The router sends BGP updates."]]])
    glossary = _glossary(_term("router", "路由器"), _term("BGP", "BGP", "keep"))
    unit = build_semantic_units(cues, glossary, _cfg())[0]
    ok, violations, mapping = validate_semantic_response(
        unit, _response(unit.unit_id, zh), _cfg())
    matched = [item for item in [*violations, *(mapping.get("term_warnings") or [])]
               if item["check"] == check]
    assert matched, (violations, mapping.get("term_warnings"))
    assert all(item["level"] == "warning" for item in matched), matched
    assert all(item.get("record_only") is True for item in matched), matched
    assert ok and not any(item["level"] == "error" for item in violations), violations


def test_cross_cue_term_is_validated_at_unit_then_deterministically_attributed(case_dir):
    cues = _cues([[["We study congestion"], ["control in this course"]]])
    glossary = _glossary(_term("congestion control", "拥塞控制"))
    unit = build_semantic_units(cues, glossary, _cfg())[0]
    assert unit.term_occurrences[0]["cue_ids"] == [0, 1]
    assert unit.term_occurrences[0]["cue_id"] == 0
    ok, violations, mapping = validate_semantic_response(
        unit, _response(unit.unit_id, "拥塞控制很重要"), _cfg())
    assert ok, violations
    assert "拥塞控制" in mapping["applied"][0]
    assert "".join(mapping["applied"].values()).replace("\n", "") == "拥塞控制很重要"


def test_unknown_and_conflicting_term_policies_tolerated_not_raised(case_dir):
    """T-056（D）：坏术语表不再在 LLM 前抛错，只跳过术语门并记 invalid 审计。"""
    cues = _cues([[["The router sends updates."]]])
    for glossary in (
            _glossary(_term("router", "路由器", "unknown")),   # 未知 policy
            _glossary(_term("router", "路由器"), _term("router", "路由设备"))):
        unit = build_semantic_units(cues, glossary, _cfg())[0]  # 不抛错
        assert unit.terms == [] and unit.term_occurrences == []
        assert glossary_build_status() == "invalid"


def test_overlapping_term_hits_resolve_to_warning_not_raise(case_dir):
    """T-056（B）：嵌套/same-span 命中冲突消解为 term_conflict warning，不抛错。"""
    cues = _cues([[["The forwarding table grows."]]])
    glossary = _glossary(_term("forwarding", "转发"),
                         _term("forwarding table", "转发表"))
    unit = build_semantic_units(cues, glossary, _cfg())[0]  # 不抛错
    assert [item["term"] for item in unit.terms] == ["forwarding table"]  # 保留最长
    assert len(unit.term_warnings) == 1
    warning = unit.term_warnings[0]
    assert warning["check"] == "term_conflict" and warning["level"] == "warning"
    assert warning["record_only"] is True


def test_long_sentence_is_not_split_for_cue_word_or_token_budget(case_dir):
    lines = [f"This is continuing clause number {index} with many important words"
             for index in range(4)]
    cfg = _cfg(translate__block_max_cues=1, translate__block_max_words=5,
               llm__max_prompt_tokens=1)
    cues = _cues([[[line] for line in lines]])
    units = build_semantic_units(cues, _glossary(), cfg)
    assert len(units) == 1 and units[0].source_cue_ids == [0, 1, 2, 3]
    assert units[0].word_span == (0, units[0].word_span[1])
    assert all(line in units[0].en_text for line in lines)


def test_long_sentence_prompt_budget_failure_never_calls_or_splits(case_dir):
    """T-066：prompt 预算超限降级（warning+record_only）——不调用、不拆、不失败。

    单元必须保持完整（不因预算拆 cue/拆单元），降级单元落 en_text 占位照常出片；
    不进 ``failures.json``、不计 ``failed_unit_count``、不触发 systemic。
    """
    lines = [f"This is clause {index} and it must remain in the same complete unit"
             for index in range(4)]
    env = _make_env(case_dir, [[[line] for line in lines]], cfg=_cfg(llm__max_prompt_tokens=1))
    client = RecordingClient([])
    metrics = _process(env, client)
    assert client.call_log == []
    assert metrics["degraded_unit_count"] == 1 and metrics["failed_unit_count"] == 0
    assert not (env.translate_dir / "failures.json").exists()
    assert env.bilingual.is_file()
    degraded = json.loads(
        (env.translate_dir / "degraded.json").read_text(encoding="utf-8"))
    assert degraded["status"] == "degraded" and degraded["degraded_unit_count"] == 1
    assert degraded["units"][0]["unit_id"] == "unit_0001"
    assert degraded["units"][0]["fallback_text"] == " ".join(lines)
    audit = json.loads(
        (env.translate_dir / "units" / "unit_0001.json").read_text(encoding="utf-8"))
    assert audit["status"] == "degraded"
    assert {item["check"] for item in audit["violations"]} == {"prompt_budget"}
    assert all(item["level"] == "warning" and item["record_only"] is True
               for item in audit["violations"])
    # 不拆单元：单元清单仍是 1 个 4-cue 完整单元。
    units_json = json.loads(
        (env.translate_dir / "units.json").read_text(encoding="utf-8"))
    assert len(units_json["units"]) == 1
    assert units_json["units"][0]["source_cue_ids"] == [0, 1, 2, 3]


def test_output_token_budget_failure_retries_whole_unit_without_cache(case_dir):
    """T-066：输出预算超限同属降级门 —— 不再整单元重试，首轮即跳过并出片。

    旧“重试 3 次后整作业失败”语义已被取代；保留的不变量：只调 1 次、
    ``num_predict`` 透传配置值、不进缓存/failures.json、不触发 systemic。
    """
    env = _make_env(case_dir, [[["One complete source sentence"]]],
                    cfg=_cfg(llm__num_predict_translate=1))
    response = _response("unit_0001", _default_translations()["unit_0001"])
    client = RecordingClient([response, response, response])
    metrics = _process(env, client)
    assert len(client.call_log) == 1
    assert all(call["num_predict"] == 1 for call in client.call_log)
    assert estimate_tokens(json.dumps(response, ensure_ascii=False)) > 1
    audit = json.loads(
        (env.translate_dir / "units" / "unit_0001.json").read_text(encoding="utf-8"))
    assert audit["status"] == "degraded"
    assert {item["check"] for item in audit["violations"]} == {"output_budget"}
    assert all(item["level"] == "warning" and item["record_only"] is True
               for item in audit["violations"])
    assert not (env.translate_dir / "failures.json").exists()
    assert not (env.translate_dir / "translation.json").exists()
    assert metrics["degraded_unit_count"] == 1 and metrics["failed_unit_count"] == 0
    assert env.bilingual.is_file()
    assert env.bilingual.read_text(encoding="utf-8").count(
        "One complete source sentence") == 2  # 英文行 + en_text 占位中文行


def test_subtitle_line_char_budget_failure_does_not_publish(case_dir):
    """T-055：行宽越界只记 warning，单元照常发布（不失败、无 failure.json）。"""
    env = _make_env(case_dir, [[["A short English cue", "with paired source lines"]]])
    response = _response("unit_0001", "字" * 30)
    client = RecordingClient([response, response, response])
    metrics = _process(env, client)
    assert len(client.call_log) == 1  # 预算告警不触发重试
    assert env.bilingual.exists()
    assert not (env.translate_dir / "failure.json").exists()
    audit = json.loads(
        (env.translate_dir / "units" / "unit_0001.json").read_text(encoding="utf-8"))
    assert audit["status"] == "ok"
    line_width = [item for item in audit["violations"]
                  if item["check"] == "zh_line_chars"]
    assert line_width
    assert all(item["level"] == "warning" for item in line_width)
    assert metrics["units_cached"] == 0 and metrics["invalid_cues"] == 0


def test_subtitle_cps_tolerance_tier_c_retries_once_and_publishes(case_dir):
    """C 档（超 soft_cap）：只重试 1 次，重试后仍越界照常发布并保留 C warning。"""
    env = _make_env(case_dir, [[["A short English cue"]]], cfg=_cfg(split__zh_cps_max=1.0))
    response = _response("unit_0001", "这是超过语速预算的译文")
    client = RecordingClient([response, response, response])
    metrics = _process(env, client)
    assert len(client.call_log) == 2  # 首调 + 宽容带唯一一次重试
    assert metrics["tolerance_retry_units"] == 1
    assert metrics["tolerance_warn_cues"] == 1
    assert env.bilingual.exists()
    assert env.en_path.read_bytes() == env.en_bytes
    audit = json.loads((env.translate_dir / "units" / "unit_0001.json").read_text(encoding="utf-8"))
    assert audit["status"] == "ok"
    assert audit["retries"] == 1
    assert audit["tolerance_retries"] == 1
    tolerance = [item for item in audit["violations"]
                 if item["check"] == "zh_cps_tolerance"]
    assert len(tolerance) == 1
    assert tolerance[0]["tier"] == "C"
    assert tolerance[0]["retry_recommended"] is True


def test_missing_translation_has_no_per_cue_recovery_call(case_dir, capsys):
    """缺译仍重试整单元（无逐 cue 救援）；重试用尽只隔离该单元并出片。

    T-059：不再整作业失败——落 ``failures.json``、中文行落 en_text 占位、
    stdout 末行 ``translation_partial: failed=1``。
    """
    env = _make_env(case_dir, [[["This is the first source cue"],
                                ["This is the second source cue"]]])
    client = RecordingClient([{"translations": []}] * 3)
    metrics = _process(env, client)
    assert len(client.call_log) == 3
    expected = "This is the first source cue This is the second source cue"
    for call in client.call_log:
        assert expected in call["prompt"]
        assert '"source_cue_ids": [0, 1]' in call["prompt"]
        assert '"unit_id": "unit_0001"' in call["prompt"]
    audit = json.loads((env.translate_dir / "units" / "unit_0001.json").read_text(encoding="utf-8"))
    assert audit["retries"] == 2 and audit["status"] == "failed"
    assert any(item["check"] == "unit_id_set" for item in audit["violations"])
    failures = json.loads(
        (env.translate_dir / "failures.json").read_text(encoding="utf-8"))
    assert failures["status"] == "completed_partial" and failures["failed_unit_count"] == 1
    assert failures["units"][0]["unit_id"] == "unit_0001"
    assert failures["units"][0]["fallback_text"] == expected
    assert metrics["failed_unit_count"] == 1
    assert env.bilingual.is_file()
    last_line = capsys.readouterr().out.rstrip().splitlines()[-1]
    assert last_line.startswith("translation_partial: failed=1; failures=")


def test_retry_resends_same_complete_unit_then_succeeds(case_dir):
    """整体重试重发同一完整单元（缺译驱动），第 2 次成功即出片。

    T-066：错 unit_id 已降 ``record_only`` warning 不再驱动重试，故重试
    由仍是 error 的缺译取证。
    """
    env = _make_env(case_dir, cfg=_cfg(translate__compress_max_retries=1))
    client = RecordingClient([
        {"translations": []},
        _response("unit_0001", _default_translations()["unit_0001"]),
        _response("unit_0002", _default_translations()["unit_0002"])])
    metrics = _process(env, client)
    assert metrics["llm_calls"] == 3 and metrics["compress_retry_units"] == 1
    first, retry = client.call_log[:2]
    expected = " ".join(line for cue in env.cues[:2] for line in cue.en_lines)
    assert expected in first["prompt"] and expected in retry["prompt"]
    assert '"source_cue_ids": [0, 1]' in retry["prompt"] and "unit_id_set" in retry["prompt"]
    audit = json.loads((env.translate_dir / "units" / "unit_0001.json").read_text(encoding="utf-8"))
    assert audit["retries"] == 1 and len(audit["raw_output"]) == 2
    assert metrics["failed_unit_count"] == 0


def test_retry_limit_never_exceeded_for_same_unit(case_dir):
    """同一单元至多首调 + ``compress_max_retries`` 次重试；用尽后只隔离该单元。"""
    env = _make_env(case_dir, [[["One complete source sentence"]]],
                    cfg=_cfg(translate__compress_max_retries=2))
    client = RecordingClient([{"translations": []}] * 3)
    metrics = _process(env, client)
    assert len(client.call_log) == 3
    assert all('"unit_id": "unit_0001"' in call["prompt"] for call in client.call_log)
    audit = json.loads((env.translate_dir / "units" / "unit_0001.json").read_text(encoding="utf-8"))
    assert audit["retries"] == 2 and len(audit["raw_output"]) == 3
    assert audit["status"] == "failed"
    assert metrics["failed_unit_count"] == 1
    assert not (env.translate_dir / "translation.json").exists()
    assert not (env.translate_dir / "degraded.json").exists()


def test_truncated_response_is_audited_and_retry_limited(case_dir):
    """单元级 llm_error（截断）重试用尽 → failures.json 隔离，raw_output 全留痕。"""
    env = _make_env(case_dir, [[["One complete source sentence"]]],
                    cfg=_cfg(translate__compress_max_retries=1))
    errors = []
    for _ in range(2):
        error = OllamaError("truncated structured response")
        error.raw_output = '{"translations":[{"unit_id":"unit_0001","zh_text":'
        errors.append(error)
    client = RecordingClient(errors)
    metrics = _process(env, client)
    assert len(client.call_log) == 2
    audit = json.loads((env.translate_dir / "units" / "unit_0001.json").read_text(encoding="utf-8"))
    assert audit["raw_output"] == [error.raw_output for error in errors]
    assert audit["status"] == "failed"
    failures = json.loads(
        (env.translate_dir / "failures.json").read_text(encoding="utf-8"))
    assert {item["check"] for item in failures["units"][0]["violations"]} == {"llm_error"}
    assert metrics["failed_unit_count"] == 1


def test_later_unit_failure_keeps_partial_cache_but_never_publishes(case_dir):
    """T-052 A4 + T-059：失败前已过单元必须落盘，失败单元只占位出片。

    旧“绝不发布半成品”的整作业失败语义已被 completed_partial 取代：缓存只收
    ``ok`` 单元，双语 SRT 用失败单元 ``en_text`` 占位发布，en.srt 不被改写。
    """
    env = _make_env(case_dir)
    client = RecordingClient([
        _response("unit_0001", _default_translations()["unit_0001"])]
        + [{"translations": []}] * 3)
    metrics = _process(env, client)
    first = json.loads((env.translate_dir / "units" / "unit_0001.json").read_text(encoding="utf-8"))
    second = json.loads((env.translate_dir / "units" / "unit_0002.json").read_text(encoding="utf-8"))
    assert first["status"] == "ok" and second["status"] == "failed"
    assert metrics["failed_unit_count"] == 1
    assert not (env.translate_dir / "failure.json").exists()
    # A4：只有 ok 单元进缓存，失败单元绝不入缓存。
    cache = json.loads(
        (env.translate_dir / "translation.json").read_text(encoding="utf-8"))
    assert [item["unit_id"] for item in cache["units"]] == ["unit_0001"]
    assert cache["failed_unit_count"] == 1
    assert cache["schema_version"] == SEMANTIC_SCHEMA_VERSION
    failures = json.loads(
        (env.translate_dir / "failures.json").read_text(encoding="utf-8"))
    assert failures["status"] == "completed_partial"
    assert [item["unit_id"] for item in failures["units"]] == ["unit_0002"]
    # 出片面：失败单元中文行落 en_text 占位，成功单元照常中文，en.srt 未改写。
    text = env.bilingual.read_text(encoding="utf-8")
    assert text.count("Then the client") == 2  # 英文行 + 占位中文行
    assert "Then the client receives a response" in text
    assert "客户端" in text
    assert env.en_path.read_bytes() == env.en_bytes


def test_failure_preserves_previous_bilingual_bytes_and_english_source(case_dir):
    """T-059：单单元失败的 completed_partial 照常发布，覆盖上一轮双语 SRT。

    旧断言“单元失败绝不发布、保留上一轮字节”随整作业失败粒度一起被取代；
    “失败不覆盖上一轮 SRT”的原子性取证改由 ``test_atomic_publish_failure_
    leaves_no_partial_srt_or_temp``（srt_missing 硬门）承担。
    """
    env = _make_env(case_dir, [[["One complete source sentence"]]])
    previous = b"previous validated bilingual srt\n"
    env.bilingual.write_bytes(previous)
    client = RecordingClient([{"translations": []}] * 3)
    metrics = _process(env, client)
    assert metrics["failed_unit_count"] == 1
    assert env.bilingual.read_bytes() != previous
    assert "One complete source sentence" in env.bilingual.read_text(encoding="utf-8")
    assert env.en_path.read_bytes() == env.en_bytes
    assert not list(env.subtitle.glob("*.translate.tmp"))
    assert not (env.translate_dir / "translation.json").exists()  # 无 ok 单元即无缓存
    assert (env.translate_dir / "failures.json").is_file()


def test_legacy_cue_cache_is_not_silently_reused(case_dir):
    env = _make_env(case_dir)
    env.translate_dir.mkdir(parents=True)
    (env.translate_dir / "translation.json").write_text(json.dumps(
        {"translations": [{"cue_id": 0, "zh": "旧缓存"}]}), encoding="utf-8")
    client = RecordingClient([
        _response("unit_0001", _default_translations()["unit_0001"]),
        _response("unit_0002", _default_translations()["unit_0002"])])
    metrics = _process(env, client)
    assert metrics["llm_calls"] == 2 and metrics["units_cached"] == 0
    assert metrics["cache_status"] == "legacy_or_incompatible"
    cache = json.loads((env.translate_dir / "translation.json").read_text(encoding="utf-8"))
    assert cache["schema_version"] == SEMANTIC_SCHEMA_VERSION
    assert [item["unit_id"] for item in cache["units"]] == ["unit_0001", "unit_0002"]


def test_semantic_cache_is_revalidated_and_empty_entry_not_reused(case_dir):
    env = _make_env(case_dir)
    responses = [_response("unit_0001", _default_translations()["unit_0001"]),
                 _response("unit_0002", _default_translations()["unit_0002"])]
    _process(env, RecordingClient(responses))
    cache_path = env.translate_dir / "translation.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8"))
    cache["units"][0]["zh_text"] = ""
    cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    client = RecordingClient([_response("unit_0001", _default_translations()["unit_0001"])])
    metrics = _process(env, client)
    assert metrics["llm_calls"] == 1 and metrics["units_cached"] == 1
    rejected = json.loads((env.translate_dir / "cache_revalidation.json").read_text(encoding="utf-8"))
    assert rejected["status"] == "rejected"
    assert any(item["check"] == "cache_empty" for item in rejected["items"])


def test_valid_semantic_cache_reuses_zero_llm_calls(case_dir):
    env = _make_env(case_dir)
    responses = [_response("unit_0001", _default_translations()["unit_0001"]),
                 _response("unit_0002", _default_translations()["unit_0002"])]
    _process(env, RecordingClient(responses))
    metrics = _process(env, RecordingClient([]))
    assert metrics["llm_calls"] == 0 and metrics["units_cached"] == 2


def test_atomic_publish_failure_leaves_no_partial_srt_or_temp(case_dir, monkeypatch):
    env = _make_env(case_dir, [[["One complete source sentence"]]])
    previous = b"previous validated bilingual srt\n"
    env.bilingual.write_bytes(previous)

    # T-055：行宽/行数不再能触发失败；改用真正的硬门（srt_missing）取证原子性。
    def broken_writer(cues, applied, path, *, cfg=None):
        Path(path).write_text("partial candidate", encoding="utf-8")
        return {"missing": 1, "zh_merged_over_budget": 0}

    monkeypatch.setattr(translate, "write_bilingual_srt", broken_writer)
    client = RecordingClient([_response("unit_0001", "一个完整句子")])
    with pytest.raises(TranslationError) as caught:
        _process(env, client)
    assert any(item["check"] == "srt_missing" for item in caught.value.violations)
    assert env.bilingual.read_bytes() == previous
    assert not list(env.subtitle.glob("*.translate.tmp"))
    assert _failure(env)["bilingual_published"] is False
