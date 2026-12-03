"""真实作业全量回放（T-055：显示预算降为记录项后的同口径回放，只读作业）。

取证作业 ``20261201220651-badaedf8`` 当前 **611** 条单元审计
（实测 ``ok`` 454 + ``cached`` 157，0 failed）。T-055 起不再硬编码历史
取证件数/状态分布，一律以 ``units/*.json`` 实际枚举为准；规模偏离
``EXPECTED_UNIT_FILES`` 时以 ``pytest.skip("artifact drift: ...")`` 退出。

T-055 后口径：
- ``zh_line_chars`` / ``line_budget`` / ``zh_line_budget_infeasible`` 一律
  ``level=warning``（D 档另带 ``record_only=True``），全量重校验必须 **0 error**；
  旧的「22 字译文必然报错」白名单（unit_0010/0132/0150）随之作废。
- ``Com.`` 类单元（unit_0157/0159/0173）应 ``ok=True``、0 error、恰 1 条
  ``language_purity`` warning；缓存复用后 ``status`` 只保证 ``in {ok, cached}``。
- ``unit_0156`` 片段级 A1 未回归（边界 [0,12,13,23,25,33]、末片段 ``facebook``）；
  缓存复用后 ``retries`` 不可观测，故不再断言重试次数。
- ``unit_0154`` 仍 C 档（1 条 ``zh_cps_tolerance``、``retry_recommended=True``）；
  ``unit_0049`` 仍 2 条 tier=B、0 error（T-048 v2 未回归）。

本文件覆盖：
1. 审计清点与 ``units/*.json`` 实际枚举一致（状态落在 ok/cached/failed）；
2. ``status in {ok, cached}`` 全部逐个重校验：0 error；
3. 全量重校验：0 error，unit_0157 恰 1 条 language_purity；
4. ``Com.`` 三兄弟（0157 审计 + 0159/0173 重建）放行口径专项；
5. unit_0156 片段级 A1 专项；
6. unit_0154 C 档；unit_0049 2 条 tier=B 回归；
7. 缓存复用：同指纹全量条目按当前契约全部可复用，不实例化模型客户端；
8. ``@pytest.mark.replay`` 611 单元真实翻译阶段回放（真实模型，Lead 手跑）。

只读约定：真实作业目录永不写入；所有临时产物落 tests/asr/.tmp。
作业缺失时 skip，并在 skip 消息写清期望路径与 ``VERIFY_TRANSLATE_JOB``。
"""
from __future__ import annotations

import collections
import json
import os
import shutil
import tempfile
from pathlib import Path

import pytest

from pipeline.config import load_config
from pipeline.schema import Cue
from pipeline.semantic_units import (
    build_semantic_units,
    unit_line_budget,
)
from pipeline.translate_validate import validate_semantic_response

TESTS_DIR = Path(__file__).resolve().parent
TMP_ROOT = TESTS_DIR / ".tmp" / "pytest" / "real-units-replay"
PROJECT_ROOT = TESTS_DIR.parents[1]

# 与 test_translation_cps_budget.py 共用作业根覆盖变量。
DEFAULT_JOB = Path(os.environ.get(
    "VERIFY_TRANSLATE_JOB", r"D:\APP\test1\jobs\20261201220651-badaedf8"))
REQUIRED_FILES = (
    "cues.json",
    "annotations.json",
    "translate/units/unit_0049.json",
)


def _find_refine_dir() -> Path | None:
    root = DEFAULT_JOB / "work" / "asr" / "refine"
    if not root.is_dir():
        return None
    for refine in sorted(root.iterdir()):
        if all((refine / name).is_file() for name in REQUIRED_FILES):
            return refine
    return None


REFINE_DIR = _find_refine_dir()

pytestmark = [
    # T-064：真实产物依赖用例统一打 replay 标记，默认 ``-m "not replay"`` 跳过，
    # 归 Lead 手跑（真实 611 单元回放不计入自动 PASS）。
    pytest.mark.replay,
    pytest.mark.skipif(
        REFINE_DIR is None,
        reason=(
            "real artifacts, Lead-manual：真实回放产物缺失（skip 不等于通过）。期望 "
            f"{DEFAULT_JOB}/work/asr/refine/<refine>/ 下同时存在 "
            f"{', '.join(REQUIRED_FILES)}；请放到默认路径或设置 "
            "VERIFY_TRANSLATE_JOB=<作业根目录> 后重跑。")),
]


# 回放取证常量（T-055 起不再硬编码历史 157/49/107）：
# `EXPECTED_UNIT_FILES` 只是 2026-12-03 实测的作业规模，用于识别"工件漂移"，
# 不是契约常量——实际枚举数不符时用例以 evidential skip 退出，不得伪造通过。
EXPECTED_UNIT_FILES = 611
COM_ONLY_UNIT_IDS = ("unit_0157", "unit_0159", "unit_0173")


def _cfg() -> dict:
    return load_config()


def _load_inputs(refine: Path) -> tuple[list[Cue], list[dict]]:
    cues = [Cue.from_dict(item) for item in json.loads(
        (refine / "cues.json").read_text(encoding="utf-8"))]
    annotations = json.loads(
        (refine / "annotations.json").read_text(encoding="utf-8"))
    return cues, annotations


def _units(refine: Path, cfg: dict) -> list:
    cues, annotations = _load_inputs(refine)
    return build_semantic_units(cues, None, cfg, annotations=annotations)


def _unit_by_id(units: list, unit_id: str):
    return next((unit for unit in units if unit.unit_id == unit_id), None)


def _visible(text: str) -> int:
    return len("".join(text.split()))


def _resp(unit, zh_text: str) -> dict:
    return {"translations": [{"unit_id": unit.unit_id, "zh_text": zh_text}]}


# ---------------------------------------------------------------------------
# 1. 真实单元全量重校验（T-055：预算类全部 warning，0 error）
# ---------------------------------------------------------------------------


def _unit_files(refine: Path) -> list[Path]:
    return sorted((refine / "translate" / "units").glob("unit_*.json"))


def _unit_records(refine: Path) -> list[dict]:
    return [json.loads(path.read_text(encoding="utf-8"))
            for path in _unit_files(refine)]


def _records_or_skip() -> list[dict]:
    """取审计记录；规模与实测不符时以 evidential skip 退出（不得伪造通过）。"""
    records = _unit_records(REFINE_DIR)
    if len(records) != EXPECTED_UNIT_FILES:
        pytest.skip(
            f"artifact drift: {REFINE_DIR / 'translate' / 'units'} 含 "
            f"{len(records)} 条 unit_*.json（实测基线 {EXPECTED_UNIT_FILES}）；"
            "作业被重跑/搬移后需同步 EXPECTED_UNIT_FILES")
    return records


def _units_or_skip(cfg: dict) -> list:
    units = _units(REFINE_DIR, cfg)
    if len(units) != EXPECTED_UNIT_FILES:
        pytest.skip(
            f"artifact drift: 由 cues/annotations 重建出 {len(units)} 个单元"
            f"（实测基线 {EXPECTED_UNIT_FILES}）")
    return units


def _revalidate(unit, data: dict, cfg: dict):
    """用审计里的 parsed.zh_text 逐条重校验；返回 (ok, violations, mapping, errors)。"""
    zh_text = data["parsed"]["translations"][0]["zh_text"]
    ok, violations, mapping = validate_semantic_response(
        unit, _resp(unit, zh_text), cfg)
    errors = [item["check"] for item in violations
              if item.get("level") == "error"]
    return ok, violations, mapping, errors


def test_artifact_census_matches_unit_files():
    """审计清点与 ``units/*.json`` 实际枚举一致（T-055：不再硬编码 157/49/107）。

    只断言"可解释"：状态落在既有集合内、每条都有 unit_id 与 parsed 译文。
    任何多出的状态或空译文都仍是工件问题，不静默忽略。
    """
    records = _records_or_skip()
    census = collections.Counter(data.get("status") for data in records)
    assert set(census) <= {"ok", "cached", "failed"}, dict(census)
    assert sum(census.values()) == len(_unit_files(REFINE_DIR))
    for data in records:
        assert data.get("unit_id"), data
        assert (data.get("parsed") or {}).get("translations"), data.get("unit_id")


def test_all_cached_units_revalidate():
    """``status in {ok, cached}`` 全量重校验：0 error（T-055 行宽降为 warning）。"""
    cfg = _cfg()
    units = _units_or_skip(cfg)
    by_id = {unit.unit_id: unit for unit in units}

    records = [data for data in _records_or_skip()
               if data.get("status") in {"ok", "cached"}]
    assert records, "作业应至少含一条可复用单元"

    broken: dict[str, list[str]] = {}
    for data in records:
        unit_id = data["unit_id"]
        unit = by_id.get(unit_id)
        assert unit is not None, f"{unit_id} 无法按 cues/annotations 重建"
        ok, violations, _, errors = _revalidate(unit, data, cfg)
        if errors or not ok:
            broken[unit_id] = errors or [
                item["check"] for item in violations
                if item.get("level") == "error"]
    # T-055：zh_line_chars/line_budget/zh_line_budget_infeasible 均 warning，
    # 旧 22 字"必重译"白名单作废——全量重校验必须 0 error。
    assert broken == {}, f"重校验仍有 error：{broken}"


def test_all_units_revalidate():
    """全量重校验：0 error；unit_0157 宽容 status∈{ok,cached} 且恰 1 条纯度告警。"""
    cfg = _cfg()
    units = _units_or_skip(cfg)
    by_id = {unit.unit_id: unit for unit in units}
    records = _records_or_skip()

    row_by_id: dict[str, tuple[bool, list]] = {}
    for data in records:
        unit_id = data["unit_id"]
        unit = by_id.get(unit_id)
        assert unit is not None, f"{unit_id} 无法按 cues/annotations 重建"
        ok, violations, _, _ = _revalidate(unit, data, cfg)
        row_by_id[unit_id] = (ok, violations)

    broken = {unit_id: [item["check"] for item in violations
                        if item.get("level") == "error"]
              for unit_id, (ok, violations) in row_by_id.items()
              if not ok or [item for item in violations
                            if item.get("level") == "error"]}
    # T-055：行宽/预算降为 warning，全量答案必须 0 error。
    assert broken == {}, f"全量离线重校验仍有 error：{sorted(broken)}"

    # unit_0156 仍是片段级 A1 放行的取证单元（T-049 不回归）。
    assert "unit_0156" in row_by_id
    assert row_by_id["unit_0156"][0] is True
    # unit_0157（Com.）：status 不写死（缓存复用后可能 cached），恰 1 条纯度告警。
    record_0157 = next(data for data in records
                       if data["unit_id"] == "unit_0157")
    assert record_0157.get("status") in {"ok", "cached"}, record_0157.get("status")
    ok_0157, violations_0157 = row_by_id["unit_0157"]
    assert ok_0157 is True
    purity = [item for item in violations_0157
              if item["check"] == "language_purity"]
    assert len(purity) == 1, violations_0157
    assert purity[0]["level"] == "warning"
    assert [item for item in violations_0157
            if item["check"] == "content_valid"] == []


def test_com_only_units_released_with_language_purity():
    """``Com.`` 三兄弟：ok=True、0 error、恰 1 条 language_purity warning。

    unit_0157 用审计原文（旧口径 status=failed 已被缓存复用覆盖，故只要求
    ``status in {ok, cached}``）；unit_0159/0173 按 cues/annotations 重建，
    用契约行例 ``Com.`` 校验。
    """
    cfg = _cfg()
    units = _units_or_skip(cfg)
    artifact = json.loads(
        (REFINE_DIR / "translate" / "units" / "unit_0157.json")
        .read_text(encoding="utf-8"))
    # 审计原文仍可读；缓存复用后 status 只保证是已发布态。
    assert artifact.get("status") in {"ok", "cached"}, artifact.get("status")
    assert (artifact.get("parsed") or {}).get("translations")
    texts = {"unit_0157": artifact["parsed"]["translations"][0]["zh_text"]}
    texts["unit_0159"] = "Com."
    texts["unit_0173"] = "Com."

    for unit_id in COM_ONLY_UNIT_IDS:
        unit = _unit_by_id(units, unit_id)
        assert unit is not None, f"真实作业缺少 {unit_id}"
        assert unit.en_text.strip() == "Com.", (unit_id, unit.en_text)
        ok, violations, _ = validate_semantic_response(
            unit, _resp(unit, texts[unit_id]), cfg)
        assert ok is True, (unit_id, violations)
        assert [item for item in violations
                if item.get("level") == "error"] == [], (unit_id, violations)
        assert [item for item in violations
                if item["check"] == "content_valid"] == [], (unit_id, violations)
        purity = [item for item in violations
                  if item["check"] == "language_purity"]
        assert len(purity) == 1, (unit_id, violations)
        assert purity[0]["level"] == "warning"
        assert unit_id in purity[0]["reason"] or "源文" in purity[0]["reason"]


def test_unit_0156_fragment_level_ascii_released():
    """unit_0156：status∈{ok,cached}，末片段 facebook、cue336 仅 1 条纯度告警。"""
    cfg = _cfg()
    units = _units_or_skip(cfg)
    unit = _unit_by_id(units, "unit_0156")
    assert unit is not None, "真实作业缺少 unit_0156"
    data = json.loads(
        (REFINE_DIR / "translate" / "units" / "unit_0156.json")
        .read_text(encoding="utf-8"))
    # T-055：缓存复用后 status 可能是 cached；cached 时 retries 不可观测，
    # 故不再断言重试次数（C 档重试语义由构造用例覆盖）。
    assert data.get("status") in {"ok", "cached"}, data.get("status")
    raw = [json.loads(item)["translations"][0]["zh_text"]
           for item in data.get("raw_output") or []]
    zh_text = data["parsed"]["translations"][0]["zh_text"]
    expected = [0, 12, 13, 23, 25, 33]
    for text in raw + [zh_text]:
        ok, violations, mapping = validate_semantic_response(
            unit, _resp(unit, text), cfg)
        assert ok is True, (text, violations)
        spans = [fragment["target_span"] for fragment in mapping["fragments"]]
        boundaries = [spans[0][0]] + [span[1] for span in spans]
        assert boundaries == expected, (text, boundaries)
        assert [item for item in violations
                if item["check"] == "content_valid"] == []
        assert mapping["fragments"][-1]["zh_text"] == "facebook"
        assert mapping["fragments"][-1]["cue_id"] == 336
        assert mapping["applied"][336] == "facebook"
        purity = [item for item in violations
                  if item["check"] == "language_purity"
                  and item.get("cue_id") == 336]
        assert len(purity) == 1, (text, violations)
        assert purity[0]["level"] == "warning"


def test_unit_0154_c_tier_single_retry_preserved():
    """unit_0154：仍 C 档、1 条 C warning（status∈{ok,cached}，retries 不硬断言）。"""
    cfg = _cfg()
    units = _units_or_skip(cfg)
    unit = _unit_by_id(units, "unit_0154")
    assert unit is not None, "真实作业缺少 unit_0154"
    data = json.loads(
        (REFINE_DIR / "translate" / "units" / "unit_0154.json")
        .read_text(encoding="utf-8"))
    # T-055：cached 时重试次数不可观测，只保留档位与告警取证。
    assert data.get("status") in {"ok", "cached"}, data.get("status")

    ok, violations, _, errors = _revalidate(unit, data, cfg)
    assert ok is True, violations
    assert errors == [], errors
    tolerance = [item for item in violations
                 if item["check"] == "zh_cps_tolerance"]
    assert len(tolerance) == 1, violations
    assert tolerance[0]["tier"] == "C"
    assert tolerance[0]["retry_recommended"] is True
    assert tolerance[0]["zh_chars"] > tolerance[0]["soft_cap"]


def test_unit_0049_cps_tolerance_regression():
    """unit_0049：ok、无 error、2 条 zh_cps_tolerance(tier=B)、无行宽不可行。"""
    cfg = _cfg()
    units = _units(REFINE_DIR, cfg)
    unit = _unit_by_id(units, "unit_0049")
    assert unit is not None, "真实作业缺少 unit_0049"
    data = json.loads(
        (REFINE_DIR / "translate" / "units" / "unit_0049.json")
        .read_text(encoding="utf-8"))
    ok, violations, _, errors = _revalidate(unit, data, cfg)
    assert ok is True, violations
    assert errors == [], errors
    tolerance = [item for item in violations
                 if item["check"] == "zh_cps_tolerance"]
    assert len(tolerance) == 2, violations
    assert {item["tier"] for item in tolerance} == {"B"}
    assert {item["cue_id"] for item in tolerance} == {108, 109}
    assert [item for item in violations
            if item["check"] == "zh_line_budget_infeasible"] == []


def test_cache_reuse_all_units_accepts_current_contract(monkeypatch):
    """同指纹全量缓存：全部单元可复用（行宽/预算 warning 不再判 stale）。"""
    from pipeline import translate
    from pipeline.semantic_units import (
        SEMANTIC_SCHEMA_VERSION,
        contract_fingerprint,
    )

    cfg = _cfg()
    units = _units_or_skip(cfg)
    by_id = {unit.unit_id: unit for unit in units}
    records: list[dict] = []
    for data in _records_or_skip():
        unit = by_id[data["unit_id"]]
        records.append({
            **unit.audit_dict(),
            "unit_fingerprint": translate._unit_fingerprint(unit),
            "zh_text": data["parsed"]["translations"][0]["zh_text"],
            "status": "ok",
        })
    assert len(records) == len(_unit_files(REFINE_DIR))
    fingerprint = contract_fingerprint(units, cfg)
    candidate = {
        "schema_version": SEMANTIC_SCHEMA_VERSION,
        "contract_fingerprint": fingerprint,
        "word_span_convention": "half_open",
        "units": records,
    }

    def _bomb(*args, **kwargs):  # 缓存复用路径不应触达模型
        raise AssertionError("缓存复用不得实例化/调用模型客户端")

    monkeypatch.setattr(translate, "OllamaClient", _bomb, raising=False)
    monkeypatch.setattr(translate, "check_ready", _bomb, raising=False)

    cached, invalid = translate._cached_results(candidate, units, fingerprint, cfg)
    # T-055：预算类只记 warning，全部条目按当前契约可复用。
    assert invalid == [], [
        (item.get("unit_id"), item.get("check")) for item in invalid]
    assert len(cached) == len(records)
    assert set(cached) == {record["unit_id"] for record in records}
    assert {result["status"] for result in cached.values()} == {"cached"}


# ---------------------------------------------------------------------------
# 2. unit_0049 可行 20 字译文不被拒
# ---------------------------------------------------------------------------


def test_unit_0049_accepts_20_char_feasible_translation():
    """10/8/8 单元接受 20 字译文：ok=True，片段可见字数 4/8/8，总 20≤26。"""
    cfg = _cfg()
    units = _units(REFINE_DIR, cfg)
    unit = _unit_by_id(units, "unit_0049")
    assert unit is not None, "真实作业缺少 unit_0049"
    budget = unit_line_budget(unit, cfg)
    assert budget["cue_caps"] == [10, 8, 8], budget["cue_caps"]
    assert budget["total_cap"] == 26

    zh_text = "一个服务或YouTube中断，对谷歌不利"
    assert _visible(zh_text) == 20

    ok, violations, mapping = validate_semantic_response(
        unit, _resp(unit, zh_text), cfg)
    assert ok is True, violations
    assert not [item for item in violations if item.get("level") == "error"]

    fragment_visible = [_visible(fragment["zh_text"])
                        for fragment in mapping["fragments"]]
    assert fragment_visible == [4, 8, 8], fragment_visible
    assert sum(fragment_visible) == 20 <= budget["total_cap"]
    # 每片段不超过各自 cue cap。
    for size, cap in zip(fragment_visible, budget["cue_caps"]):
        assert size <= cap


# ---------------------------------------------------------------------------
# 3. 重试 prompt 写清硬失败判据（语义关键词，不锁整句）
# ---------------------------------------------------------------------------


def test_compress_feedback_states_hard_failure_criteria():
    """total_cap=26 的重试 prompt 含硬判据关键词且不同于首轮 prompt。"""
    from pipeline import translate

    cfg = _cfg()
    units = _units(REFINE_DIR, cfg)
    unit = _unit_by_id(units, "unit_0049")
    assert unit is not None, "真实作业缺少 unit_0049"
    budget = unit_line_budget(unit, cfg)
    assert budget["total_cap"] == 26

    violations = [{
        "unit_id": "unit_0049",
        "check": "zh_line_budget_infeasible",
        "reason": "译文 30 字 > 行宽/语速预算合计 26",
        "level": "error",
    }]
    feedback = translate._compress_feedback(unit, violations, None, cfg)

    # 与首轮 prompt 不同，且保留首轮内容作为续写上下文。
    assert feedback != unit.prompt
    assert unit.prompt in feedback

    # 语义关键词：措辞可微调，但必须表达同一硬判据。
    assert ("超一个字" in feedback or "超一字" in feedback or
            "超 1 字" in feedback or "超1字" in feedback), feedback[-400:]
    assert "失败" in feedback
    assert "含中文字符" in feedback, feedback[-400:]
    assert ("紧跟中文" in feedback or ("紧跟" in feedback and "中文" in feedback))
    assert str(budget["total_cap"]) in feedback
    # 硬失败条目自身进入重试 prompt。
    assert "zh_line_budget_infeasible" in feedback
    # 每 cue cap 以 "=" 或 "≤" 形式出现（口径同 unit_line_budget）。
    for cue_id, cap in zip(budget["cue_ids"], budget["cue_caps"]):
        assert (f"{cue_id}={cap}" in feedback
                or f"{cue_id}≤{cap}" in feedback), (cue_id, cap)


# ---------------------------------------------------------------------------
# 4. 611 单元真实翻译阶段回放（真实模型；只跑 translate）
# ---------------------------------------------------------------------------


def _fresh_case() -> Path:
    TMP_ROOT.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="case-", dir=TMP_ROOT))


def _clear_proxy_env(monkeypatch) -> None:
    # 本机 NO_PROXY 含 "[::1]"，httpx 解析会抛 InvalidURL；清空代理直连
    # localhost Ollama（仅影响本测试进程）。
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                 "NO_PROXY", "http_proxy", "https_proxy", "all_proxy",
                 "no_proxy"):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.replay
def test_full_611_translate_replay(monkeypatch):
    """611 单元真实翻译回放：全部 status=ok、无 failure.json、逐单元 validate。

    只翻译，不跑 ASR/TTS/压缩/渲染。真实模型调用耗时较长；产物缺失时上方
    module skip 写明路径。命令：
        server/asr/.venv/Scripts/python.exe -m pytest -q \\
          tests/asr/test_real_units_replay.py::test_full_611_translate_replay
    预期清单：611 个 translate/units/unit_XXXX.json 均为 status=ok，无
    translate/failure.json，且逐单元 validate_semantic_response 通过。
    """
    from pipeline import translate
    from pipeline.srt import write_en_srt

    cfg = _cfg()
    cues, annotations = _load_inputs(REFINE_DIR)
    units = build_semantic_units(cues, None, cfg, annotations=annotations)
    assert len(units) == 611, f"真实作业应构建 611 单元，实际 {len(units)}"

    video = REFINE_DIR.name
    case = _fresh_case()
    refine_root = case / "refine"
    subtitle_root = case / "subtitle"
    video_refine = refine_root / video
    video_refine.mkdir(parents=True)
    subtitle_root.mkdir()
    shutil.copy2(REFINE_DIR / "cues.json", video_refine / "cues.json")
    shutil.copy2(REFINE_DIR / "annotations.json",
                 video_refine / "annotations.json")
    write_en_srt(cues, subtitle_root / f"{video}.en.srt")

    _clear_proxy_env(monkeypatch)

    metrics = translate.process_video(
        video, cfg=cfg, refine_dir=refine_root, subtitle_dir=subtitle_root,
        courses_path=PROJECT_ROOT / "pipeline" / "asr" / "courses.yaml",
        glossary_dir=PROJECT_ROOT / "glossary", unload=False)

    translate_dir = video_refine / "translate"
    assert not (translate_dir / "failure.json").exists(), \
        (translate_dir / "failure.json").read_text(encoding="utf-8")
    assert metrics["units_total"] == 611

    files = sorted((translate_dir / "units").glob("unit_*.json"))
    assert len(files) == 611, f"单元审计文件数 {len(files)} != 611"
    by_id = {unit.unit_id: unit for unit in units}
    bad: list[tuple[str, str]] = []
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        unit_id = data["unit_id"]
        if data.get("status") != "ok":
            bad.append((unit_id, f"status={data.get('status')}"))
            continue
        ok, violations, _ = validate_semantic_response(
            unit=by_id[unit_id], resp=data["parsed"], cfg=cfg)
        if not ok or any(item.get("level") == "error" for item in violations):
            bad.append((unit_id, str([item["check"] for item in violations
                                      if item.get("level") == "error"])))
    assert not bad, f"回放失败单元（unit_id, detail）：{bad}"
