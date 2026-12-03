"""Ollama 译名提案（M8 Phase 2，ARCHITECTURE §11、R9/R10）。

对编译后的术语批量提案 zh/policy（缩写 -> keep、全称 -> translate 默认）：
  - 机械项：type="acronym" 或 term 全大写 -> policy=keep、zh=term 本身
    （validate_glossary 要求 zh 非空；不消耗 LLM）；
  - LLM 项：其余术语按 llm.zh_batch_size 分批，POST /api/generate 且
    format 传 JSON Schema（结构化输出）；提示词外置
    templates/zh_proposal.md，{{terms}} 占位符注入批次 JSON（R10）；
  - 失败项：解析/校验失败重试 ≤ llm.max_retries 次后仍失败则 zh/policy
    留空并警告，由人工在 zh_review.tsv 中填写（R12：降级不中断）。

Ollama 契约（§11）：num_ctx=4096 每请求 options 覆写、temperature=0、
seed 固定、keep_alive 取 config ``llm.keep_alive``（T-066/SPEC §6：阶段内
驻留，默认 5m —— 阶段开始加载一次、阶段内复用、结束 finally 显式卸载，
不再即调即卸）、结束显式卸载
POST /api/generate {"keep_alive": 0}、首次调用 timeout=llm.timeout_first
（含冷加载）、后续 llm.timeout_normal；全部数值参数来自 config.yaml（R9）。

测试离线（§12）：HTTP 交互收敛在 _list_models / _generate 两个薄函数，
测试用 monkeypatch 替换为 canned response，不依赖真实 Ollama。
"""

import json
from pathlib import Path

import httpx

from pipeline.config import SCRIPT_DIR

_TEMPLATE_PATH = SCRIPT_DIR / "templates" / "zh_proposal.md"
_FILL_ME_TAG = "FILL_ME_OLLAMA_TAG"

# 结构化输出 schema（§11：format 传 JSON Schema；§7.3 policy 枚举 keep|translate）
_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "translations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "term": {"type": "string"},
                    "zh": {"type": "string"},
                    "policy": {"type": "string", "enum": ["keep", "translate"]},
                },
                "required": ["term", "zh", "policy"],
            },
        },
    },
    "required": ["translations"],
}


def _llm_value(cfg: dict, key: str):
    """取 llm.<key>；缺键抛 ValueError（R9：数值参数必须来自 config.yaml）。"""
    try:
        return cfg["llm"][key]
    except (KeyError, TypeError) as exc:
        raise ValueError(f"config 缺少 llm.{key}（R9：参数必须来自 config.yaml）") from exc


def _list_models(base_url: str) -> list[str]:
    """GET /api/tags -> 模型名列表（薄函数，测试 monkeypatch 点）。"""
    response = httpx.get(f"{base_url}/api/tags", timeout=10)
    response.raise_for_status()
    data = response.json()
    return [item["name"] for item in data.get("models", [])]


def check_llm_ready(cfg: dict) -> None:
    """zh 阶段前置检查：llm.model 已填真实 tag 且 Ollama 可达且模型已拉取。

    未通过抛 RuntimeError（M8 卡片：否则停止提示）。
    """
    model = str(_llm_value(cfg, "model") or "").strip()
    if not model or model == _FILL_ME_TAG:
        raise RuntimeError(
            "zh 提案前置检查未通过：config llm.model 为空或仍是占位符——"
            "请填写 Ollama 模型 tag（§11：Qwen3-4B-Instruct-2507 Q4_K_M）后重试")
    base_url = str(_llm_value(cfg, "base_url")).rstrip("/")
    try:
        names = _list_models(base_url)
    except httpx.HTTPError as exc:
        raise RuntimeError(
            f"zh 提案前置检查未通过：Ollama 不可达（{base_url}）：{exc}"
            "——请启动 Ollama 服务后重试") from exc
    if model not in names:
        raise RuntimeError(
            f"zh 提案前置检查未通过：Ollama 已可达但模型 {model!r} 未拉取"
            f"（/api/tags 现有: {names}）——请 ollama pull {model}")


def _render_prompt(batch_terms: list[dict], template_text: str) -> str:
    """模板渲染：{{terms}} 占位符替换为批次术语 JSON（R10：提示词外置）。"""
    payload = [
        {"term": term["term"], "definition": term.get("definition", "")}
        for term in batch_terms
    ]
    terms_json = json.dumps(payload, ensure_ascii=False, indent=2)
    return template_text.replace("{{terms}}", terms_json)


def _generate(prompt: str, cfg: dict, timeout: float) -> str:
    """POST /api/generate 单次调用 -> response 文本（薄函数，测试 monkeypatch 点）。

    契约（§11）：format=JSON Schema、stream=False、keep_alive 取 config
    ``llm.keep_alive``（T-066/SPEC §6：阶段内驻留，默认 5m；阶段末
    ``_unload`` 显式卸载，阶段内不再每次请求即卸载）、
    options 每请求覆写 num_ctx/temperature/seed/num_predict（R9）。
    """
    payload = {
        "model": cfg["llm"]["model"],
        "prompt": prompt,
        "stream": False,
        "format": _OUTPUT_SCHEMA,
        "keep_alive": cfg["llm"]["keep_alive"],
        "options": {
            "num_ctx": cfg["llm"]["num_ctx"],
            "temperature": cfg["llm"]["temperature"],
            "seed": cfg["llm"]["seed"],
            "num_predict": cfg["llm"]["num_predict_zh"],
        },
    }
    response = httpx.post(
        f"{cfg['llm']['base_url'].rstrip('/')}/api/generate",
        json=payload, timeout=timeout)
    response.raise_for_status()
    return response.json()["response"]


def _unload(base_url: str, model: str) -> None:
    """显式卸载模型（§11：翻译结束 POST /api/generate {"keep_alive": 0}）。"""
    try:
        httpx.post(f"{base_url.rstrip('/')}/api/generate",
                   json={"model": model, "keep_alive": 0}, timeout=30)
    except httpx.HTTPError as exc:  # 卸载失败不影响产物，仅警告
        print(f"警告: 模型卸载失败（不影响产物）: {exc}")


def _merge_batch(batch: list[dict], items) -> dict[str, dict]:
    """校验 LLM 输出并映射回批次术语（term 必须命中批次、zh 非空、policy 枚举）。

    任一项不合法抛 ValueError（由调用方按 §11 重试 ≤ max_retries）。
    """
    if not isinstance(items, list):
        raise ValueError(f"translations 不是数组: {type(items).__name__}")
    merged: dict[str, dict] = {}
    for item in items:
        if not isinstance(item, dict):
            raise ValueError(f"translations 项不是对象: {item!r}")
        name = str(item.get("term", "")).strip()
        zh = str(item.get("zh", "")).strip()
        policy = str(item.get("policy", "")).strip()
        if policy not in ("keep", "translate"):
            raise ValueError(f"policy 非法: {policy!r}")
        if not zh:
            raise ValueError(f"zh 为空: {name!r}")
        merged[name] = {"zh": zh, "policy": policy}
    missing = [term["term"] for term in batch if term["term"] not in merged]
    if missing:
        raise ValueError(f"批次缺失术语提案: {missing}")
    return merged


def propose_zh(terms: list[dict], cfg: dict, *, template_path=None) -> dict[str, dict]:
    """编译术语列表 -> {term: {"zh", "policy"}} 提案。

    - 机械项（type="acronym" 或全大写）：policy=keep、zh=term，不消耗 LLM；
    - 其余按 llm.zh_batch_size 分批调 Ollama；失败项 zh/policy 留空；
    - 无论成功失败，LLM 调用过则结束显式卸载模型（§11）。
    """
    template_path = Path(template_path) if template_path is not None else _TEMPLATE_PATH
    template_text = template_path.read_text(encoding="utf-8")

    proposals: dict[str, dict] = {}
    pending: list[dict] = []
    for term in terms:
        name = term["term"]
        if term.get("type") == "acronym" or name.isupper():
            proposals[name] = {"zh": name, "policy": "keep"}
        else:
            pending.append(term)

    batch_size = int(_llm_value(cfg, "zh_batch_size"))
    max_retries = int(_llm_value(cfg, "max_retries"))
    timeout_first = float(_llm_value(cfg, "timeout_first"))
    timeout_normal = float(_llm_value(cfg, "timeout_normal"))
    total_batches = (len(pending) + batch_size - 1) // batch_size
    print(f"zh 提案: 机械 keep {len(proposals)} 项；"
          f"LLM 批次 {len(pending)} 项 / 每批 {batch_size} = {total_batches} 请求")

    if pending:
        try:
            first_call_done = False
            for start in range(0, len(pending), batch_size):
                batch = pending[start:start + batch_size]
                index = start // batch_size + 1
                for attempt in range(max_retries + 1):
                    try:
                        prompt = _render_prompt(batch, template_text)
                        timeout = timeout_normal if first_call_done else timeout_first
                        text = _generate(prompt, cfg, timeout=timeout)
                        first_call_done = True
                        proposals.update(_merge_batch(batch, json.loads(text)["translations"]))
                        break
                    except (json.JSONDecodeError, KeyError, ValueError, TypeError,
                            httpx.HTTPError) as exc:
                        if attempt >= max_retries:
                            print(f"警告: 批次 {index}/{total_batches} 提案失败"
                                  f"（重试 {attempt} 次后放弃，{len(batch)} 项留空"
                                  "待人工填写）: " + str(exc)[:200])
                            for term in batch:
                                proposals[term["term"]] = {"zh": "", "policy": ""}
                        else:
                            print(f"警告: 批次 {index}/{total_batches} 第 "
                                  f"{attempt + 1}/{max_retries} 次解析失败，重试: "
                                  + str(exc)[:120])
        finally:
            _unload(str(_llm_value(cfg, "base_url")), str(_llm_value(cfg, "model")))

    blanks = sum(1 for proposal in proposals.values() if not proposal["zh"])
    print(f"zh 提案完成: LLM 成 {len(pending) - blanks}/{len(pending)} 项，"
          f"失败留空 {blanks} 项" if pending else "zh 提案完成: 全部机械 keep，未调用 LLM")
    return proposals
