"""翻译 runner（M12）离线测试：缓存续跑 / 压缩阶梯 / 折行 / 降级 / R3。

HTTP 交互收敛在 ollama_client 薄函数（§12）：monkeypatch _generate /
_list_models / _unload 为 canned 实现，不依赖真实 Ollama。模板用仓库
真实 templates/（R10 外置内容属交付物，不属外部状态）。
"""

import json
from types import SimpleNamespace

import httpx
import pytest

import pipeline.ollama_client as oc
from pipeline import translate
from pipeline.config import load_config
from pipeline.schema import Cue
from pipeline.srt import write_en_srt

MODEL = "test-model"


def _glossary() -> dict:
    return {"course": "cs168", "terms": [
        {"term": "router", "aliases": [], "type": "term", "source": "test",
         "tier": "A", "definition": "", "zh": "路由器", "policy": "translate"}]}


def _cues() -> list[dict]:
    """12 cue / 2 句组（各 6 cue）；cue 1 含术语 router 且为 2 行英文。"""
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
    out = []
    for sid, group in enumerate((group0, group1)):
        for cid, lines, start, end in group:
            out.append({"cue_id": cid, "sentence_id": sid,
                        "word_span": [0, len(" ".join(lines).split())],
                        "start": start, "end": end,
                        "en_lines": lines, "zh_lines": []})
    return out


def _zh_for(ids: list[int], override: dict[int, str] | None = None) -> dict:
    """合法响应：cue_id 集合完整、行数/CPS/术语全合规（cue1 含 路由器）。"""
    base = {0: "我们学习了数据", 1: "路由器转发每个数据包", 2: "非常小心",
            3: "然后我们继续", 4: "进入下一个主题", 5: "就在这之后",
            6: "再来一个例子", 7: "再来两个例子", 8: "再来三个例子",
            9: "再来四个例子", 10: "再来五个例子", 11: "今天到此为止"}
    base.update(override or {})
    return {"translations": [{"cue_id": cid, "zh": base[cid]} for cid in ids]}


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
def env(tmp_path, monkeypatch):
    refine = tmp_path / "refine"
    subtitle = tmp_path / "subtitle"
    video = "v1"
    vdir = refine / video
    vdir.mkdir(parents=True)
    (vdir / "cues.json").write_text(
        json.dumps(_cues(), ensure_ascii=False), encoding="utf-8")
    subtitle.mkdir()
    cue_objs = [Cue.from_dict(item) for item in _cues()]
    en_path = subtitle / f"{video}.en.srt"
    write_en_srt(cue_objs, en_path)

    (tmp_path / "courses.yaml").write_text(
        "courses:\n  cs168:\n    videos: [v1]\n    domain: 测试域\n",
        encoding="utf-8")
    gdir = tmp_path / "glossary" / "cs168"
    gdir.mkdir(parents=True)
    (gdir / "glossary.json").write_text(
        json.dumps(_glossary(), ensure_ascii=False), encoding="utf-8")

    state = {"calls": [], "responses": [], "unloads": []}

    def fake_generate(**kwargs):
        state["calls"].append(kwargs)
        if not state["responses"]:
            raise AssertionError("fake_generate: canned 响应用尽")
        item = state["responses"].pop(0)
        if isinstance(item, Exception):
            raise item
        return json.dumps(item, ensure_ascii=False)

    monkeypatch.setattr(oc, "_generate", fake_generate)
    monkeypatch.setattr(oc, "_list_models", lambda base_url: [MODEL])
    monkeypatch.setattr(
        oc, "_unload",
        lambda base_url, model: state["unloads"].append((base_url, model)))

    env = SimpleNamespace(
        tmp=tmp_path, refine=refine, subtitle=subtitle, video=video,
        state=state, en_bytes=en_path.read_bytes(),
        all_ids=[c["cue_id"] for c in _cues()])
    return env


def _run(env, cfg=None, **kwargs):
    return translate.process_video(
        env.video, cfg=cfg if cfg is not None else _cfg(), unload=True,
        **kwargs, **_paths(env))


# ---------------------------------------------------------------------------
# 端到端 happy path
# ---------------------------------------------------------------------------


def test_happy_path_end_to_end(env, capsys):
    """单块全译：缓存/审计/指标/抽检/双语 SRT 产物齐备，R3 哈希一致。"""
    env.state["responses"] = [_zh_for(env.all_ids)]
    metrics = _run(env)
    assert metrics["blocks_total"] == 1 and metrics["blocks_cached"] == 0
    assert metrics["llm_calls"] == 1 and metrics["llm_retries"] == 0
    assert metrics["unresolved_cues"] == 0 and metrics["missing_cues"] == 0
    assert metrics["term_hit_rate"] == 1.0  # cue1 含 router -> zh 含 路由器
    assert isinstance(metrics["run_id"], str) and metrics["run_id"]

    cache = json.loads(
        (env.refine / env.video / "translate" / "translation.json")
        .read_text(encoding="utf-8"))
    assert [item["cue_id"] for item in cache["translations"]] == env.all_ids

    audit = json.loads(
        (env.refine / env.video / "translate" / "blocks" / "block_1.json")
        .read_text(encoding="utf-8"))
    assert set(audit) == {"block_no", "cue_ids", "status", "payload",
                          "raw_output", "raw_output_unavailable_reason",
                          "parsed", "violations", "retries",
                          "invalid_applied_ids", "applied"}
    assert audit["status"] == "ok" and audit["retries"] == 0
    assert len(audit["applied"]) == 12 and audit["raw_output"]

    spot = json.loads(
        (env.refine / env.video / "translate" / "spotcheck.json")
        .read_text(encoding="utf-8"))
    assert len(spot) == 12  # spotcheck_size 20 >= 12 -> 全量
    assert set(spot[0]) == {"cue_id", "en_lines", "zh_lines", "terms"}

    bi = env.subtitle / f"{env.video}.srt"
    assert bi.exists() and "路由器转发每个数据包" in bi.read_text(encoding="utf-8")
    assert (env.subtitle / f"{env.video}.en.srt").read_bytes() == env.en_bytes
    assert env.state["unloads"] == [("http://localhost:11434", MODEL)]
    out = capsys.readouterr().out
    assert "R3 en.srt 哈希比对一致" in out


def test_llm_call_contract(env):
    """§11 契约经 _generate kwargs 核对：schema/num_ctx/num_predict/采样。"""
    env.state["responses"] = [_zh_for(env.all_ids)]
    _run(env)
    kwargs = env.state["calls"][0]
    assert kwargs["model"] == MODEL
    assert kwargs["schema"] == translate._load_translation_schema()
    assert kwargs["options"]["num_ctx"] == 4096
    assert kwargs["options"]["num_predict"] == 1500  # num_predict_translate
    assert kwargs["options"]["temperature"] == 0
    assert kwargs["options"]["seed"] == 42
    assert kwargs["keep_alive"] == "5m"
    assert "翻译材料（JSON）" in kwargs["prompt"]  # R10 模板已渲染


def test_second_run_hits_cache_zero_calls(env):
    """断点续跑：第二次运行整块缓存跳过 -> 0 次 LLM 调用，审计不重写。"""
    env.state["responses"] = [_zh_for(env.all_ids)]
    _run(env)
    audit_path = env.refine / env.video / "translate" / "blocks" / "block_1.json"
    audit_after_run1 = audit_path.read_bytes()

    calls_after_run1 = len(env.state["calls"])
    metrics2 = _run(env)
    assert len(env.state["calls"]) == calls_after_run1  # 0 次调用
    assert metrics2["blocks_cached"] == 1 and metrics2["llm_calls"] == 0
    assert metrics2["blocks_translated"] == 0
    assert audit_path.read_bytes() == audit_after_run1  # 缓存块审计不重写


def test_no_check_ready_when_all_cached(env, monkeypatch):
    """全部缓存时连前置检查都不触发（缓存复跑无需 Ollama 在线）。"""
    env.state["responses"] = [_zh_for(env.all_ids)]
    _run(env)

    def _no_ollama(base_url):
        raise AssertionError("check_ready 应被跳过")

    monkeypatch.setattr(oc, "_list_models", _no_ollama)
    metrics = _run(env)
    assert metrics["llm_calls"] == 0


def test_force_reruns_all_blocks(env):
    """--force 清空 translate/ 旧产物后全量重译（缓存失效）。"""
    env.state["responses"] = [_zh_for(env.all_ids), _zh_for(env.all_ids)]
    _run(env)
    metrics = _run(env, force=True)
    assert metrics["blocks_cached"] == 0 and metrics["llm_calls"] == 1
    assert len(env.state["calls"]) == 2


def test_two_blocks_with_narrow_max_cues(env):
    """block_max_cues=6 -> 每句组一块（句组原子），两次调用。"""
    env.state["responses"] = [
        _zh_for(list(range(6))), _zh_for(list(range(6, 12)))]
    metrics = _run(env, cfg=_cfg(translate__block_max_cues=6))
    assert metrics["blocks_total"] == 2 and metrics["llm_calls"] == 2
    assert metrics["blocks_cached"] == 0

# ---------------------------------------------------------------------------
# 压缩阶梯（§10：LLM 压缩重试 -> 机械折行 -> unresolved）
# ---------------------------------------------------------------------------


def test_compress_ladder_feedback_retry(env):
    """压缩重试：反馈指明 cue 超了哪项预算；修正后不再 unresolved。"""
    bad = _zh_for(list(range(6)), {0: "我们\n学习了\n数据现在"})  # en1 -> zh 3 行
    env.state["responses"] = [
        bad, _zh_for(list(range(6))), _zh_for(list(range(6, 12)))]
    metrics = _run(env, cfg=_cfg(translate__block_max_cues=6))
    assert len(env.state["calls"]) == 3  # 块0 首调 + 重试 + 块1
    feedback_prompt = env.state["calls"][1]["prompt"]
    assert "cue 0 [line_budget]" in feedback_prompt  # 反馈指明 cue + 预算
    assert "修正要求" in feedback_prompt  # R10 外置反馈模板已渲染
    audit = json.loads(
        (env.refine / env.video / "translate" / "blocks" / "block_1.json")
        .read_text(encoding="utf-8"))
    assert audit["retries"] == 1 and audit["status"] == "ok"
    applied = {item["cue_id"]: item["zh"] for item in audit["applied"]}
    assert applied[0] == "我们学习了数据"
    assert metrics["compress_retry_blocks"] == 1
    assert metrics["compress_retry_rate"] == 0.5
    assert metrics["unresolved_cues"] == 0


def test_compress_feedback_lists_required_term_zh(env):
    """B 修单：术语违规 cue 在压缩反馈中列出必须出现的译名。"""
    bad = _zh_for(list(range(6)), {1: "转发每个数据包"})  # 缺译名 路由器
    env.state["responses"] = [
        bad, _zh_for(list(range(6))), _zh_for(list(range(6, 12)))]
    metrics = _run(env, cfg=_cfg(translate__block_max_cues=6))
    feedback = env.state["calls"][1]["prompt"]
    assert "必须出现的译名（逐 cue）：" in feedback
    assert "- cue 1: 术语「router」必须使用译名「路由器」" in feedback
    assert metrics["unresolved_cues"] == 0  # 反馈后修正


def test_fold_two_lines_mechanical_step(env):
    """阶梯第 2 步：en1 行 cue 的 zh 3 行 -> 机械折 2 行（不删字）后通过。"""
    bad = _zh_for(
        env.all_ids,
        {0: "一二三四五六七八九十\n一二三四五六七八九十\n一二三四五六七八九十"})
    env.state["responses"] = [dict(bad), dict(bad), dict(bad)]  # 重试 2 次仍坏
    metrics = _run(env)  # 默认 compress_max_retries=2
    assert len(env.state["calls"]) == 3
    audit = json.loads(
        (env.refine / env.video / "translate" / "blocks" / "block_1.json")
        .read_text(encoding="utf-8"))
    assert audit["retries"] == 2 and audit["status"] == "ok"  # 折行后通过
    applied = {item["cue_id"]: item["zh"] for item in audit["applied"]}
    assert applied[0].split("\n") == [
        "一二三四五六七八九十" + "一二三四五",
        "六七八九十" + "一二三四五六七八九十"]
    assert metrics["unresolved_cues"] == 0
    assert metrics["compress_retry_blocks"] == 1


def test_unresolved_when_fold_not_allowed(env, capsys):
    """en2 行 cue 的 zh 2 行：折行不允许（en2 -> zh 恰 1 行）-> unresolved。"""
    bad = _zh_for(env.all_ids, {1: "路由器转发\n每个数据包"})  # en2 -> 需恰 1 行
    env.state["responses"] = [dict(bad), dict(bad), dict(bad)]
    metrics = _run(env)
    assert metrics["unresolved_cues"] == 1
    assert metrics["unresolved_list"] == [1]
    assert metrics["missing_cues"] == 0  # 照常输出：zh 仍在
    assert metrics["zh_merged_over_budget"] == 0
    audit = json.loads(
        (env.refine / env.video / "translate" / "blocks" / "block_1.json")
        .read_text(encoding="utf-8"))
    assert audit["status"] == "unresolved" and audit["retries"] == 2
    out = capsys.readouterr().out
    assert "unresolved" in out
    # 双语 SRT 仍写出：cue1 zh 两行合并为一行，内容完整不截显。
    bi = (env.subtitle / f"{env.video}.srt").read_text(encoding="utf-8")
    assert "路由器转发每个数据包" in bi
    assert "仅显示前" not in out
    assert "合并" in out


# ---------------------------------------------------------------------------
# LLM 不可用降级（R12）
# ---------------------------------------------------------------------------


def test_metrics_count_merged_over_budget(env):
    """A：SRT 合并超字数行写入 translate metrics，内容不截显。"""
    long_zh = "第一行中文内容必须完整保留\n第二行中文内容也不能丢失"
    bad = _zh_for(env.all_ids, {1: long_zh})
    env.state["responses"] = [dict(bad), dict(bad), dict(bad)]
    metrics = _run(env)
    assert metrics["zh_merged_over_budget"] == 1
    bi = (env.subtitle / f"{env.video}.srt").read_text(encoding="utf-8")
    assert "第一行中文内容必须完整保留第二行中文内容也不能丢失" in bi


def test_missing_cue_targeted_recovery(env):
    """A4：主块缺 cue 5 时发单 cue 定向调用，成功写缓存并消除 missing。"""
    bad = _zh_for(list(range(6)))
    del bad["translations"][5]  # 主块响应漏 cue 5
    env.state["responses"] = [
        dict(bad), dict(bad), dict(bad),
        _zh_for([5]),                 # 单 cue 定向调用
        _zh_for(list(range(6, 12))),  # 第二块
    ]
    metrics1 = _run(env, cfg=_cfg(translate__block_max_cues=6))
    assert metrics1["missing_cues"] == 0 and metrics1["llm_calls"] == 5
    cache = json.loads(
        (env.refine / env.video / "translate" / "translation.json")
        .read_text(encoding="utf-8"))
    zh_by_id = {item["cue_id"]: item["zh"] for item in cache["translations"]}
    assert zh_by_id[5] == "就在这之后" and zh_by_id[0]

    metrics2 = _run(env, cfg=_cfg(translate__block_max_cues=6))
    assert metrics2["llm_calls"] == 0  # 块收敛：0 次调用
    assert metrics2["missing_cues"] == 0


def test_missing_cue_targeted_failure_cached_as_empty(env):
    """A4：定向调用仍失败才缓存空串；第二次运行 0 调用。"""
    bad = _zh_for(list(range(6)))
    del bad["translations"][5]
    empty = {"translations": []}  # 单 cue 定向响应仍漏
    env.state["responses"] = [
        dict(bad), dict(bad), dict(bad),
        dict(empty), dict(empty), dict(empty),  # 定向调用 1 首调 + 2 重试
        _zh_for(list(range(6, 12)))]
    metrics1 = _run(env, cfg=_cfg(translate__block_max_cues=6))
    assert metrics1["missing_cues"] == 1 and metrics1["llm_calls"] == 7
    cache = json.loads(
        (env.refine / env.video / "translate" / "translation.json")
        .read_text(encoding="utf-8"))
    zh_by_id = {item["cue_id"]: item["zh"] for item in cache["translations"]}
    assert zh_by_id[5] == ""

    metrics2 = _run(env, cfg=_cfg(translate__block_max_cues=6))
    assert metrics2["llm_calls"] == 0
    assert metrics2["missing_cues"] == 1
    assert metrics2["unresolved_list"] == [5]


def test_invalid_content_cue_targeted_recovery_success(env):
    """A2：content_valid 无效 cue 走单 cue 补译，成功后才写缓存。"""
    bad = _zh_for(env.all_ids, {1: "缺失"})
    env.state["responses"] = [dict(bad), dict(bad), dict(bad), _zh_for([1])]
    metrics = _run(env)
    assert metrics["invalid_cues"] == 0
    assert metrics["missing_empty"] == 0
    assert metrics["invalid_content"] == 0
    cache = json.loads(
        (env.refine / env.video / "translate" / "translation.json")
        .read_text(encoding="utf-8"))
    zh = {item["cue_id"]: item["zh"] for item in cache["translations"]}
    assert zh[1] == "路由器转发每个数据包"


def test_invalid_content_cue_targeted_failure_caches_empty_only(env):
    """A2：补译仍无效 -> 空串缓存，垃圾串不得进入 translation.json/.srt。"""
    bad = _zh_for(env.all_ids, {1: "缺失"})
    bad_one = {"translations": [{"cue_id": 1, "zh": "缺失"}]}
    env.state["responses"] = [
        dict(bad), dict(bad), dict(bad),
        dict(bad_one), dict(bad_one), dict(bad_one),
    ]
    metrics = _run(env)
    assert metrics["invalid_cues"] == 1
    assert metrics["missing_empty"] == 1
    assert metrics["invalid_content"] == 1
    cache_text = (
        env.refine / env.video / "translate" / "translation.json"
    ).read_text(encoding="utf-8")
    assert "缺失" not in cache_text
    cache = json.loads(cache_text)
    zh = {item["cue_id"]: item["zh"] for item in cache["translations"]}
    assert zh[1] == ""
    bi = (env.subtitle / f"{env.video}.srt").read_text(encoding="utf-8")
    assert "缺失" not in bi
    assert "the router forwards" in bi  # 仅英文保底


def test_llm_error_does_not_cache_empty(env):
    """OllamaError 块不缓存空串：修复服务后重跑应真重试。"""
    boom = httpx.ConnectError("boom")
    env.state["responses"] = [boom, boom, boom]
    metrics = _run(env)
    assert metrics["unresolved_cues"] == 12
    import json
    cache = json.loads(
        (env.refine / env.video / "translate" / "translation.json")
        .read_text(encoding="utf-8"))
    assert cache["translations"] == []  # error 块不入缓存（下次真重试）


def test_llm_error_degrades_without_crash(env):
    """OllamaError：整块 error，全部漏译，SRT 照写（en-only），不崩溃。"""
    boom = httpx.ConnectError("boom")
    env.state["responses"] = [boom, boom, boom]  # 首调 1+max_retries 次
    metrics = _run(env)
    assert metrics["llm_calls"] == 3 and metrics["llm_retries"] == 2
    assert metrics["unresolved_cues"] == 12 and metrics["missing_cues"] == 12
    audit = json.loads(
        (env.refine / env.video / "translate" / "blocks" / "block_1.json")
        .read_text(encoding="utf-8"))
    assert audit["status"] == "error" and audit["applied"] == []
    assert audit["raw_output"] == []
    assert "raw_output_unavailable_reason" in audit
    cache = json.loads(
        (env.refine / env.video / "translate" / "translation.json")
        .read_text(encoding="utf-8"))
    assert cache["translations"] == []  # 空译不入缓存（下次重试）
    bi = (env.subtitle / f"{env.video}.srt").read_text(encoding="utf-8")
    assert "we studied data" in bi  # 双语 SRT 照写（英文层保底）
    assert (env.refine / env.video / "translate" / "metrics.json").exists()


# ---------------------------------------------------------------------------
# Stage 4 双语分支助手
# ---------------------------------------------------------------------------


def test_stage4_helper_writes_from_cache(env):
    """write_bilingual_srt_for_video：读 cues.json + 缓存写双语 SRT。"""
    env.state["responses"] = [_zh_for(env.all_ids)]
    _run(env)
    path = translate.write_bilingual_srt_for_video(
        env.video, cfg=_cfg(), refine_dir=env.refine, subtitle_dir=env.subtitle)
    assert path == env.subtitle / f"{env.video}.srt"
    assert "路由器转发每个数据包" in path.read_text(encoding="utf-8")


def test_stage4_helper_missing_cache_raises(env):
    """translation.json 缺失 -> FileNotFoundError（R12 降级由调用方处理）。"""
    with pytest.raises(FileNotFoundError):
        translate.write_bilingual_srt_for_video(
            env.video, cfg=_cfg(), refine_dir=env.refine,
            subtitle_dir=env.subtitle)


def test_stage4_unload_model(env):
    """unload_model 显式卸载（§11：翻译是最后一个 Ollama 阶段）。"""
    translate.unload_model(_cfg())
    assert env.state["unloads"] == [("http://localhost:11434", MODEL)]
