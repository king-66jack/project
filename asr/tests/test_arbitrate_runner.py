"""pipeline.arbitrate M10 runner 单测（mock HTTP，全离线，§12）。

覆盖：端到端裁决写回（renumber / 分区写回 / unresolved / 审计 / 抽检）、
llm edit §6 门（接受 / 相似度拒 / 挤掉既有保护）、语义门拒绝 -> unresolved、
重试与重试耗尽（OllamaError 转终态，首调/重试超时契约）、断点续跑
（metrics 存在跳过 / --force 重裁 / 全未解决不落断点）、无 flag 零调用、
轮间重建（nlp_b.build_flags 活态句界）、签名去重、原子 span 守卫、
punct 流（R5 门）、§8.3 顺序、ollama_client 契约（请求体 / 超时 /
重试 / 卸载 / 前置检查）。

不依赖 GPU / 真实 Ollama / 真实视频数据；HTTP 交互经 monkeypatch 替换
oc._generate / oc._list_models / oc._unload（或 httpx.post）。
"""

import json

import httpx
import pytest

from pipeline import arbitrate
from pipeline import ollama_client as oc
from pipeline.config import load_config

VIDEO = "test_video"

CFG = load_config()  # 真实 config.yaml（R9：llm.* / nlp.* 阈值）


# ---------------------------------------------------------------------------
# 环境（render_units 前置齐全：full.json + chunk_0000.json + chunks 标注 +
# edits / annotations / flags）
# ---------------------------------------------------------------------------


def _words(texts):
    words = []
    for k, text in enumerate(texts):
        gs = 100.0 + k * 0.5
        words.append({
            "text": text,
            "start_time": 0.1,
            "end_time": 0.6,
            "global_start_time": gs,
            "global_end_time": gs + 0.5,
        })
    return words


def _annotations(texts, sids, puncts=None, matches=None):
    transcription = " ".join(texts)
    spans = []
    pos = 0
    for t in texts:
        spans.append([pos, pos + len(t)])
        pos += len(t) + 1
    anns = []
    for k, text in enumerate(texts):
        match = matches[k] if matches else "exact"
        anns.append({
            "idx": k + 1,
            "text": text,
            "asr_span": None if match == "fallback" else spans[k],
            "punct_after": puncts[k] if puncts else "",
            "match": match,
            "sentence_id": sids[k],
        })
    return anns


def make_env(tmp_path, *, texts, sids, puncts=None, matches=None,
             edits=None, flags=None, rejected=None):
    """构建完整临时 alignment/refine 环境，返回 (alignment_dir, refine_dir)。"""
    alignment = tmp_path / "alignment" / VIDEO
    refine = tmp_path / "refine" / VIDEO
    alignment.mkdir(parents=True)
    (refine / "chunks").mkdir(parents=True)
    words = _words(texts)
    anns = _annotations(texts, sids, puncts, matches)
    transcription = " ".join(texts)
    (alignment / "full.json").write_text(json.dumps(
        {"video_name": VIDEO, "language": "en", "languages": ["en"],
         "words": words}, ensure_ascii=False), encoding="utf-8")
    (alignment / "chunk_0000.json").write_text(json.dumps(
        {"video_name": VIDEO, "chunk_name": "chunk_0000", "language": "en",
         "chunk_start_seconds": 0.0, "transcription": transcription,
         "words": words}, ensure_ascii=False), encoding="utf-8")
    (refine / "chunks" / "chunk_0000.json").write_text(json.dumps(
        {"annotations": anns,
         "stats": {"exact": len(texts), "fuzzy": 0, "fallback": 0}},
        ensure_ascii=False), encoding="utf-8")
    (refine / "edits.json").write_text(json.dumps(
        edits or [], ensure_ascii=False), encoding="utf-8")
    (refine / "annotations.json").write_text(json.dumps(
        anns, ensure_ascii=False), encoding="utf-8")
    (refine / "flags.json").write_text(json.dumps(
        flags or [], ensure_ascii=False), encoding="utf-8")
    if rejected is not None:
        (refine / "rejected.json").write_text(json.dumps(
            rejected, ensure_ascii=False), encoding="utf-8")
    return alignment, refine


def run(tmp_path, **kwargs):
    kwargs.setdefault("force", True)
    return arbitrate.process_video(
        VIDEO, alignment_dir=tmp_path / "alignment",
        refine_dir=tmp_path / "refine", **kwargs)


def refine_dir_of(tmp_path):
    return tmp_path / "refine" / VIDEO


def llm_dir_of(tmp_path):
    return tmp_path / "refine" / VIDEO / "llm"


def read_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def disk_sids(tmp_path):
    return [a["sentence_id"]
            for a in read_json(refine_dir_of(tmp_path) / "annotations.json")]


def task_paths(tmp_path, prefix):
    return sorted((llm_dir_of(tmp_path) / "tasks").glob(f"{prefix}_*.json"))


# ---------------------------------------------------------------------------
# LLM mock（薄函数替换，§12 同款）
# ---------------------------------------------------------------------------


def install_llm(monkeypatch, responder):
    """替换 oc._generate / _list_models / _unload；返回 (calls, unloads)。"""
    calls: list[dict] = []
    unloads: list[str] = []

    def fake_generate(**kwargs):
        payload = json.loads(
            kwargs["prompt"].split("仲裁材料（JSON）：", 1)[1])
        calls.append({
            "payload": payload,
            "timeout": kwargs["timeout"],
            "options": kwargs["options"],
            "schema": kwargs["schema"],
            "keep_alive": kwargs["keep_alive"],
        })
        result = responder(payload, calls)
        return result if isinstance(result, str) else json.dumps(result)

    def fake_list_models(base_url):
        return [CFG["llm"]["model"]]

    def fake_unload(base_url, model):
        unloads.append(model)

    monkeypatch.setattr(oc, "_generate", fake_generate)
    monkeypatch.setattr(oc, "_list_models", fake_list_models)
    monkeypatch.setattr(oc, "_unload", fake_unload)
    return calls, unloads


def responder_of(**by_type):
    """payload.flag_type -> dict | callable(payload, calls)。"""

    def responder(payload, calls):
        item = by_type.get(payload["flag_type"])
        if item is None:
            raise AssertionError(
                f"unexpected flag_type: {payload['flag_type']}")
        if callable(item):
            return item(payload, calls)
        return item

    return responder


def keep_ends(payload, calls):
    """边界类保持现状：只回已有句末（target 末位）。"""
    return {"sentence_ends": [payload["target_span"][1]]}


# ---------------------------------------------------------------------------
# 环境数据
# ---------------------------------------------------------------------------


def glossary_flag(span, raw, term):
    return {
        "type": "glossary_ambiguous", "sentence_id": None,
        "word_span": list(span), "context": "ctx",
        "evidence": f"'{raw}' ≈ '{term}' (score 0.95, tier B, term '{term}')",
    }


def boundary_flag(span, ftype="long_run_on"):
    return {"type": ftype, "sentence_id": None, "word_span": list(span),
            "context": "ctx", "evidence": "e: boundary"}


def punct_flag(span, evidence):
    return {"type": "unmapped_region", "sentence_id": 0,
            "word_span": list(span), "context": "ctx", "evidence": evidence}


TEXTS_A = ["We", "send", "conestion", "into", "the", "network",
           "and", "it", "travels", "far", "Next", "we", "talk"]
SIDS_A = [0] * 10 + [1] * 3


# ---------------------------------------------------------------------------
# 端到端
# ---------------------------------------------------------------------------


def test_end_to_end_reject_and_boundary_split(tmp_path, monkeypatch):
    make_env(tmp_path, texts=TEXTS_A, sids=SIDS_A, flags=[
        glossary_flag((2, 2), "conestion", "congestion"),
        boundary_flag((0, 9)),
    ])
    calls, unloads = install_llm(monkeypatch, responder_of(
        glossary_ambiguous={"verdict": "reject"},
        long_run_on={"sentence_ends": [5, 9]},
        case_conflict=keep_ends,  # 轮间重建：新句以 "and" 小写开头
    ))
    summary = run(tmp_path)

    # D1/D2：新句首 "and" 在 allowlist，且是仲裁自插句界 -> 不再产
    # case_conflict（修复前 3 flag / 3 调用）。
    assert summary["flag_total"] == 2
    assert summary["resolved_total"] == 2
    assert summary["status_counts"] == {"applied": 1, "rejected": 1}
    assert summary["passes"] == 2
    assert summary["llm_calls"] == 2 and summary["llm_retries"] == 0
    assert summary["sentence_total_before"] == 2
    assert summary["sentence_total_after"] == 3
    assert unloads == []                     # 默认保温（卡片 I）

    assert disk_sids(tmp_path) == [0] * 6 + [1] * 4 + [2] * 3  # 重编号
    assert read_json(refine_dir_of(tmp_path) / "edits.json") == []
    assert read_json(llm_dir_of(tmp_path) / "unresolved.json") == []

    # 审计（F）：payload / raw_output / parsed / gate_result / applied
    assert len(task_paths(tmp_path, "*")) == 2
    record = read_json(task_paths(tmp_path, "long_run_on")[0])
    for key in ("payload", "raw_output", "parsed", "gate_result", "applied"):
        assert key in record
    assert record["payload"]["flag_type"] == "long_run_on"
    assert record["gate_result"] == {"ok": True, "reason": ""}
    assert record["parsed"] == {"sentence_ends": [5, 9]}
    assert record["applied"]["inserted"] == [5]
    glossary_record = read_json(task_paths(tmp_path, "glossary_ambiguous")[0])
    assert glossary_record["parsed"] == {"verdict": "reject"}
    assert glossary_record["applied"] == {"verdict": "reject"}

    # 抽检（H）：applied 优先、before != after、含句界标记
    spot = read_json(llm_dir_of(tmp_path) / "spotcheck.json")
    assert len(spot) == 2                     # 全部已裁决 flag（<= 20）
    assert spot[0]["status"] == "applied"
    assert spot[0]["before"] != spot[0]["after"]
    assert "|" in spot[0]["after"]
    for entry in spot:
        for key in ("flag_id", "type", "word_span", "window_span",
                    "before", "after"):
            assert key in entry


def test_glossary_accept_writes_llm_edit(tmp_path, monkeypatch):
    make_env(tmp_path, texts=TEXTS_A, sids=SIDS_A,
             flags=[glossary_flag((2, 2), "conestion", "congestion")])
    calls, unloads = install_llm(
        monkeypatch, responder_of(glossary_ambiguous={"verdict": "accept"}))
    summary = run(tmp_path, unload_at_end=True)

    assert summary["status_counts"] == {"applied": 1}
    assert summary["edit_accepted"] == 1
    assert summary["llm_calls"] == 1
    assert summary["passes"] == 2            # 有覆写 -> 轮间重建（无新 flag）
    assert unloads == [CFG["llm"]["model"]]  # 显式卸载（I）
    assert read_json(refine_dir_of(tmp_path) / "edits.json") == [{
        "op": "replace", "span": [2, 2], "text": "congestion",
        "source": "llm", "reason": "llm:glossary:congestion",
    }]
    spot = read_json(llm_dir_of(tmp_path) / "spotcheck.json")
    assert "congestion" in spot[0]["after"]


def test_glossary_far_surface_rejected_and_partition_preserved(
        tmp_path, monkeypatch):
    pre_rejected = [{"op": "delete", "span": [1, 1], "source": "nlp",
                     "reason": "filler:um", "reject_reason": "similarity: x"}]
    make_env(tmp_path, texts=TEXTS_A, sids=SIDS_A,
             flags=[glossary_flag(
                 (2, 2), "conestion", "Congestion Control Router")],
             rejected=pre_rejected)
    install_llm(monkeypatch, responder_of(
        glossary_ambiguous={"verdict": "accept"}))
    summary = run(tmp_path)

    assert summary["status_counts"] == {"edit_rejected": 1}
    assert summary["edit_rejected"] == 1
    assert summary["resolved_total"] == 1
    rejected = read_json(refine_dir_of(tmp_path) / "rejected.json")
    assert len(rejected) == 2
    assert rejected[0]["source"] == "nlp"    # 分区：非 llm 保留
    assert rejected[1]["source"] == "llm"
    assert "similarity" in rejected[1]["reject_reason"]
    assert read_json(refine_dir_of(tmp_path) / "edits.json") == []
    assert read_json(llm_dir_of(tmp_path) / "unresolved.json") == []


def test_gate_rejected_goes_unresolved_without_metrics(tmp_path, monkeypatch):
    make_env(tmp_path, texts=TEXTS_A, sids=SIDS_A, flags=[boundary_flag((0, 9))])
    install_llm(monkeypatch, responder_of(long_run_on={"sentence_ends": [12]}))
    summary = run(tmp_path)

    assert summary["status_counts"] == {"gate_rejected": 1}
    unresolved = read_json(llm_dir_of(tmp_path) / "unresolved.json")
    assert len(unresolved) == 1
    assert unresolved[0]["reason"].startswith("gate_rejected: index_out_of_span")
    assert unresolved[0]["word_span"] == [0, 9]
    assert not (llm_dir_of(tmp_path) / "metrics.json").exists()  # 全未解决不落断点
    assert disk_sids(tmp_path) == SIDS_A                          # 状态未被污染


# ---------------------------------------------------------------------------
# 重试 / 断点续跑 / 无 flag
# ---------------------------------------------------------------------------


def test_retry_then_success_and_timeout_contract(tmp_path, monkeypatch):
    make_env(tmp_path, texts=TEXTS_A, sids=SIDS_A,
             flags=[glossary_flag((2, 2), "conestion", "congestion")])

    def responder(payload, calls):
        if len(calls) == 1:
            raise httpx.ConnectError("boom")
        return {"verdict": "accept"}

    calls, _ = install_llm(monkeypatch, responder)
    summary = run(tmp_path)

    assert summary["llm_calls"] == 2
    assert summary["llm_retries"] == 1
    assert summary["status_counts"] == {"applied": 1}
    assert calls[0]["timeout"] == float(CFG["llm"]["timeout_first"])   # 首调 120
    assert calls[1]["timeout"] == float(CFG["llm"]["timeout_normal"])  # 重试 60
    assert read_json(refine_dir_of(tmp_path) / "edits.json")[0]["source"] == "llm"


def test_retry_exhaustion_llm_failed(tmp_path, monkeypatch):
    make_env(tmp_path, texts=TEXTS_A, sids=SIDS_A,
             flags=[glossary_flag((2, 2), "conestion", "congestion")])

    def responder(payload, calls):
        raise httpx.ConnectError("down")

    calls, _ = install_llm(monkeypatch, responder)
    summary = run(tmp_path)

    assert summary["llm_calls"] == CFG["llm"]["max_retries"] + 1
    assert summary["llm_retries"] == CFG["llm"]["max_retries"]
    assert summary["status_counts"] == {"llm_failed": 1}
    unresolved = read_json(llm_dir_of(tmp_path) / "unresolved.json")
    assert unresolved[0]["reason"].startswith("llm_failed")
    assert not (llm_dir_of(tmp_path) / "metrics.json").exists()
    record = read_json(task_paths(tmp_path, "glossary_ambiguous")[0])
    assert record["raw_output"] is None and record["parsed"] is None


def test_json_decode_error_keeps_raw_output_and_position(tmp_path, monkeypatch):
    """C1：JSON 解析失败也必须落盘 raw_output + 错误位置 + 尝试次数。"""
    make_env(tmp_path, texts=TEXTS_A, sids=SIDS_A,
             flags=[glossary_flag((2, 2), "conestion", "congestion")])

    def responder(payload, calls):
        return '{"verdict": "accept"'  # 缺右括号

    install_llm(monkeypatch, responder)
    summary = run(tmp_path)
    assert summary["status_counts"] == {"llm_failed": 1}
    record = read_json(task_paths(tmp_path, "glossary_ambiguous")[0])
    assert record["raw_output"] == '{"verdict": "accept"'
    assert record["raw_output_unavailable_reason"] is None
    assert record["error_detail"]["attempts"] == CFG["llm"]["max_retries"] + 1
    assert record["error_detail"]["position"]["pos"] > 0
    assert "json_decode_error" in record["error_detail"]["error"]


def test_resume_skip_and_force(tmp_path, monkeypatch):
    make_env(tmp_path, texts=TEXTS_A, sids=SIDS_A,
             flags=[glossary_flag((2, 2), "conestion", "congestion")])
    calls, _ = install_llm(monkeypatch, responder_of(
        glossary_ambiguous={"verdict": "reject"}))

    first = run(tmp_path)
    assert first["llm_calls"] == 1
    assert (llm_dir_of(tmp_path) / "metrics.json").exists()
    second = run(tmp_path, force=False)
    assert second == {}
    assert len(calls) == 1                    # 断点续跑零调用
    third = run(tmp_path, force=True)
    assert third["llm_calls"] == 1
    assert len(calls) == 2
    assert len(task_paths(tmp_path, "*")) == 1  # --force 清空旧审计后重写


def test_no_flags_zero_metrics(tmp_path, monkeypatch):
    make_env(tmp_path, texts=TEXTS_A, sids=SIDS_A, flags=[])
    calls, unloads = install_llm(monkeypatch, responder_of())
    summary = run(tmp_path, unload_at_end=True)

    assert summary["flag_total"] == 0
    assert summary["passes"] == 0
    assert calls == [] and unloads == []      # 零调用不触 LLM
    assert (llm_dir_of(tmp_path) / "metrics.json").exists()
    assert read_json(llm_dir_of(tmp_path) / "unresolved.json") == []
    assert read_json(llm_dir_of(tmp_path) / "spotcheck.json") == []
    assert disk_sids(tmp_path) == SIDS_A


def test_length_mismatch_raises(tmp_path, monkeypatch):
    make_env(tmp_path, texts=TEXTS_A, sids=SIDS_A, flags=[])
    path = refine_dir_of(tmp_path) / "annotations.json"
    anns = read_json(path)
    anns.pop()
    path.write_text(json.dumps(anns, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="长度不一致"):
        run(tmp_path)


def test_unknown_flag_type_raises(tmp_path, monkeypatch):
    make_env(tmp_path, texts=TEXTS_A, sids=SIDS_A, flags=[
        {"type": "weird", "word_span": [0, 1], "evidence": "e"}])
    install_llm(monkeypatch, responder_of())
    with pytest.raises(ValueError, match="未知/非法条目"):
        run(tmp_path)


# ---------------------------------------------------------------------------
# 轮间重建 / 签名去重 / 原子 span / punct / 顺序
# ---------------------------------------------------------------------------


def test_pass2_skips_self_inserted_case_conflict(tmp_path, monkeypatch):
    """D2：仲裁自己插入的句界起点不产 case_conflict，轮间重建零新调用。

    [5,10] 插入后新句以 "and" 开头；即使 "and" 不在 allowlist，自插句界
    也必须跳过。这里同时验证 allowlist 与 D2 的组合不会引入重复调用。
    """
    texts = ["We", "send", "it", "into", "the", "network", "and", "it",
             "travels", "far", "today", "Next", "we", "talk"]
    make_env(tmp_path, texts=texts, sids=[0] * 11 + [1] * 3,
             flags=[boundary_flag((0, 10))])
    install_llm(monkeypatch, responder_of(
        long_run_on={"sentence_ends": [5, 10]},
        case_conflict=keep_ends,   # 若 D2 失效则会触发的新 flag
    ))
    summary = run(tmp_path)

    assert summary["passes"] == 2
    assert summary["llm_calls"] == 1
    assert summary["status_counts"] == {"applied": 1}
    assert disk_sids(tmp_path) == [0] * 6 + [1] * 5 + [2] * 3
    assert task_paths(tmp_path, "case_conflict") == []


def test_duplicate_signature_processed_once(tmp_path, monkeypatch):
    flag = glossary_flag((2, 2), "conestion", "congestion")
    make_env(tmp_path, texts=TEXTS_A, sids=SIDS_A, flags=[flag, dict(flag)])
    calls, _ = install_llm(monkeypatch, responder_of(
        glossary_ambiguous={"verdict": "reject"}))
    summary = run(tmp_path)
    assert summary["llm_calls"] == 1
    assert len(task_paths(tmp_path, "*")) == 1


def test_atomic_span_guard_blocks_boundary_cut(tmp_path, monkeypatch):
    make_env(tmp_path, texts=TEXTS_A, sids=SIDS_A, flags=[
        glossary_flag((2, 2), "conestion", "congestion"),
        boundary_flag((0, 9)),
    ])
    install_llm(monkeypatch, responder_of(
        glossary_ambiguous={"verdict": "accept"},
        long_run_on={"sentence_ends": [2, 9]},   # 切进本轮新原子 span [2,3)
    ))
    summary = run(tmp_path)

    assert summary["status_counts"] == {"applied": 1, "gate_rejected": 1}
    unresolved = read_json(llm_dir_of(tmp_path) / "unresolved.json")
    assert "cuts_atomic_span" in unresolved[0]["reason"]
    assert disk_sids(tmp_path) == SIDS_A
    assert read_json(refine_dir_of(tmp_path) / "edits.json")[0]["source"] == "llm"
    assert (llm_dir_of(tmp_path) / "metrics.json").exists()  # 部分解决仍落断点


def test_punct_apply_updates_annotations(tmp_path, monkeypatch):
    texts = ["say", "hello", "to", "the", "server", "next"]
    matches = ["exact", "fallback", "exact", "exact", "exact", "exact"]
    make_env(tmp_path, texts=texts, sids=[0] * 6, matches=matches,
             flags=[punct_flag((0, 5), "fallback 词: idx=1 'hello'")])
    install_llm(monkeypatch, responder_of(
        unmapped_region={"punct_assign": [{"idx": 2, "p": ","}]},
        case_conflict=keep_ends,  # 重建：句首 'say' 小写（初始无此 flag）
    ))
    summary = run(tmp_path)

    assert summary["status_counts"] == {"applied": 1, "kept": 1}
    assert summary["llm_calls"] == 2
    assert summary["passes"] == 2             # 重建同签名去重，零新调用
    anns = read_json(refine_dir_of(tmp_path) / "annotations.json")
    assert anns[2]["punct_after"] == ","
    assert anns[1]["punct_after"] == ""        # fallback 词未被赋标点


def test_punct_gate_rejects_fallback_target(tmp_path, monkeypatch):
    texts = ["say", "hello", "to", "the", "server", "next"]
    matches = ["exact", "fallback", "exact", "exact", "exact", "exact"]
    make_env(tmp_path, texts=texts, sids=[0] * 6, matches=matches,
             flags=[punct_flag((0, 5), "fallback 词: idx=1 'hello'")])
    install_llm(monkeypatch, responder_of(
        unmapped_region={"punct_assign": [{"idx": 1, "p": "."}]}))
    summary = run(tmp_path)

    assert summary["status_counts"] == {"gate_rejected": 1}
    unresolved = read_json(llm_dir_of(tmp_path) / "unresolved.json")
    assert "fallback_word_untouchable" in unresolved[0]["reason"]
    anns = read_json(refine_dir_of(tmp_path) / "annotations.json")
    assert all(a["punct_after"] == "" for a in anns)
    assert not (llm_dir_of(tmp_path) / "metrics.json").exists()


def test_preserved_nlp_edit_and_llm_edit_append(tmp_path, monkeypatch):
    texts = ["We", "send", "um", "into", "the", "network", "and", "it",
             "travels", "far", "today", "soon", "about", "the", "data",
             "flow", "models", "Next", "we", "talk"]
    make_env(tmp_path, texts=texts, sids=[0] * 17 + [1] * 3,
             edits=[{"op": "delete", "span": [2, 2], "source": "nlp",
                     "reason": "filler:um"}],
             flags=[glossary_flag((3, 3), "into", "Into")])
    install_llm(monkeypatch, responder_of(
        glossary_ambiguous={"verdict": "accept"}))
    summary = run(tmp_path)

    assert summary["edit_accepted"] == 1
    edits = read_json(refine_dir_of(tmp_path) / "edits.json")
    assert [(e["source"], tuple(e["span"])) for e in edits] == [
        ("nlp", (2, 2)), ("llm", (3, 3))]      # 既有 nlp 保留 + llm 追加


def test_eviction_guard_rejects_new_edit(tmp_path, monkeypatch):
    texts = ["We", "send", "um", "um", "into", "the", "network", "and", "it",
             "travels", "far", "today", "soon", "about", "the", "data",
             "flow", "Next", "we", "talk"]
    make_env(tmp_path, texts=texts, sids=[0] * 17 + [1] * 3,
             edits=[{"op": "delete", "span": [3, 3], "source": "nlp",
                     "reason": "filler:um"}],
             flags=[glossary_flag((2, 3), "um um", "Um Um")])
    install_llm(monkeypatch, responder_of(
        glossary_ambiguous={"verdict": "accept"}))
    summary = run(tmp_path)

    assert summary["status_counts"] == {"edit_rejected": 1}
    rejected = read_json(refine_dir_of(tmp_path) / "rejected.json")
    assert rejected[0]["source"] == "llm"
    assert "挤掉既有补丁" in rejected[0]["reject_reason"]
    edits = read_json(refine_dir_of(tmp_path) / "edits.json")
    assert [(e["source"], tuple(e["span"])) for e in edits] == [("nlp", (3, 3))]


def test_cross_sentence_edit_rejected(tmp_path, monkeypatch):
    """跨句守卫：glossary span 横跨句末 -> 保守拒入 rejected.json（R7）。"""
    texts = ["We", "keep", "control", "Now", "we", "talk", "about", "the",
             "data", "flow", "and", "the", "pipes", "that", "move",
             "packets", "through", "Next", "we", "talk"]
    make_env(tmp_path, texts=texts, sids=[0] * 3 + [1] * 17,
             flags=[glossary_flag((2, 3), "control now", "Control Plane")])
    install_llm(monkeypatch, responder_of(
        glossary_ambiguous={"verdict": "accept"}))
    summary = run(tmp_path)

    assert summary["status_counts"] == {"edit_rejected": 1}
    assert summary["resolved_total"] == 1
    rejected = read_json(refine_dir_of(tmp_path) / "rejected.json")
    assert rejected[0]["source"] == "llm"
    assert "跨句" in rejected[0]["reject_reason"]
    assert read_json(refine_dir_of(tmp_path) / "edits.json") == []


def test_order_8_3(tmp_path, monkeypatch):
    make_env(tmp_path, texts=TEXTS_A, sids=SIDS_A, flags=[
        boundary_flag((0, 9), "long_run_on"),
        glossary_flag((2, 2), "conestion", "congestion"),
        punct_flag((0, 5), "fallback 词: idx=0 'We'"),
        boundary_flag((10, 12), "case_conflict"),
        boundary_flag((10, 12), "tiny_sentence"),
    ])
    calls, _ = install_llm(monkeypatch, responder_of(
        glossary_ambiguous={"verdict": "reject"},
        unmapped_region={"punct_assign": []},
        long_run_on=keep_ends,
        case_conflict=keep_ends,
        tiny_sentence=keep_ends,
    ))
    summary = run(tmp_path)

    assert [c["payload"]["flag_type"] for c in calls] == [
        "glossary_ambiguous", "unmapped_region",
        "long_run_on", "case_conflict", "tiny_sentence"]  # §8.3 顺序
    assert summary["passes"] == 1               # 无覆写 -> 不进位
    assert summary["status_counts"] == {"kept": 4, "rejected": 1}


# ---------------------------------------------------------------------------
# ollama_client 契约（§11）
# ---------------------------------------------------------------------------


def test_chat_json_request_contract(monkeypatch):
    posts: list[dict] = []

    def fake_post(url, json=None, timeout=None):
        posts.append({"url": url, "json": json, "timeout": timeout})

        class _Resp:
            def raise_for_status(self):
                return None

            def json(self):
                return {"response": '{"verdict": "reject"}'}

        return _Resp()

    monkeypatch.setattr(oc.httpx, "post", fake_post)
    client = oc.OllamaClient(CFG)
    schema = {
        "type": "object",
        "properties": {"verdict": {"enum": ["accept", "reject"]}},
        "required": ["verdict"], "additionalProperties": False,
    }
    obj, raw = client.chat_json("PROMPT", schema)
    assert obj == {"verdict": "reject"}
    assert raw == '{"verdict": "reject"}'

    assert posts[0]["url"] == CFG["llm"]["base_url"] + "/api/generate"
    body = posts[0]["json"]
    assert body["model"] == CFG["llm"]["model"]
    assert body["format"] == schema            # format 直传 JSON Schema
    assert body["stream"] is False
    assert body["keep_alive"] == CFG["llm"]["keep_alive"]
    assert body["options"] == {
        "num_ctx": CFG["llm"]["num_ctx"],
        "temperature": CFG["llm"]["temperature"],
        "seed": CFG["llm"]["seed"],
        "num_predict": CFG["llm"]["num_predict_arbitrate"]}
    assert posts[0]["timeout"] == float(CFG["llm"]["timeout_first"])

    client.chat_json("PROMPT2", schema)
    assert posts[1]["timeout"] == float(CFG["llm"]["timeout_normal"])


def test_chat_json_retries_parse_failures(monkeypatch):
    responses = ["not json", "[1, 2]", '{"sentence_ends": [3]}']
    posts: list[str] = []

    def fake_post(url, json=None, timeout=None):
        posts.append(timeout)

        class _Resp:
            def raise_for_status(self):
                return None

            def json(self):
                return {"response": responses[len(posts) - 1]}

        return _Resp()

    monkeypatch.setattr(oc.httpx, "post", fake_post)
    client = oc.OllamaClient(CFG)
    obj, raw = client.chat_json("P", {"type": "object"})
    assert obj == {"sentence_ends": [3]}
    assert raw == '{"sentence_ends": [3]}'
    assert client.calls == 3 and client.retries == 2

    responses.extend(["bad"] * 10)
    with pytest.raises(oc.OllamaError):
        client.chat_json("P2", {"type": "object"})
    assert client.calls == 6                   # 3 + (max_retries + 1)


def test_check_ready_guards(monkeypatch):
    placeholder = {"llm": {"model": "FILL_ME_OLLAMA_TAG",
                           "base_url": "http://localhost:11434"}}
    with pytest.raises(RuntimeError, match="占位符"):
        oc.check_ready(placeholder)

    cfg = {"llm": {"model": "m1", "base_url": "http://x"}}

    def unreachable(base_url):
        raise httpx.ConnectError("no")

    monkeypatch.setattr(oc, "_list_models", unreachable)
    with pytest.raises(RuntimeError, match="不可达"):
        oc.check_ready(cfg)

    monkeypatch.setattr(oc, "_list_models", lambda base_url: ["other"])
    with pytest.raises(RuntimeError, match="未拉取"):
        oc.check_ready(cfg)

    monkeypatch.setattr(oc, "_list_models", lambda base_url: ["m1"])
    oc.check_ready(cfg)  # 通过不抛
