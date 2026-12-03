"""T-033 正式验收：数字覆盖“检测告警、不阻断”与 warnings.json 审计。

全部离线：真实 config.yaml + 注入 fixture；写入仅落在 tests/asr/.tmp/。
冻结契约见 docs/tasks/T-033-translation-line-budget-numeric-coverage.md §1–§3。
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from pipeline.config import load_config
from pipeline.schema import Cue
from pipeline.semantic_units import (
    NUMBER_WARNING_TYPES,
    NUMBER_WARNINGS_SCHEMA_VERSION,
    build_semantic_units,
    numeric_occurrences,
    number_warning_record,
    write_number_warnings,
)
from pipeline.translate_validate import validate_semantic_response

TESTS_DIR = Path(__file__).resolve().parent


@pytest.fixture
def case_dir():
    root = TESTS_DIR / ".tmp" / "pytest" / "t033-number-coverage"
    root.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="case-", dir=root))


def _cfg():
    return load_config()


def _glossary():
    return {"course": "verify", "terms": []}


def _cue(en_lines, cid=0):
    words = " ".join(en_lines).split()
    return Cue(cue_id=cid, sentence_id=0, word_span=(0, len(words) - 1),
               start=0.0, end=4.0, en_lines=list(en_lines), zh_lines=[])


def _unit(en="There is a CDA talk and one machine."):
    return build_semantic_units([_cue([en])], _glossary(), _cfg())[0]


def _resp(unit, zh):
    return {"translations": [{"unit_id": unit.unit_id, "zh_text": zh}]}


def _warning(kind, value, sc, tc, seq_s, seq_t, hits, singular=None):
    item = {"type": kind, "value": value, "source_count": sc,
            "translated_count": tc, "source_sequence": seq_s,
            "translated_sequence": seq_t, "hits": hits}
    if singular is not None:
        item["singular_article"] = singular
    return item


# ---------------------------------------------------------------------------
# 软语义：数字不符通过且只出告警
# ---------------------------------------------------------------------------


def test_singular_article_extra_passes_with_exact_one_warning(case_dir):
    """源 ['1','1'] 译 ['1','1','一场']：通过、无重试诱因，仅一条 extra 告警。"""
    unit = _unit("One is a CDA talk that was given once.")
    # 构造源 numbers ['1','1']：one + once
    unit = build_semantic_units(
        [_cue(["One is a CDA talk that was given once."])], _glossary(), _cfg())[0]
    assert [n["value"] for n in unit.numeric_occurrences] == ["1", "1"]
    zh = "一个是我之前实际讲过一次的CDA主题演讲，另一个是一场CDA讲座"
    path = case_dir / "warnings.json"
    ok, violations, mapping = validate_semantic_response(
        unit, _resp(unit, zh), _cfg(), warnings_path=path, attempt=2)
    assert ok and not any(v["level"] == "error" for v in violations)
    assert not any(v["check"] == "number_sequence" for v in violations)
    items = json.loads(path.read_text(encoding="utf-8"))["items"]
    assert len(items) == 1
    item = items[0]
    assert item["type"] == "extra" and item["value"] == "1"
    assert item["source_count"] == 2 and item["translated_count"] == 3
    assert item["hits"] == ["一"] and item["singular_article"] is True
    assert item["source_sequence"] == ["1", "1"]
    assert item["translated_sequence"] == ["1", "1", "1"]
    assert item["attempt"] == 2 and item["unit_id"] == unit.unit_id


def test_missing_extra_count_three_types_coexist_without_swallowing(case_dir):
    """三类可同单元并存；同 v 只出一条（按 missing→extra→count 首个命中）。"""
    unit = build_semantic_units(
        [_cue(["We saw 5 then 5 and 12 items."])], _glossary(), _cfg())[0]
    # 源 5,5,12 → 译 6,12,12：5 missing、6 extra、12 extra
    zh = "我们看到6和12和12个项目"
    ok, violations, mapping = validate_semantic_response(
        unit, _resp(unit, zh), _cfg())
    assert ok and not any(v["level"] == "error" for v in violations)
    types = {w["type"] for w in mapping["number_warnings"]}
    assert "missing" in types and "extra" in types
    # 同值只一条
    values = [(w["type"], w["value"]) for w in mapping["number_warnings"]]
    assert len(values) == len(set(values))


def test_extra_nonweak_numbers_and_no_source_number_are_warnings(case_dir):
    """多出三/一百、无源数字时出现数字均只告警，单元仍通过。"""
    for en, zh in [
        ("There are items.", "有三个项目"),
        ("There are items.", "有一百个项目"),
        ("A personal computer is available.", "有1台个人电脑"),
    ]:
        unit = build_semantic_units([_cue([en])], _glossary(), _cfg())[0]
        ok, violations, mapping = validate_semantic_response(
            unit, _resp(unit, zh), _cfg())
        assert ok and not any(v["level"] == "error" for v in violations), (en, zh, violations)
        assert any(w["type"] == "extra" for w in mapping["number_warnings"]), (en, zh)


def test_out_of_table_classifier_is_still_written_with_singular_false(case_dir):
    """弱量词表外量词：singular_article=false，告警仍写入、不吞掉。"""
    unit = build_semantic_units(
        [_cue(["A personal computer is available."])], _glossary(), _cfg())[0]
    ok, violations, mapping = validate_semantic_response(
        unit, _resp(unit, "有1艘个人电脑"), _cfg())
    assert ok and not any(v["level"] == "error" for v in violations)
    extra = next(w for w in mapping["number_warnings"] if w["type"] == "extra")
    assert extra["singular_article"] is False


def test_extra_digit_creates_no_anchor_and_preserves_demoted_anchors(case_dir):
    """多余项不产生锚、不参与锚序；既有锚与 demoted_anchors 不变。"""
    unit = build_semantic_units(
        [_cue(["We saw 5 then 5 and 12 items."])], _glossary(), _cfg())[0]
    ok, violations, mapping = validate_semantic_response(
        unit, _resp(unit, "我们看到5、5和12和13个项目"), _cfg())
    assert ok and not any(v["level"] == "error" for v in violations)
    number_anchors = [a for a in mapping["anchors"] if a["kind"] == "number"]
    # 源三个数字 5,5,12 全部配对；多出的 13 不产生锚。
    assert [a["value"] for a in number_anchors] == ["5", "5", "12"]
    assert any(w["type"] == "extra" and w["value"] == "13"
               for w in mapping["number_warnings"])


def test_identical_input_replay_is_byte_identical(case_dir):
    """同输入重跑 items 字节一致（generated_at 固定到秒，同秒重放一致）。"""
    unit = build_semantic_units(
        [_cue(["We saw 5 then 5 and 12 items."])], _glossary(), _cfg())[0]
    path_a = case_dir / "a.json"
    path_b = case_dir / "b.json"
    for path in (path_a, path_b):
        validate_semantic_response(
            unit, _resp(unit, "我们看到5、5、5和12个项目"), _cfg(),
            warnings_path=path, attempt=1)
    a = json.loads(path_a.read_text(encoding="utf-8"))
    b = json.loads(path_b.read_text(encoding="utf-8"))
    assert a["items"] == b["items"]
    assert json.dumps(a["items"], ensure_ascii=False, sort_keys=True) == \
        json.dumps(b["items"], ensure_ascii=False, sort_keys=True)


# ---------------------------------------------------------------------------
# warnings.json 结构 / attempt 追加 / 重放替换 / 排序 / 原子落盘 / 失败单元
# ---------------------------------------------------------------------------


def test_warnings_json_schema_fields_and_type_vocabulary(case_dir):
    """固定结构：schema_version/generated_at/unit_id/items；条目字段与三类 type。"""
    path = case_dir / "warnings.json"
    w = _warning("missing", "12", 1, 0, ["12"], [], ["twelve"])
    payload = write_number_warnings(path, "unit_0007", 2, [w])
    assert set(payload) == {"schema_version", "generated_at", "unit_id", "items"}
    assert payload["schema_version"] == NUMBER_WARNINGS_SCHEMA_VERSION == 1
    assert payload["unit_id"] == "unit_0007"
    from datetime import datetime
    datetime.fromisoformat(payload["generated_at"])
    item = payload["items"][0]
    assert set(item) == {"unit_id", "attempt", "type", "value", "source_count",
                         "translated_count", "source_sequence", "translated_sequence", "hits"}
    assert item["type"] in NUMBER_WARNING_TYPES
    assert item["attempt"] == 2
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk == payload


def test_warnings_json_appends_by_attempt_and_sorts_deterministically(case_dir):
    """按 attempt 追加；确定性排序（unit_id, attempt, type rank, value）。"""
    path = case_dir / "warnings.json"
    write_number_warnings(path, "unit_0001", 2, [
        _warning("count", "5", 2, 1, ["5", "5"], ["5"], ["5"]),
        _warning("extra", "9", 0, 1, [], ["9"], ["九"], False),
    ])
    write_number_warnings(path, "unit_0001", 1, [
        _warning("missing", "12", 1, 0, ["12"], [], ["twelve"]),
    ])
    payload = write_number_warnings(path, "unit_0002", 1, [
        _warning("extra", "3", 0, 1, [], ["3"], ["三"], False),
    ])
    keys = [(i["unit_id"], i["attempt"], i["type"], i["value"]) for i in payload["items"]]
    assert keys == [
        ("unit_0001", 1, "missing", "12"),
        ("unit_0001", 2, "extra", "9"),
        ("unit_0001", 2, "count", "5"),
        ("unit_0002", 1, "extra", "3"),
    ]


def test_warnings_json_same_unit_attempt_replay_replaces(case_dir):
    """同 (unit_id, attempt) 重放替换旧条目，不重复累积。"""
    path = case_dir / "warnings.json"
    write_number_warnings(path, "unit_0001", 2, [
        _warning("extra", "1", 2, 3, ["1", "1"], ["1", "1", "1"], ["一"], True),
    ])
    write_number_warnings(path, "unit_0001", 1, [
        _warning("missing", "9", 1, 0, ["9"], [], ["nine"]),
    ])
    payload = write_number_warnings(path, "unit_0001", 2, [
        _warning("extra", "7", 0, 1, [], ["7"], ["七"], False),
    ])
    replay = [i for i in payload["items"] if i["attempt"] == 2]
    assert len(replay) == 1 and replay[0]["value"] == "7"
    assert any(i["attempt"] == 1 and i["type"] == "missing" for i in payload["items"])


def test_warnings_json_atomic_write_via_temp_replace(case_dir, monkeypatch):
    """原子落盘：写 .tmp 后 os.replace；无残留临时文件。"""
    import os as real_os
    from pipeline import semantic_units

    path = case_dir / "warnings.json"
    seen = {}
    original = real_os.replace

    def spy(src, dst, *args, **kwargs):
        seen["src"] = str(src)
        seen["dst"] = str(dst)
        return original(src, dst, *args, **kwargs)

    monkeypatch.setattr(semantic_units.os, "replace", spy)
    write_number_warnings(path, "unit_0001", 1, [
        _warning("extra", "3", 0, 1, [], ["3"], ["三"], False)])
    assert seen["dst"] == str(path)
    assert seen["src"].endswith("warnings.json.tmp")
    assert not any(p.name.endswith(".tmp") for p in case_dir.iterdir())


def test_number_warning_record_shape_helpers(case_dir):
    """number_warning_record 只保留冻结字段，bool 标注强转。"""
    rec = number_warning_record("unit_0001", 3, _warning(
        "extra", "1", 0, 1, [], ["1"], ["一"], True))
    assert rec["unit_id"] == "unit_0001" and rec["attempt"] == 3
    assert rec["singular_article"] is True
    assert set(rec) >= {"type", "value", "source_count", "translated_count",
                        "source_sequence", "translated_sequence", "hits"}


def test_failed_unit_with_number_mismatch_still_writes_warnings(case_dir, monkeypatch):
    """单元最终失败时，上一轮尝试产生的数字告警仍落 warnings.json。

    T-066 后 ``duration<=0``/行宽等版式门全是 warning，翻译段内已无“映射成功后
    仍 error”的门；这里用确定性两跳取证：第 1 轮数字不符 + C 档（宽容带唯一
    一次重试）→ 第 2 轮 A1 占位串（仍是 error）→ 单元重试用尽失败，失败分支
    仍把第 1 轮的数字告警按 attempt 落盘。T-059：失败只进 failures.json。
    """
    import pipeline.ollama_client as oc
    from pipeline import translate
    from pipeline.config import load_config
    from pipeline.schema import Cue
    from pipeline.srt import write_en_srt

    # 源无数字；译文含弱“一”（数字 extra）且落在 C 档（21 字，cap 16/soft 20）。
    en = "There are items here."
    cfg = load_config()
    cfg["llm"]["model"] = "test-model"
    cfg["translate"]["compress_max_retries"] = 1  # 首轮 C 档重试，次轮 A1 失败
    words = en.split()
    cue = Cue(cue_id=0, sentence_id=0, word_span=(0, len(words) - 1),
              start=0.0, end=2.0, en_lines=[en], zh_lines=[])
    refine = case_dir / "refine"
    subtitle = case_dir / "subtitle"
    video_dir = refine / "t033-fail"
    video_dir.mkdir(parents=True)
    subtitle.mkdir(parents=True, exist_ok=True)
    (video_dir / "cues.json").write_text(json.dumps([cue.to_dict()], ensure_ascii=False),
                                         encoding="utf-8")
    write_en_srt([cue], subtitle / "t033-fail.en.srt")
    courses = case_dir / "courses.yaml"
    courses.write_text('courses:\n  verify-course:\n    videos: ["t033-fail"]\n'
                       '    domain: 测试域\n', encoding="utf-8")
    gdir = case_dir / "glossary" / "verify-course"
    gdir.mkdir(parents=True)
    (gdir / "glossary.json").write_text(json.dumps({"course": "verify-course", "terms": []},
                                                   ensure_ascii=False), encoding="utf-8")

    numbered = {"translations": [{"unit_id": "unit_0001",
                                  "zh_text": "这里有一台设备正在处理请求并返回结果数据的"}]}
    placeholder = {"translations": [{"unit_id": "unit_0001", "zh_text": "缺失"}]}
    responses = iter([numbered, placeholder])
    monkeypatch.setattr(oc, "_generate",
                        lambda **kwargs: json.dumps(next(responses), ensure_ascii=False))
    monkeypatch.setattr(oc, "_list_models", lambda base_url: ["test-model"])
    monkeypatch.setattr(oc, "_unload", lambda base_url, model: None)
    metrics = translate.process_video("t033-fail", cfg=cfg, refine_dir=refine,
                                      subtitle_dir=subtitle, courses_path=courses,
                                      glossary_dir=case_dir / "glossary")

    path = video_dir / "translate" / "warnings.json"
    assert path.is_file(), "失败单元也应落数字告警审计"
    items = json.loads(path.read_text(encoding="utf-8"))["items"]
    assert any(i["type"] == "extra" and i["value"] == "1" for i in items)
    assert {i["attempt"] for i in items} == {1}  # 第 1 轮尝试的告警
    # 单元确实失败（A1 占位串仍是 error），失败只进 failures.json、不进缓存。
    audit = json.loads(
        (video_dir / "translate" / "units" / "unit_0001.json").read_text(encoding="utf-8"))
    assert audit["status"] == "failed"
    checks = {(item["check"], item["level"]) for item in audit["violations"]}
    assert ("content_valid", "error") in checks
    assert ("zh_cps_tolerance", "warning") in checks
    failures = json.loads(
        (video_dir / "translate" / "failures.json").read_text(encoding="utf-8"))
    assert failures["status"] == "completed_partial"
    assert [item["unit_id"] for item in failures["units"]] == ["unit_0001"]
    assert metrics["failed_unit_count"] == 1
    assert not (video_dir / "translate" / "translation.json").exists()


def test_numeric_occurrences_keep_multiset_and_dead_gate_is_gone(case_dir):
    """T-051 删除恒空 `validate_numbers`；数字口径只由多重集门/告警承载。

    “不复活死代码”是硬要求：这里同时断言模块不再导出它，避免日后有人把
    空实现加回来当成“数字门已通过”。
    """
    import pipeline.semantic_units as semantic_units

    assert not hasattr(semantic_units, "validate_numbers")
    assert [o["value"] for o in numeric_occurrences("有5、5和12个项目")] == ["5", "5", "12"]
