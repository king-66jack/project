"""Ollama 薄客户端（M10，ARCHITECTURE §11、R9/R12）。

M10 仲裁（M12 翻译复用）的 /api/generate 结构化调用客户端：
  - OllamaClient.chat_json: 单次结构化调用（format=JSON Schema 直传、
    stream=False、keep_alive=0（config llm.keep_alive，SPEC §7 禁止保温
    常驻）、options 每请求覆写 num_ctx/temperature/
    seed/num_predict，数值全部来自 config llm.*，R9）；HTTP 错误 / JSON
    解析失败 / 非对象响应重试 <= llm.max_retries，耗尽抛 OllamaError
    （调用方记 unresolved，R12 不中断）；首次调用 timeout=llm.timeout_first
    （含冷加载），其余 llm.timeout_normal；
  - unload: 结束显式卸载 POST /api/generate {"keep_alive": 0}（§11）；
  - check_ready: 前置检查（llm.model 已填真实 tag、Ollama 可达、模型已
    拉取），未通过抛 RuntimeError（CLI 打印错误退出；inference 3.4 捕获后
    R12 降级跳过）。

契约边界（§11）：num_ctx 必须用 config 值（4096），禁止调高；禁止改
Ollama 全局设置；本模块不做任何语义判定（语义门属 pipeline.arbitrate，
M9 协议）。

测试离线（§12）：HTTP 交互收敛在 _list_models / _generate / _unload 三个
薄函数，测试 monkeypatch 替换为 canned response，不依赖真实 Ollama。
"""

import json

import httpx

_FILL_ME_TAG = "FILL_ME_OLLAMA_TAG"
# 卸载请求超时（传输细节，与 glossary_engine.zh_compile._unload 同款）
_UNLOAD_TIMEOUT = 30


class OllamaError(RuntimeError):
    """chat_json 重试耗尽（调用方记 unresolved / 降级，R12 禁止中断管线）。"""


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
    return [item["name"] for item in response.json().get("models", [])]


def check_ready(cfg: dict) -> None:
    """仲裁前置检查：llm.model 已填真实 tag 且 Ollama 可达且模型已拉取。

    未通过抛 RuntimeError（M8 check_llm_ready 同款守卫，措辞按仲裁阶段）。
    """
    model = str(_llm_value(cfg, "model") or "").strip()
    if not model or model == _FILL_ME_TAG:
        raise RuntimeError(
            "仲裁前置检查未通过：config llm.model 为空或仍是占位符——"
            "请填写 Ollama 模型 tag（§11：Qwen3-4B-Instruct-2507 Q4_K_M）后重试")
    base_url = str(_llm_value(cfg, "base_url")).rstrip("/")
    try:
        names = _list_models(base_url)
    except httpx.HTTPError as exc:
        raise RuntimeError(
            f"仲裁前置检查未通过：Ollama 不可达（{base_url}）：{exc}"
            "——请启动 Ollama 服务后重试") from exc
    if model not in names:
        raise RuntimeError(
            f"仲裁前置检查未通过：Ollama 已可达但模型 {model!r} 未拉取"
            f"（/api/tags 现有: {names}）——请 ollama pull {model}")


def _generate(
    *,
    base_url: str,
    model: str,
    prompt: str,
    schema: dict,
    keep_alive,
    options: dict,
    timeout: float,
) -> str:
    """POST /api/generate 单次调用 -> response 文本（薄函数，测试 monkeypatch 点）。

    契约（§11）：format=JSON Schema、stream=False、keep_alive=0
    （SPEC §7：请求结束即卸载，不得保温常驻）、
    options 每请求覆写 num_ctx/temperature/seed/num_predict（R9）。
    """
    payload = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "format": schema,
        "keep_alive": keep_alive,
        "options": options,
    }
    response = httpx.post(
        f"{base_url.rstrip('/')}/api/generate", json=payload, timeout=timeout)
    response.raise_for_status()
    return response.json()["response"]


def _unload(base_url: str, model: str) -> None:
    """显式卸载模型（§11：POST /api/generate {"keep_alive": 0}）。"""
    try:
        httpx.post(f"{base_url.rstrip('/')}/api/generate",
                   json={"model": model, "keep_alive": 0},
                   timeout=_UNLOAD_TIMEOUT)
    except httpx.HTTPError as exc:  # 卸载失败不影响产物，仅警告
        print(f"警告: 模型卸载失败（不影响产物）: {exc}")


class OllamaClient:
    """§11 薄客户端实例（cfg 数值构造期一次性读取，R9）。"""

    def __init__(self, cfg: dict):
        self.model = str(_llm_value(cfg, "model"))
        self.base_url = str(_llm_value(cfg, "base_url")).rstrip("/")
        self.num_ctx = int(_llm_value(cfg, "num_ctx"))
        self.temperature = _llm_value(cfg, "temperature")
        self.seed = _llm_value(cfg, "seed")
        self.keep_alive = _llm_value(cfg, "keep_alive")
        # SPEC §7 / DESIGN §4：请求必须显式 keep_alive=0（结束即卸载），
        # 8GB 显存禁止模型常驻；config 回退成保温时长时立即失败而非静默驻留。
        if self.keep_alive not in (0, "0"):
            raise ValueError(
                "config llm.keep_alive 必须为 0（SPEC §7：不得依赖保温过期）: "
                f"{self.keep_alive!r}")
        self.timeout_first = float(_llm_value(cfg, "timeout_first"))
        self.timeout_normal = float(_llm_value(cfg, "timeout_normal"))
        self.max_retries = int(_llm_value(cfg, "max_retries"))
        self.num_predict_arbitrate = int(_llm_value(cfg, "num_predict_arbitrate"))
        self.calls = 0    # HTTP 请求总数（含失败与重试）
        self.retries = 0  # 重试次数（每次 chat_json 内第 2..N 次尝试）

    def chat_json(
        self, prompt: str, schema: dict, *, num_predict: int | None = None,
    ) -> tuple[dict, str]:
        """结构化调用一次 -> (解析后的 JSON 对象, 原始输出文本)。

        format=schema 直传（§11 结构化输出）；HTTP 错误 / JSON 解析失败 /
        非对象响应重试 <= llm.max_retries，耗尽抛 OllamaError。原始文本
        供调用方审计落盘（llm/tasks/*.json raw_output）。
        """
        predict = (
            self.num_predict_arbitrate if num_predict is None else int(num_predict))
        options = {
            "num_ctx": self.num_ctx,
            "temperature": self.temperature,
            "seed": self.seed,
            "num_predict": predict,
        }
        last_error = ""
        last_raw = None
        last_position = None
        attempts = 0
        for attempt in range(self.max_retries + 1):
            if attempt > 0:
                self.retries += 1
                print(f"警告: Ollama 响应失败，重试 {attempt}/{self.max_retries}: "
                      f"{last_error}")
            timeout = self.timeout_first if self.calls == 0 else self.timeout_normal
            self.calls += 1
            attempts += 1
            try:
                text = _generate(
                    base_url=self.base_url, model=self.model, prompt=prompt,
                    schema=schema, keep_alive=self.keep_alive,
                    options=options, timeout=timeout)
            except httpx.HTTPError as exc:
                last_error = f"http_error: {exc}"
                continue
            last_raw = text
            try:
                obj = json.loads(text)
            except json.JSONDecodeError as exc:
                last_error = f"json_decode_error: {exc}"
                last_position = {
                    "pos": exc.pos, "line": exc.lineno, "column": exc.colno}
                continue
            if not isinstance(obj, dict):
                last_error = f"response_not_object: {type(obj).__name__}"
                last_position = None
                continue
            return obj, text
        err = OllamaError(
            f"Ollama 调用失败（{self.max_retries + 1} 次尝试后放弃）: {last_error}")
        err.raw_output = last_raw
        err.attempts = attempts
        err.error_position = last_position
        err.last_error = last_error
        raise err

    def unload(self) -> None:
        """显式卸载（§11；失败仅警告，不影响产物）。"""
        _unload(self.base_url, self.model)
