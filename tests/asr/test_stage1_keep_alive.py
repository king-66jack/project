"""stage1_segment 的 Ollama keep_alive 来源与阶段末卸载（T-066 / SPEC §6-§7）。

``pipeline/stage1_segment.py`` 走 Ollama（``POST /api/generate``），因此按
Lead 裁决不再硬编码 ``keep_alive: 0``：驻留值只来自
``pipeline/config.yaml`` 的 ``stage1_segment.llm.keep_alive``（默认 ``5m``），
阶段结束 finally 显式卸载（``keep_alive: 0``）——与 translate / glossary
两处 Ollama 阶段一致。

全部离线：urllib opener 被替身替换，不触网、不跑真模型。
"""
from __future__ import annotations

import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
MODULE_PATH = ROOT / "pipeline" / "stage1_segment.py"
CONFIG_PATH = ROOT / "pipeline" / "config.yaml"
TESTS_DIR = Path(__file__).resolve().parent


def _load_stage1():
    """显式按路径加载：pipeline/ 根目录不在 pytest pythonpath 上。"""
    name = "acceptance_stage1_segment"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


STAGE1 = _load_stage1()


def _real_config() -> dict:
    with open(CONFIG_PATH, encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def _llm_cfg() -> dict:
    return _real_config()["stage1_segment"]["llm"]


class _FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def captured(monkeypatch):
    """拦截 urllib opener：记录请求体，按 keep_alive 区分生成/卸载。"""
    calls: list[dict] = []

    def fake_build_opener(*handlers, **kwargs):
        class _Opener:
            def open(self, req, timeout=None):
                body = json.loads(req.data.decode("utf-8"))
                calls.append({"url": req.full_url, "body": body, "timeout": timeout})
                if body.get("keep_alive") == 0:  # 卸载请求
                    return _FakeResponse(b"{}")
                reply = {"response": json.dumps({"clean": "好"}, ensure_ascii=False)}
                return _FakeResponse(json.dumps(reply, ensure_ascii=False).encode("utf-8"))

        return _Opener()

    monkeypatch.setattr(STAGE1.urllib.request, "build_opener", fake_build_opener)
    return calls


def test_config_declares_resident_keep_alive():
    """config 是唯一来源：stage1 的 llm 段必须声明 keep_alive 且为驻留值。"""
    llm = _llm_cfg()
    assert llm["keep_alive"] == "5m"
    assert llm["keep_alive"] != 0


def test_generate_reads_keep_alive_from_config(captured):
    cfg = _llm_cfg()
    assert STAGE1._ollama_generate(cfg, "SYS", {"text": "嗯这个这个"}) == {"clean": "好"}
    call = captured[0]
    assert call["body"]["keep_alive"] == cfg["keep_alive"] == "5m"  # 不硬编码 0
    assert call["body"]["model"] == cfg["model"]
    assert call["body"]["stream"] is False
    assert call["body"]["options"] == {
        "num_predict": STAGE1.NUM_PREDICT, "thinking": False}
    assert call["timeout"] == cfg["timeout"]
    assert call["url"].endswith("/api/generate")


def test_keep_alive_follows_config_override(captured):
    """覆盖 config 值即改变请求 —— 证明它来自配置而非常量。"""
    cfg = {**_llm_cfg(), "keep_alive": "30s"}
    STAGE1._ollama_generate(cfg, "SYS", {"text": "嗯"})
    assert captured[0]["body"]["keep_alive"] == "30s"


def test_stage_end_unload_posts_zero_keep_alive(captured):
    cfg = _llm_cfg()
    STAGE1._unload(cfg)
    call = captured[0]
    assert call["url"] == cfg["base_url"].rstrip("/") + "/api/generate"
    assert call["body"] == {"model": cfg["model"], "keep_alive": 0}


def test_unload_failure_only_warns(monkeypatch, capsys):
    def failing_build_opener(*handlers, **kwargs):
        class _Opener:
            def open(self, req, timeout=None):
                raise OSError("ollama unreachable")

        return _Opener()

    monkeypatch.setattr(STAGE1.urllib.request, "build_opener", failing_build_opener)
    STAGE1._unload(_llm_cfg())  # 不得上抛
    assert "unload failed" in capsys.readouterr().out


def test_main_rejects_config_without_keep_alive(monkeypatch):
    """缺键即明确失败（F-05：不猜默认），不静默回退 keep_alive=0。"""
    root = TESTS_DIR / ".tmp" / "pytest" / "stage1-keep-alive"
    root.mkdir(parents=True, exist_ok=True)
    cfg = _real_config()
    cfg["stage1_segment"]["llm"].pop("keep_alive")
    bad_config = root / "config-no-keep-alive.yaml"
    bad_config.write_text(
        yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False), encoding="utf-8")

    monkeypatch.setattr(sys, "argv", [
        "stage1_segment.py",
        "--srt", str(root / "unused.srt"),
        "--work-dir", str(root / "work"),
        "--config", str(bad_config),
    ])
    with pytest.raises(ValueError, match="keep_alive"):
        STAGE1.main()
