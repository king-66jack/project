"""prompt 预算 guard 单测（Part 0，全离线）。

覆盖：estimate_tokens 的分语种保守口径（CJK 1.0 token/字 + 其余
2.3 字符/token、向上取整）、assert_budget 的抛错与返回值、以及边界仲裁
prompt 的预算回归——真实形态 fixture（62 词长句 + 前后句 + 等级候选 +
compact 注入）必须同时满足字符数 tripwire 与估算 token ≤ llm.max_prompt_tokens；
M10a 的 10512 字符膨胀形态在本 guard 下必然失败。

不依赖 GPU / Ollama / 网络；cfg 一律真实 config.yaml（R9）。
"""

import pytest

from pipeline import arbitrate, payload
from pipeline.config import SCRIPT_DIR, load_config
from pipeline.schema import Annotation, Word

CFG = load_config()  # 真实 config.yaml（R9：llm.max_prompt_tokens）

TEMPLATES_DIR = SCRIPT_DIR / "templates"

# 真实形态镜像：62 词长句（3 个句内逗号 + 动词后 that），前后各一句
PREV_TEXTS = ("last time we looked at how packets move through a single "
              "link and today we scale that picture up").split()
TARGET_TEXTS = ("just to put some quantification on this imagine a single "
                "user inside the network sends one request and the server "
                "mentioned that the queue can grow very quickly when many "
                "clients arrive at exactly the same moment and the router "
                "must forward each packet to the correct output port before "
                "anything else can happen inside the system today and we "
                "will see").split()
NEXT_TEXTS = ("this is the kind of traffic pattern that shows up in every "
              "large data center deployment").split()

# 目标句内逗号：quantification / server / moment 之后（等级 1 位）
TARGET_PUNCTS = {TARGET_TEXTS.index("quantification"): ",",
                 TARGET_TEXTS.index("server"): ",",
                 TARGET_TEXTS.index("moment"): ","}


def _make_words(texts):
    words = []
    for k, text in enumerate(texts):
        gs = 100.0 + k * 0.5
        words.append(Word(
            text=text, start_time=0.1, end_time=0.6,
            global_start_time=gs, global_end_time=gs + 0.5))
    return words


def _make_annotations():
    texts = PREV_TEXTS + TARGET_TEXTS + NEXT_TEXTS
    sids = ([0] * len(PREV_TEXTS) + [1] * len(TARGET_TEXTS)
            + [2] * len(NEXT_TEXTS))
    puncts = [""] * len(texts)
    for pos, p in TARGET_PUNCTS.items():
        puncts[len(PREV_TEXTS) + pos] = p
    anns = []
    for i, text in enumerate(texts):
        anns.append(Annotation(
            idx=i + 1, text=text, asr_span=(i, i + 1),
            punct_after=puncts[i], match="exact", sentence_id=sids[i]))
    return anns


def _boundary_flag():
    s = len(PREV_TEXTS)
    e = s + len(TARGET_TEXTS) - 1
    return {"type": "long_run_on", "sentence_id": None,
            "word_span": [s, e],
            "context": "ctx", "evidence": "e: run-on 62 words"}


# ---------------------------------------------------------------------------
# estimate_tokens / assert_budget
# ---------------------------------------------------------------------------


def test_estimate_tokens_pure_ascii_and_cjk():
    assert payload.estimate_tokens("a" * 230) == 100          # 2.3 字符/token
    assert payload.estimate_tokens("课" * 100) == 100         # 1.0 token/字
    assert payload.estimate_tokens("，" * 100) == 100         # 中文标点按 CJK 口径
    assert payload.estimate_tokens("课" * 100 + "a" * 230) == 200


def test_estimate_tokens_rounds_up():
    assert payload.estimate_tokens("a" * 3) == 2              # ceil(3/2.3)
    assert payload.estimate_tokens("a" * 231) == 101
    assert payload.estimate_tokens("") == 0


def test_assert_budget_returns_estimate_and_raises():
    assert payload.assert_budget("a" * 230, 100, "unit") == 100
    with pytest.raises(ValueError, match="unit 超出 prompt 预算"):
        payload.assert_budget("a" * 231, 100, "unit")


# ---------------------------------------------------------------------------
# 边界仲裁 prompt 预算回归（M10a 膨胀防线）
# ---------------------------------------------------------------------------


def test_boundary_prompt_within_budget():
    """真实形态边界 prompt：字符数 tripwire + 估算 token ≤ 预算。

    M10a 事故形态（候选 39 项、indent=2 注入，10512 字符）在本断言下
    必然失败；M10b 之后的形态（分级候选 4 项 + compact 注入）必须通过。
    """
    assert len(TARGET_TEXTS) == 62
    task = arbitrate.build_task(
        _boundary_flag(), _make_words(PREV_TEXTS + TARGET_TEXTS + NEXT_TEXTS),
        _make_annotations(), None, cfg=CFG, templates_dir=TEMPLATES_DIR)
    prompt = task["prompt"]
    max_tokens = int(CFG["llm"]["max_prompt_tokens"])
    # 结构性膨胀 tripwire：超过 估算上限×ASCII 密度 即为 M10a 形态
    assert len(prompt) <= max_tokens * payload.ASCII_CHARS_PER_TOKEN, (
        f"边界 prompt 结构性膨胀: {len(prompt)} 字符")
    # 窗口 guard（保守估算 ≥ 真实，估算不超即真实不超）
    est = payload.assert_budget(prompt, max_tokens, "boundary prompt")
    assert est == payload.estimate_tokens(prompt)


def test_build_task_calls_assert_budget_at_runtime():
    """B1：build_task 运行时过预算必须抛，而不是只在测试里断言。"""
    cfg = load_config()
    cfg["llm"]["max_prompt_tokens"] = 10
    with pytest.raises(ValueError, match="prompt 预算"):
        arbitrate.build_task(
            _boundary_flag(),
            _make_words(PREV_TEXTS + TARGET_TEXTS + NEXT_TEXTS),
            _make_annotations(), None, cfg=cfg, templates_dir=TEMPLATES_DIR)
