"""T-064：翻译单元失败粒度（T-059）+ 门降级（T-066）验收，全部离线。

冻结口径（docs/tasks/T-064.md、SPEC §6、DESIGN §5.19）：

* 单元重试用尽只写 ``translate/failures.json`` 并继续，不再整作业失败；
* systemic 阈值 **K=5 连续** 或 **失败数 ≥5 且失败率 >30%** → ``translation_systemic``，
  判定在每条失败落盘后立即求值，任一单元成功（含 cached）后连续计数清零；
* 未达阈值 → ``completed_partial``：失败单元中文行落 ``en_text`` 占位出片，
  stdout 末行 ``translation_partial: failed=<N>; failures=<绝对路径>``；
* ``output_budget``/``prompt_budget`` 等预算门降级（warning + record_only）
  不进 failures.json、不触发 systemic（T-066）；
* 非单元级失败（``srt_missing``/``llm_error`` 前置/R3 哈希/最终覆盖）仍整作业
  ``translation_failed``；
* 回归红线：``pipeline/`` 与本目录都不得复活「术语源区间冲突」硬抛断言。

全部假客户端，不连网、不连 ollama；临时目录只在 tests/asr/.tmp/ 下创建。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

import pipeline.ollama_client as oc
from pipeline import translate
from pipeline.semantic_units import (
    SEMANTIC_SCHEMA_VERSION,
    TranslationError,
    build_semantic_units,
)
from test_translation_semantic_units import (
    VIDEO,
    RecordingClient,
    _cfg,
    _cues,
    _glossary,
    _make_env,
    _process,
    _response,
    _term,
    case_dir,  # noqa: F401 - re-register the shared temp-dir fixture here
)

TESTS_DIR = Path(__file__).resolve().parent
PIPELINE_DIR = Path(translate.__file__).resolve().parents[1]  # pipeline/asr/pipeline
SOURCE = "The server forwards packets to the client"
ZH = "服务器把数据包转发给客户端"


def _unit_id(number: int) -> str:
    return f"unit_{number:04d}"


def _env(case_dir, total: int, **overrides):
    """``total`` 个单 cue 单元（compress_max_retries=0 → 每单元恰好 1 次调用）。"""
    groups = [[[SOURCE]] for _ in range(total)]
    overrides.setdefault("translate__compress_max_retries", 0)
    return _make_env(case_dir, groups, cfg=_cfg(**overrides))


def _responses(total: int, failed) -> list[dict]:
    failed = set(failed)
    return [{"translations": []} if number in failed else _response(_unit_id(number), ZH)
            for number in range(1, total + 1)]


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 1. systemic 阈值（冻结：K=5 连续 / 失败数≥5 且失败率>30%，两种条件逐条参数化）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("total,failed,trigger_failed,why", [
    (13, [1, 2, 3, 4], None, "4/13 = 30.8% > 30%，但失败数 4 < 5"),
    (13, [1, 2, 3, 4, 5], 5, "5/13 = 38.5%，双条件同时成立"),
    (17, [1, 2, 3, 4], None, "4/17 = 23.5%，失败数 4 < 5"),
    (20, [1, 2, 3, 4, 5], 5, "K=5 连续（5/20 = 25% 不满足失败率）"),
    (15, [1, 3, 5, 7, 9], 5, "5/15 = 33.3% 只靠失败率（连续仅 1）"),
    (17, [1, 3, 5, 7, 9], None, "5/17 = 29.4% <= 30%"),
    (20, [1, 3, 5, 7, 9, 11], None, "6/20 = 30% 恰好边界，须严格 > 30%"),
    (20, [1, 3, 5, 7, 9, 11, 13], 7, "7/20 = 35%，只靠失败率"),
    (20, [1, 3, 5, 7, 9, 11, 13, 15], 7,
     "8/20 = 40%，但 7/20 = 35% 已先触发（逐条落盘后立即求值）"),
    (27, [1, 2, 3, 4, 6, 7, 8, 9], None,
     "4 连败 + 1 成功清零 + 4 败：最长连续 4，8/27 = 29.6% <= 30%"),
])
def test_systemic_threshold_boundaries(case_dir, capsys, total, failed, trigger_failed, why):
    env = _env(case_dir, total)
    client = RecordingClient(_responses(total, failed))
    failures_path = env.translate_dir / "failures.json"

    if trigger_failed is not None:
        with pytest.raises(translate.TranslationSystemicError) as caught:
            _process(env, client)
        exc = caught.value
        assert exc.code == "translation_systemic", why
        assert isinstance(exc, TranslationError)
        assert str(exc).startswith("translation_systemic: ")
        assert exc.diagnostics["failed_unit_count"] == trigger_failed, why
        assert exc.diagnostics["units_total"] == total
        # 判定在每条失败落盘后立即求值：触发点之后的单元不再调用。
        assert len(client.call_log) == failed[trigger_failed - 1], why
        data = _read_json(failures_path)
        assert data["status"] == "systemic", why
        assert data["failed_unit_count"] == trigger_failed
        audit = _read_json(env.translate_dir / "failure.json")
        assert audit["status"] == "failed"
        assert audit["error"]["code"] == "translation_systemic"
        err = capsys.readouterr().err.strip().splitlines()
        assert err and err[0].startswith("translation_systemic: ")
        assert f"failures={failures_path.resolve()}" in err[0]
        # 不进 TTS/Compress/Render：无双语 SRT、无 metrics。
        assert not env.bilingual.exists()
        assert not (env.translate_dir / "metrics.json").exists()
        assert env.en_path.read_bytes() == env.en_bytes
        return

    metrics = _process(env, client)
    assert metrics["failed_unit_count"] == len(failed), why
    assert len(client.call_log) == total, why
    data = _read_json(failures_path)
    assert data["status"] == "completed_partial", why
    assert data["failed_unit_count"] == len(failed) == len(data["units"])
    assert not (env.translate_dir / "failure.json").exists()
    assert env.bilingual.is_file()
    out = capsys.readouterr().out.rstrip().splitlines()
    assert out[-1].startswith(f"translation_partial: failed={len(failed)}; failures=")


# ---------------------------------------------------------------------------
# 2. failures.json schema + 失败单元审计 + 部分完成 marker
# ---------------------------------------------------------------------------


def test_failures_json_schema_and_partial_completion(case_dir, capsys):
    total, failed = 4, [2, 4]
    env = _env(case_dir, total)
    client = RecordingClient(_responses(total, failed))
    metrics = _process(env, client)

    path = env.translate_dir / "failures.json"
    data = _read_json(path)
    # DESIGN §5.19 冻结键集合（不允许多/少键）。
    assert set(data) == {"schema_version", "status", "video", "failed_unit_count",
                         "units", "generated_at"}
    assert data["schema_version"] == SEMANTIC_SCHEMA_VERSION
    assert data["status"] == "completed_partial"
    assert data["video"] == VIDEO
    assert data["failed_unit_count"] == len(failed) == len(data["units"])
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", data["generated_at"])
    assert [item["unit_id"] for item in data["units"]] == [
        _unit_id(number) for number in failed]
    for item in data["units"]:
        assert set(item) == {"unit_id", "status", "violations", "retries", "fallback_text"}
        assert item["status"] == "failed"
        assert item["retries"] == 0  # compress_max_retries=0
        assert item["fallback_text"] == SOURCE
        assert item["violations"]
        assert any(violation["check"] == "unit_id_set" for violation in item["violations"])

    # 失败单元仍留 units/{unit_id}.json status=failed 审计；成功单元 status=ok。
    for number in range(1, total + 1):
        audit = _read_json(env.translate_dir / "units" / f"{_unit_id(number)}.json")
        assert audit["status"] == ("failed" if number in failed else "ok")
    # 缓存只收成功单元，且计数一致。
    cache = _read_json(env.translate_dir / "translation.json")
    assert [item["unit_id"] for item in cache["units"]] == [
        _unit_id(number) for number in range(1, total + 1) if number not in failed]
    assert cache["failed_unit_count"] == metrics["failed_unit_count"] == len(failed)
    assert metrics["units_cached"] == 0 and metrics["units_translated"] == total
    assert _read_json(env.translate_dir / "metrics.json")["failed_unit_count"] == len(failed)
    # marker 与原子性：stdout 末行、无 .tmp、en.srt 未被改写。
    assert path.is_file() and not list(env.translate_dir.rglob("*.tmp"))
    assert capsys.readouterr().out.rstrip().splitlines()[-1] == (
        f"translation_partial: failed={len(failed)}; failures={path.resolve()}")
    assert env.en_path.read_bytes() == env.en_bytes
    text = env.bilingual.read_text(encoding="utf-8")
    # 每个失败单元的次行（中文行）落 en_text 英文占位；成功单元照常中文。
    blocks = [block.splitlines() for block in text.strip().split("\n\n") if block.strip()]
    assert [block[-1] for block in blocks if block[-1] == SOURCE] == [SOURCE] * len(failed)
    assert ZH in text


def test_cached_unit_resets_consecutive_failure_counter(case_dir):
    """连续计数在任一单元成功（含 cached）后清零：跨运行 4 败 + 缓存命中 + 4 败不触发。"""
    total, failed = 27, [1, 2, 3, 4, 6, 7, 8, 9]
    env = _env(case_dir, total)
    first = RecordingClient(_responses(total, failed))
    metrics = _process(env, first)
    assert metrics["failed_unit_count"] == len(failed)

    # 重跑：成功单元全部命中缓存，失败单元重译（仍失败）——连续计数从头开始。
    rerun = RecordingClient([{"translations": []}] * len(failed))
    metrics = _process(env, rerun)
    assert metrics["units_cached"] == total - len(failed)
    assert metrics["llm_calls"] == len(failed)
    assert metrics["failed_unit_count"] == len(failed)
    assert not (env.translate_dir / "failure.json").exists()
    assert _read_json(env.translate_dir / "failures.json")["status"] == "completed_partial"


# ---------------------------------------------------------------------------
# 3. T-066 预算门降级：不计失败、不进 systemic
# ---------------------------------------------------------------------------


def test_degraded_units_never_count_as_failures_or_systemic(case_dir):
    """6 个单元超 prompt 预算 → 全部降级出片，绝不触发 systemic（K=5 不适用）。"""
    env = _env(case_dir, 6, llm__max_prompt_tokens=1)
    client = RecordingClient([])
    metrics = _process(env, client)
    assert client.call_log == []
    assert metrics["degraded_unit_count"] == 6
    assert metrics["failed_unit_count"] == 0
    assert not (env.translate_dir / "failures.json").exists()
    assert not (env.translate_dir / "failure.json").exists()
    degraded = _read_json(env.translate_dir / "degraded.json")
    assert degraded["status"] == "degraded"
    assert degraded["degraded_unit_count"] == 6
    assert all(item["status"] == "degraded" for item in degraded["units"])
    assert all(item["fallback_text"] == SOURCE for item in degraded["units"])
    assert env.bilingual.is_file()
    assert _read_json(env.translate_dir / "metrics.json")["degraded_unit_count"] == 6


def test_degraded_unit_violations_are_warning_record_only(case_dir):
    """降级违规一律 ``level="warning"`` + ``record_only is True``，且不进重试驱动集。"""
    env = _env(case_dir, 2, llm__num_predict_translate=1)
    response = _response("unit_0001", ZH)
    client = RecordingClient([response, _response("unit_0002", ZH)])
    metrics = _process(env, client)
    assert len(client.call_log) == 2  # 每单元只调 1 次（降级不重试）
    assert metrics["compress_retry_units"] == 0
    assert metrics["degraded_unit_count"] == 2
    for number in (1, 2):
        audit = _read_json(env.translate_dir / "units" / f"{_unit_id(number)}.json")
        assert audit["status"] == "degraded"
        assert audit["violations"]
        for violation in audit["violations"]:
            assert violation["check"] == "output_budget"
            assert violation["level"] == "warning"
            assert violation["record_only"] is True
    assert not (env.translate_dir / "failures.json").exists()


# ---------------------------------------------------------------------------
# 4. 非单元级失败不动（整作业 translation_failed，不走 failures 部分完成分支）
# ---------------------------------------------------------------------------


def test_srt_missing_still_fails_whole_job(case_dir, monkeypatch):
    env = _env(case_dir, 1)
    monkeypatch.setattr(
        translate, "write_bilingual_srt",
        lambda cues, applied, path, *, cfg=None: {"missing": 1,
                                                  "zh_merged_over_budget": 0})
    client = RecordingClient([_response("unit_0001", ZH)])
    with pytest.raises(TranslationError) as caught:
        _process(env, client)
    assert caught.value.code == "translation_failed"
    assert {item["check"] for item in caught.value.violations} == {"srt_missing"}
    assert not (env.translate_dir / "failures.json").exists()  # 无单元失败清单
    audit = _read_json(env.translate_dir / "failure.json")
    assert audit["status"] == "failed"
    assert audit["error"]["code"] == "translation_failed"
    assert audit["bilingual_published"] is False
    assert not env.bilingual.exists()
    assert not list(env.subtitle.glob("*.translate.tmp"))
    assert env.en_path.read_bytes() == env.en_bytes


def test_cli_marks_whole_job_failure_and_exits_nonzero(monkeypatch, capsys):
    """非单元级受控失败 → CLI stderr 首行 ``translation_failed: …`` + 非零退出。"""
    def raiser(*args, **kwargs):
        raise TranslationError("boom", audit_path="audit.json")

    monkeypatch.setattr(translate, "process_video", raiser)
    monkeypatch.setattr(sys, "argv", ["translate", "--video", "v1"])
    with pytest.raises(SystemExit) as caught_exit:
        translate.main()
    assert caught_exit.value.code == 1
    err = capsys.readouterr().err
    assert err.startswith("translation_failed: ")
    assert "audit=audit.json" in err


def test_cli_keeps_systemic_marker_as_first_line(monkeypatch, capsys):
    """systemic 只留 ``translation_systemic:`` 首行，不追加 translation_failed 行。"""
    def raiser(*args, **kwargs):
        raise translate.TranslationSystemicError("5/20 个单元失败")

    monkeypatch.setattr(translate, "process_video", raiser)
    monkeypatch.setattr(sys, "argv", ["translate", "--video", "v1"])
    with pytest.raises(SystemExit) as caught_exit:
        translate.main()
    assert caught_exit.value.code == 1
    err = capsys.readouterr().err
    assert "translation_failed" not in err


def test_r3_hash_mismatch_still_fails_whole_job(case_dir, monkeypatch):
    env = _env(case_dir, 1)
    digests = iter(["before", "after"])
    monkeypatch.setattr(translate, "_sha256", lambda path: next(digests, "after"))
    client = RecordingClient([_response("unit_0001", ZH)])
    with pytest.raises(TranslationError) as caught:
        _process(env, client)
    assert caught.value.code == "translation_failed"
    assert {item["check"] for item in caught.value.violations} == {"english_hash"}
    assert not (env.translate_dir / "failures.json").exists()
    assert _read_json(env.translate_dir / "failure.json")["error"]["code"] == \
        "translation_failed"


def test_llm_precheck_failure_still_fails_whole_job(case_dir, monkeypatch):
    """``check_ready`` 前置检查失败（非单元级 llm_error）→ 整作业受控失败。"""
    env = _env(case_dir, 1, llm__model="test-model")
    monkeypatch.setattr(oc, "_list_models", lambda base_url: [])
    with pytest.raises(TranslationError) as caught:
        translate.process_video(
            VIDEO, cfg=env.cfg, refine_dir=env.refine, subtitle_dir=env.subtitle,
            courses_path=env.root / "courses.yaml", glossary_dir=env.root / "glossary")
    assert {item["check"] for item in caught.value.violations} == {"llm_error"}
    assert not (env.translate_dir / "failures.json").exists()
    assert not env.bilingual.exists()
    assert not (env.translate_dir / "translation.json").exists()


# ---------------------------------------------------------------------------
# 5. Ollama 阶段内驻留（T-066）：keep_alive 5m 透传、不强制 0
# ---------------------------------------------------------------------------


def test_ollama_keep_alive_stage_resident(monkeypatch):
    cfg = _cfg()
    assert cfg["llm"]["keep_alive"] == "5m"
    seen = {}

    def fake_generate(**kwargs):
        seen.update(kwargs)
        return json.dumps({"translations": [{"unit_id": "unit_0001", "zh_text": "甲"}]},
                          ensure_ascii=False)

    monkeypatch.setattr(oc, "_generate", fake_generate)
    client = oc.OllamaClient(cfg)
    client.chat_json("prompt", {"type": "object"}, num_predict=8)
    assert seen["keep_alive"] == "5m"  # 阶段内驻留值透传，不落回 0
    # T-066：配置给 0 也不再 ValueError（强制 0 路径已删）；卸载仍由 unload 显式执行。
    assert oc.OllamaClient(_cfg(llm__keep_alive=0)).keep_alive == 0
    unloads = []
    monkeypatch.setattr(oc, "_unload", lambda base_url, model: unloads.append(model))
    client.unload()
    assert unloads == [cfg["llm"]["model"]]


# ---------------------------------------------------------------------------
# 6. 回归红线：不得复活「术语源区间冲突」硬抛
# ---------------------------------------------------------------------------


def test_pipeline_source_has_no_term_conflict_hard_raise():
    """全仓 ``pipeline/`` 不得再含「术语源区间冲突」硬抛文案或断言。"""
    offenders = [str(path.relative_to(PIPELINE_DIR))
                 for path in PIPELINE_DIR.rglob("*.py")
                 if "术语源区间冲突" in path.read_text(encoding="utf-8")]
    assert offenders == []


def test_tests_never_assert_term_conflict_hard_raise():
    """``tests/asr`` 不得为「术语源区间冲突」新造 ``pytest.raises`` 断言。"""
    needle = "术语源区间冲突"
    raise_call = "pytest.raises" + "("  # 拆开拼接，避免本用例自己命中
    offenders = []
    for path in TESTS_DIR.glob("test_*.py"):
        for number, line in enumerate(
                path.read_text(encoding="utf-8").splitlines(), start=1):
            if needle in line and raise_call in line:
                offenders.append(f"{path.name}:{number}")
    assert offenders == []


def test_term_conflict_resolution_is_record_only_warning():
    """术语冲突消解（嵌套命中）只产 ``term_conflict`` warning + ``record_only``。"""
    cues = _cues([[["The forwarding table grows."]]])
    nested = _glossary(_term("forwarding", "转发"), _term("forwarding table", "转发表"))
    units = build_semantic_units(cues, nested, _cfg())  # 不抛错
    assert units
    warnings = [warning for unit in units for warning in unit.term_warnings]
    assert warnings, "冲突必须留 warning 审计"
    for warning in warnings:
        assert warning["check"] == "term_conflict"
        assert warning["level"] == "warning"
        assert warning["record_only"] is True


# ---------------------------------------------------------------------------
# 7. 真实产物依赖用例打 replay 标记（默认 -m "not replay" 跳过，Lead 手跑）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["test_real_units_replay.py", "test_real_refine_replay.py"])
def test_real_artifact_suites_are_replay_marked(name):
    source = (TESTS_DIR / name).read_text(encoding="utf-8")
    assert "pytest.mark.replay" in source
    assert "real artifacts, Lead-manual" in source
