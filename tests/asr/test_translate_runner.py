"""T-027 complete-unit translation runner regressions (offline, no real models).

The former 19 failing cue-protocol cases are migrated to continuous source
word spans and unit_id/zh_text responses. Missing/invalid translations now
fail the whole unit; per-cue recovery, empty caching and English-only
publication remain explicitly forbidden.
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

import pipeline.ollama_client as oc
from pipeline import translate
from pipeline.config import load_config
from pipeline.ollama_client import OllamaError
from pipeline.schema import Cue
from pipeline.semantic_units import SEMANTIC_SCHEMA_VERSION, TranslationError
from pipeline.srt import write_en_srt

MODEL = "test-model"
TESTS_DIR = Path(__file__).resolve().parent


def _glossary() -> dict:
    # Phrase anchors make the synthetic six-cue unit deterministically mappable;
    # they also exercise unit-level glossary validation rather than cue rescue.
    surfaces = [
        ("router", "路由器"),
        ("we studied data", "我们学习了数据"),
        ("each packet here", "每个数据包"),
        ("very carefully now", "非常小心"),
        ("we move on", "我们继续"),
        ("the next topic", "下一个主题"),
        ("right after this", "就在这之后"),
    ]
    return {"course": "cs168", "terms": [
        {"term": name, "aliases": [], "type": "term", "source": "test",
         "tier": "A", "definition": "", "zh": zh, "policy": "translate"}
        for name, zh in surfaces]}


def _cues() -> list[dict]:
    """12 continuous cues / two immutable six-cue semantic units."""
    group0 = [
        (0, ["we studied data"], 0.0, 4.0),
        (1, ["the router forwards", "each packet here"], 4.0, 8.0),
        (2, ["very carefully now"], 8.0, 10.0),
        (3, ["and then we move on"], 10.0, 12.0),
        (4, ["to the next topic"], 12.0, 14.0),
        (5, ["right after this"], 14.0, 16.0),
    ]
    group1 = [
        (6, ["one more example"], 16.0, 18.5),
        (7, ["two more examples"], 18.5, 21.0),
        (8, ["three more examples"], 21.0, 23.5),
        (9, ["four more examples"], 23.5, 26.0),
        (10, ["five more examples"], 26.0, 28.5),
        (11, ["that is all today"], 28.5, 31.0),
    ]
    out, word_index = [], 0
    for sid, group in enumerate((group0, group1)):
        for cid, lines, start, end in group:
            count = len(" ".join(lines).split())
            out.append({"cue_id": cid, "sentence_id": sid,
                        "word_span": [word_index, word_index + count - 1],
                        "start": start, "end": end,
                        "en_lines": lines, "zh_lines": []})
            word_index += count
    return out


_BASE_ZH = {
    0: "我们学习了数据", 1: "路由器转发每个数据包", 2: "非常小心",
    3: "然后我们继续", 4: "进入下一个主题", 5: "就在这之后",
    6: "再来一个例子", 7: "再来两个例子", 8: "再来三个例子",
    9: "再来四个例子", 10: "再来五个例子", 11: "今天到此为止",
}


def _zh_for(ids: list[int], override: dict[int, str] | None = None) -> dict:
    """One exact unit_id response; overrides replace cue text inside that unit."""
    ids = list(ids)
    assert ids and ids == list(range(ids[0], ids[-1] + 1))
    assert ids[0] // 6 == ids[-1] // 6, "a response may not merge semantic units"
    unit_id = f"unit_{ids[0] // 6 + 1:04d}"
    text = "".join((override or {}).get(cid, _BASE_ZH[cid]) for cid in ids)
    return {"translations": [{"unit_id": unit_id, "zh_text": text}]}


def _responses(env, override: dict[int, str] | None = None) -> list[dict]:
    return [_zh_for(list(range(6)), override), _zh_for(list(range(6, 12)), override)]


def _cfg(**over) -> dict:
    cfg = load_config()
    cfg["llm"]["model"] = MODEL
    for dotted, value in over.items():
        section, key = dotted.split("__", 1)
        cfg[section][key] = value
    return cfg


def _paths(env):
    return dict(
        refine_dir=env.refine, subtitle_dir=env.subtitle,
        courses_path=env.tmp / "courses.yaml",
        glossary_dir=env.tmp / "glossary",
    )


@pytest.fixture
def env(monkeypatch):
    # Never use the system pytest temp root: all verification writes stay in tests/.
    root = TESTS_DIR / ".tmp" / "pytest" / "translate-runner"
    root.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="case-", dir=root))
    refine = tmp / "refine"
    subtitle = tmp / "subtitle"
    video = "v1"
    vdir = refine / video
    vdir.mkdir(parents=True)
    cue_rows = _cues()
    (vdir / "cues.json").write_text(json.dumps(cue_rows, ensure_ascii=False), encoding="utf-8")
    subtitle.mkdir()
    en_path = subtitle / f"{video}.en.srt"
    write_en_srt([Cue.from_dict(item) for item in cue_rows], en_path)

    (tmp / "courses.yaml").write_text(
        "courses:\n  cs168:\n    videos: [v1]\n    domain: 测试域\n", encoding="utf-8")
    gdir = tmp / "glossary" / "cs168"
    gdir.mkdir(parents=True)
    (gdir / "glossary.json").write_text(
        json.dumps(_glossary(), ensure_ascii=False), encoding="utf-8")

    state = {"calls": [], "responses": [], "unloads": []}

    def fake_generate(**kwargs):
        state["calls"].append(kwargs)
        if not state["responses"]:
            raise AssertionError("fake_generate: canned response exhausted")
        item = state["responses"].pop(0)
        if isinstance(item, BaseException):
            raise item
        return json.dumps(item, ensure_ascii=False)

    monkeypatch.setattr(oc, "_generate", fake_generate)
    monkeypatch.setattr(oc, "_list_models", lambda base_url: [MODEL])
    monkeypatch.setattr(
        oc, "_unload", lambda base_url, model: state["unloads"].append((base_url, model)))

    return SimpleNamespace(
        tmp=tmp, refine=refine, subtitle=subtitle, video=video,
        state=state, en_bytes=en_path.read_bytes(),
        translate_dir=vdir / "translate", bilingual=subtitle / f"{video}.srt",
        all_ids=list(range(12)))


def _run(env, cfg=None, **kwargs):
    return translate.process_video(
        env.video, cfg=cfg if cfg is not None else _cfg(), unload=True,
        **kwargs, **_paths(env))


def _set_cues(env, rows: list[dict]) -> None:
    (env.refine / env.video / "cues.json").write_text(
        json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    write_en_srt([Cue.from_dict(item) for item in rows], env.subtitle / f"{env.video}.en.srt")
    env.en_bytes = (env.subtitle / f"{env.video}.en.srt").read_bytes()


def _failure(env) -> dict:
    audit = json.loads((env.translate_dir / "failure.json").read_text(encoding="utf-8"))
    assert audit["status"] == "failed"
    assert audit["error"]["code"] == "translation_failed"
    assert audit["source_coverage"]["complete"]
    assert audit["bilingual_published"] is False
    return audit


def _failures(env) -> dict:
    """T-059 ``translate/failures.json``（终态 completed_partial 审计清单）。"""
    return json.loads(
        (env.translate_dir / "failures.json").read_text(encoding="utf-8"))


def _cache(env) -> dict:
    return json.loads(
        (env.translate_dir / "translation.json").read_text(encoding="utf-8"))


def _assert_no_bilingual(env):
    assert not env.bilingual.exists()
    assert (env.subtitle / f"{env.video}.en.srt").read_bytes() == env.en_bytes
    assert not list(env.subtitle.glob("*.translate.tmp"))


def test_happy_path_end_to_end(env, capsys):
    env.state["responses"] = _responses(env)
    metrics = _run(env)
    assert metrics["units_total"] == 2 and metrics["units_cached"] == 0
    assert metrics["units_translated"] == 2 and metrics["llm_calls"] == 2
    assert metrics["llm_retries"] == metrics["compress_retry_units"] == 0
    assert metrics["unresolved_cues"] == metrics["missing_cues"] == 0
    assert metrics["term_units"] == 1
    assert metrics["schema_version"] == SEMANTIC_SCHEMA_VERSION

    cache = json.loads((env.translate_dir / "translation.json").read_text(encoding="utf-8"))
    assert [item["unit_id"] for item in cache["units"]] == ["unit_0001", "unit_0002"]
    assert [item["source_cue_ids"] for item in cache["units"]] == [list(range(6)), list(range(6, 12))]
    assert all(item["status"] == "ok" and item["zh_text"].strip() for item in cache["units"])
    assert cache["units"][0]["zh_text"] == "".join(_BASE_ZH[cid] for cid in range(6))
    assert cache["units"][1]["zh_text"] == "".join(_BASE_ZH[cid] for cid in range(6, 12))
    assert not (env.translate_dir / "blocks").exists()

    audit = json.loads((env.translate_dir / "units" / "unit_0001.json").read_text(encoding="utf-8"))
    assert audit["status"] == "ok" and audit["retries"] == 0
    assert len(audit["raw_output"]) == 1 and len(audit["mapping"]["applied"]) == 6
    assert audit["mapping"]["source_token_coverage_complete"]
    assert audit["mapping"]["target_coverage_complete"]
    assert audit["word_span"] == [0, audit["word_span"][1]]

    spot = json.loads((env.translate_dir / "spotcheck.json").read_text(encoding="utf-8"))
    assert len(spot) == 12
    assert set(spot[0]) == {"cue_id", "en_lines", "zh_lines", "terms"}
    bi = env.bilingual.read_text(encoding="utf-8")
    for cid in range(6):
        assert _BASE_ZH[cid] in bi
    assert "五个例子" in bi and "到此为止" in bi
    assert (env.subtitle / f"{env.video}.en.srt").read_bytes() == env.en_bytes
    assert env.state["unloads"] == [("http://localhost:11434", MODEL)]
    assert "R3 en.srt 哈希比对一致" in capsys.readouterr().out


def test_llm_call_contract(env):
    env.state["responses"] = _responses(env)
    _run(env)
    first, second = env.state["calls"]
    cfg = _cfg()
    assert first["model"] == MODEL
    assert first["schema"] == translate._load_translation_schema()
    assert first["schema"]["properties"]["translations"]["maxItems"] == 1
    assert first["options"]["num_ctx"] == cfg["llm"]["num_ctx"]
    assert first["options"]["num_predict"] == cfg["llm"]["num_predict_translate"]
    assert first["options"]["temperature"] == 0
    assert first["options"]["seed"] == 42
    assert first["keep_alive"] == cfg["llm"]["keep_alive"] == "5m"  # T-066 阶段内驻留
    assert '"unit_id": "unit_0001"' in first["prompt"]
    assert '"source_cue_ids": [0, 1, 2, 3, 4, 5]' in first["prompt"]
    assert "we studied data the router forwards each packet here" in first["prompt"]
    assert "one more example" not in first["prompt"]
    assert '"unit_id": "unit_0002"' in second["prompt"]
    assert '"source_cue_ids": [6, 7, 8, 9, 10, 11]' in second["prompt"]
    assert "we studied data" not in second["prompt"]


def test_second_run_hits_cache_zero_calls(env):
    env.state["responses"] = _responses(env)
    _run(env)
    cache_path = env.translate_dir / "translation.json"
    cache_after_run1 = cache_path.read_bytes()
    calls_after_run1 = len(env.state["calls"])
    metrics = _run(env)
    assert len(env.state["calls"]) == calls_after_run1
    assert metrics["units_cached"] == 2 and metrics["units_translated"] == 0
    assert metrics["llm_calls"] == 0
    assert cache_path.read_bytes() == cache_after_run1
    audit = json.loads((env.translate_dir / "units" / "unit_0001.json").read_text(encoding="utf-8"))
    assert audit["status"] == "cached" and audit["mapping"]["source_token_coverage_complete"]


def test_no_check_ready_when_all_cached(env, monkeypatch):
    env.state["responses"] = _responses(env)
    _run(env)

    def no_ollama(base_url):
        raise AssertionError("check_ready must be skipped for a fully validated cache")

    monkeypatch.setattr(oc, "_list_models", no_ollama)
    metrics = _run(env)
    assert metrics["llm_calls"] == 0 and metrics["units_cached"] == 2


def test_force_reruns_all_blocks(env):
    env.state["responses"] = _responses(env) + _responses(env)
    _run(env)
    metrics = _run(env, force=True)
    assert metrics["units_cached"] == 0 and metrics["units_translated"] == 2
    assert metrics["llm_calls"] == 2 and len(env.state["calls"]) == 4
    assert metrics["cache_status"] == "force_cleared"


def test_two_blocks_with_narrow_max_cues(env):
    """Legacy cue budgets cannot split a six-cue sentence into smaller units."""
    env.state["responses"] = _responses(env)
    metrics = _run(env, cfg=_cfg(translate__block_max_cues=1, translate__block_max_words=1))
    assert metrics["units_total"] == metrics["llm_calls"] == 2
    assert metrics["units_cached"] == 0
    assert '"source_cue_ids": [0, 1, 2, 3, 4, 5]' in env.state["calls"][0]["prompt"]
    assert '"source_cue_ids": [6, 7, 8, 9, 10, 11]' in env.state["calls"][1]["prompt"]


def test_compress_ladder_feedback_retry(env):
    """T-055：行宽预算超限不再驱动重试，照常发布并保留 warning 审计。

    重试反馈回路本身仍由 error 级硬门驱动（术语漏用自 T-056 收尾起只是
    warning，不再进反馈，见 ``test_term_zh_miss_warns_without_retry``）。
    """
    # unit_0002 译文注入超长文本（> cap 合计），旧口径下触发行宽硬失败并重试；
    # T-055 后预算只记 warning，因此只应有 2 次调用。
    over_budget = dict(_BASE_ZH)
    over_budget[7] = "再来两个例子" + "甲" * 230
    env.state["responses"] = [
        _zh_for(list(range(6))),
        _zh_for(list(range(6, 12)), over_budget),
        _zh_for(list(range(6, 12))),
    ]
    metrics = _run(env)
    assert len(env.state["calls"]) == 2
    assert metrics["compress_retry_units"] == 0 and metrics["unresolved_cues"] == 0
    audit = json.loads((env.translate_dir / "units" / "unit_0002.json").read_text(encoding="utf-8"))
    assert audit["status"] == "ok" and audit["retries"] == 0
    budget = [item for item in audit["violations"]
              if item["check"] in {"zh_line_chars", "zh_line_budget_infeasible"}]
    assert budget, audit["violations"]
    assert all(item["level"] == "warning" for item in budget)
    assert env.bilingual.exists()


def test_term_zh_miss_warns_without_retry(env):
    """T-056 收尾：术语漏用只落 warning 审计，不再驱动压缩重试。"""
    env.state["responses"] = [
        _zh_for(list(range(6)), {1: "转发每个数据包"}),
        _zh_for(list(range(6, 12))),
    ]
    metrics = _run(env)
    assert len(env.state["calls"]) == 2  # 单元级术语 warning 不消费重试预算
    assert metrics["compress_retry_units"] == 0 and metrics["unresolved_cues"] == 0
    audit = json.loads(
        (env.translate_dir / "units" / "unit_0001.json").read_text(encoding="utf-8"))
    assert audit["status"] == "ok" and audit["retries"] == 0
    term = [item for item in audit["violations"] if item["check"] == "term_zh"]
    assert term, audit["violations"]
    assert term[0]["level"] == "warning" and term[0]["record_only"] is True
    assert env.bilingual.exists()


def test_fold_two_lines_mechanical_step(env):
    """Mechanical folding preserves every character and does not consume a retry."""
    _set_cues(env, [{"cue_id": 0, "sentence_id": 0, "word_span": [0, 3],
                     "start": 0.0, "end": 4.0,
                     "en_lines": ["A short English cue"], "zh_lines": []}])
    long_text = "甲" * 30
    env.state["responses"] = [{"translations": [
        {"unit_id": "unit_0001", "zh_text": long_text}]}]
    metrics = _run(env)
    assert len(env.state["calls"]) == 1 and metrics["compress_retry_units"] == 0
    audit = json.loads((env.translate_dir / "units" / "unit_0001.json").read_text(encoding="utf-8"))
    lines = audit["mapping"]["applied"]["0"].split("\n")
    assert len(lines) == 2 and all(len(line) <= 22 for line in lines)
    assert "".join(lines) == long_text
    assert env.bilingual.read_text(encoding="utf-8").count("甲") == 30


def test_fold_not_allowed_is_record_only_warning(env):
    """T-055：en-two-line cue 单行超宽不再硬失败，只记 zh_line_chars warning 并发布。"""
    _set_cues(env, [{"cue_id": 0, "sentence_id": 0, "word_span": [0, 7],
                     "start": 0.0, "end": 4.0,
                     "en_lines": ["A short English cue", "with paired source lines"],
                     "zh_lines": []}])
    bad = {"translations": [{"unit_id": "unit_0001", "zh_text": "乙" * 30}]}
    env.state["responses"] = [dict(bad), dict(bad), dict(bad)]
    metrics = _run(env)
    # 预算只记 warning，不进入重试反馈
    assert len(env.state["calls"]) == 1 and metrics["compress_retry_units"] == 0
    audit = json.loads((env.translate_dir / "units" / "unit_0001.json").read_text(encoding="utf-8"))
    assert audit["status"] == "ok" and audit["retries"] == 0
    assert [item for item in audit["violations"] if item["check"] == "zh_line_chars"]
    assert all(item["level"] == "warning" for item in audit["violations"])
    assert not (env.translate_dir / "failure.json").exists()
    assert (env.translate_dir / "translation.json").exists()
    assert env.bilingual.read_text(encoding="utf-8").count("乙") == 30


def test_metrics_count_merged_over_budget(env, monkeypatch):
    """T-055：SRT 合并超预算只记 metrics 字段，仍原子发布成功。"""
    previous = b"previous validated bilingual srt\n"
    env.bilingual.write_bytes(previous)

    def over_budget(cues, applied, path, *, cfg=None):
        Path(path).write_text("unvalidated candidate", encoding="utf-8")
        return {"missing": 0, "zh_merged_over_budget": 1}

    monkeypatch.setattr(translate, "write_bilingual_srt", over_budget)
    env.state["responses"] = _responses(env)
    metrics = _run(env)
    assert metrics["zh_merged_over_budget"] == 1 and metrics["unresolved_cues"] == 0
    assert env.bilingual.read_text(encoding="utf-8") == "unvalidated candidate"
    assert not list(env.subtitle.glob("*.translate.tmp"))
    cache = json.loads((env.translate_dir / "translation.json").read_text(encoding="utf-8"))
    assert all(item["zh_text"].strip() for item in cache["units"])


def test_missing_cue_targeted_recovery(env, capsys):
    """A missing unit response retries only the whole unit; no cue-5 rescue call.

    T-059：重试用尽只落 ``failures.json`` 并继续下一单元，不再整作业失败
    （旧断言“整作业抛 TranslationError”已被单元失败隔离取代）。
    """
    env.state["responses"] = [{"translations": []}] * 3 + _responses(env)[1:]
    metrics = _run(env)
    assert len(env.state["calls"]) == 4
    expected = "we studied data the router forwards each packet here very carefully now and then we move on to the next topic right after this"
    for call in env.state["calls"][:3]:
        assert expected in call["prompt"]
        assert '"source_cue_ids": [0, 1, 2, 3, 4, 5]' in call["prompt"]
        assert '"source_cue_ids": [5]' not in call["prompt"]
    failures = _failures(env)
    assert failures["status"] == "completed_partial"
    assert [item["unit_id"] for item in failures["units"]] == ["unit_0001"]
    assert any(item["check"] == "unit_id_set"
               for item in failures["units"][0]["violations"])
    assert metrics["failed_unit_count"] == 1
    # 失败单元不入缓存，成功单元照常缓存并出片（en_text 占位）。
    assert [item["unit_id"] for item in _cache(env)["units"]] == ["unit_0002"]
    assert _cache(env)["failed_unit_count"] == 1
    assert metrics["units_translated"] == 2 and metrics["units_cached"] == 0
    # 失败单元中文行落 en_text 英文占位，成功单元照常中文（双语 SRT 可发布）。
    assert failures["units"][0]["fallback_text"] == expected
    bi = env.bilingual.read_text(encoding="utf-8")
    assert "we studied data" in bi and "五个例子" in bi
    assert "路由器转发每个数据包" not in bi
    assert capsys.readouterr().out.rstrip().splitlines()[-1].startswith(
        "translation_partial: failed=1; failures=")


def test_failures_mid_loop_snapshot_has_no_terminal_status(env, monkeypatch):
    """中途取消/被杀：增量落盘的 failures.json 不得宣称终态。

    单元失败中途落盘只写审计键（schema_version/video/failed_unit_count/
    units/generated_at），**不写** ``status``；终态 ``status`` 只在作业真
    跑完时写（``completed_partial``/``systemic``）。服务端以 job.json 状态
    兜底，两侧兼容。
    """
    env.state["responses"] = [{"translations": []}] * 3 + _responses(env)[1:]
    real_write = translate._write_failures

    def kill_after_snapshot(*args, **kwargs):
        real_write(*args, **kwargs)
        raise SystemExit("simulated mid-loop kill")

    monkeypatch.setattr(translate, "_write_failures", kill_after_snapshot)
    with pytest.raises(SystemExit):
        _run(env)

    snapshot = _failures(env)
    assert "status" not in snapshot
    assert set(snapshot) == {
        "schema_version", "video", "failed_unit_count", "units", "generated_at"}
    assert snapshot["failed_unit_count"] == 1
    assert [item["unit_id"] for item in snapshot["units"]] == ["unit_0001"]
    assert snapshot["video"] == env.video
    # 中途快照不是终态：不得留下 completed_partial 文案产物。
    assert not (env.translate_dir / "metrics.json").exists()

    # 同一批次跑完时终态 status 照常写入 completed_partial。
    monkeypatch.setattr(translate, "_write_failures", real_write)
    env.state["responses"] = [{"translations": []}] * 3 + _responses(env)[1:]
    _run(env)
    assert _failures(env)["status"] == "completed_partial"


def test_missing_cue_targeted_failure_cached_as_empty(env):
    """Empty responses never become cache entries; a later valid run really retries."""
    env.state["responses"] = [{"translations": []}] * 3 + _responses(env)[1:]
    _run(env)
    assert [item["unit_id"] for item in _cache(env)["units"]] == ["unit_0002"]

    env.state["responses"] = _responses(env)[:1]
    metrics = _run(env)
    assert metrics["llm_calls"] == 1 and metrics["units_cached"] == 1
    assert metrics["failed_unit_count"] == 0
    assert not (env.translate_dir / "failures.json").exists()
    assert env.bilingual.is_file()
    assert [item["unit_id"] for item in _cache(env)["units"]] == [
        "unit_0001", "unit_0002"]


def test_invalid_content_cue_targeted_recovery_success(env):
    bad = {"translations": [{"unit_id": "unit_0001", "zh_text": "缺失"}]}
    env.state["responses"] = [bad, _zh_for(list(range(6))), _zh_for(list(range(6, 12)))]
    metrics = _run(env)
    assert metrics["llm_calls"] == 3 and metrics["compress_retry_units"] == 1
    assert env.state["calls"][0]["prompt"].split("\n\n")[0] == env.state["calls"][1]["prompt"].split("\n\n")[0]
    assert '"source_cue_ids": [0, 1, 2, 3, 4, 5]' in env.state["calls"][1]["prompt"]
    audit = json.loads((env.translate_dir / "units" / "unit_0001.json").read_text(encoding="utf-8"))
    assert audit["retries"] == 1
    assert audit["mapping"]["applied"]["1"] == "路由器转发每个数据包"


def test_invalid_content_cue_targeted_failure_caches_empty_only(env):
    """A1 占位串仍是 error：重试用尽后只落失败审计与 failures.json，不入缓存。"""
    bad = {"translations": [{"unit_id": "unit_0001", "zh_text": "缺失"}]}
    env.state["responses"] = [dict(bad), dict(bad), dict(bad)] + _responses(env)[1:]
    metrics = _run(env)
    assert len(env.state["calls"]) == 4
    failures = _failures(env)
    assert any(item["check"] == "content_valid"
               for item in failures["units"][0]["violations"])
    assert failures["units"][0]["retries"] == 2
    assert [item["unit_id"] for item in _cache(env)["units"]] == ["unit_0002"]
    audit = json.loads(
        (env.translate_dir / "units" / "unit_0001.json").read_text(encoding="utf-8"))
    assert audit["status"] == "failed" and audit["retries"] == 2
    assert metrics["failed_unit_count"] == 1
    assert env.bilingual.is_file()


def test_llm_error_does_not_cache_empty(env):
    """单元级 llm_error 重试用尽 → failures.json 隔离，不入缓存；重跑只译该单元。

    非单元级的 ``llm_error`` 只有 ``check_ready`` 前置检查（仍整作业失败，
    见 ``test_llm_precheck_error_still_fails_whole_job``）。
    """
    env.state["responses"] = [OllamaError("boom")] * 3 + _responses(env)[1:]
    _run(env)
    failures = _failures(env)
    assert {item["check"] for item in failures["units"][0]["violations"]} == {"llm_error"}
    assert [item["unit_id"] for item in _cache(env)["units"]] == ["unit_0002"]

    env.state["responses"] = _responses(env)[:1]
    metrics = _run(env)
    assert metrics["llm_calls"] == 1 and metrics["units_cached"] == 1
    assert env.bilingual.is_file()


def test_llm_precheck_error_still_fails_whole_job(env, monkeypatch):
    """非单元级失败不动：Ollama 前置检查（check_ready）失败仍整作业受控失败。

    取代旧 ``test_llm_error_degrades_without_crash``（单元级 llm_error 已改为
    T-059 单元失败隔离，整作业失败只剩前置检查这条路径）。
    """
    def unreachable(base_url):
        raise RuntimeError("ollama unreachable")

    monkeypatch.setattr(oc, "_list_models", unreachable)
    with pytest.raises(TranslationError) as caught:
        _run(env)
    assert caught.value.code == "translation_failed"
    assert {item["check"] for item in caught.value.violations} == {"llm_error"}
    assert env.state["calls"] == []  # 前置检查失败，一个单元都没发起
    audit = _failure(env)
    assert audit["bilingual_published"] is False
    assert not (env.translate_dir / "failures.json").exists()
    assert not (env.translate_dir / "metrics.json").exists()
    _assert_no_bilingual(env)


def test_stage4_helper_writes_from_cache(env):
    env.state["responses"] = _responses(env)
    _run(env)
    env.bilingual.unlink()
    path = translate.write_bilingual_srt_for_video(
        env.video, cfg=_cfg(), refine_dir=env.refine, subtitle_dir=env.subtitle,
        courses_path=env.tmp / "courses.yaml", glossary_dir=env.tmp / "glossary")
    assert path == env.bilingual
    text = path.read_text(encoding="utf-8")
    assert "路由器转发每个数据包" in text and "到此为止" in text
    assert (env.subtitle / f"{env.video}.en.srt").read_bytes() == env.en_bytes


def test_stage4_helper_missing_cache_raises(env):
    with pytest.raises(TranslationError) as caught:
        translate.write_bilingual_srt_for_video(
            env.video, cfg=_cfg(), refine_dir=env.refine, subtitle_dir=env.subtitle,
            courses_path=env.tmp / "courses.yaml", glossary_dir=env.tmp / "glossary")
    assert caught.value.code == "translation_failed"
    _assert_no_bilingual(env)


def test_stage4_unload_model(env):
    translate.unload_model(_cfg())
    assert env.state["unloads"] == [("http://localhost:11434", MODEL)]
