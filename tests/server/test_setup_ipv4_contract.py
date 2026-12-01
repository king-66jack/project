"""Startup URL/IPv4 contract without launching either backend or frontend."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import Mock

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_setup_start_uses_ipv4_urls_and_launches_vite_without_host(monkeypatch, capsys):
    path = REPO_ROOT / "server" / "setup_and_start.py"
    spec = importlib.util.spec_from_file_location("setup_and_start_ipv4_contract", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)

    assert module.FRONTEND_URL == "http://127.0.0.1:5173/"
    assert (module.BACKEND_HOST, module.BACKEND_PORT) == ("127.0.0.1", 8000)

    launched = []
    waited = []
    stopped = []
    processes = {}

    class FakeProcess:
        pass

    def fake_popen(args, cwd, log_name):
        launched.append((list(args), cwd, log_name))
        processes[log_name] = FakeProcess()
        return processes[log_name]

    def fake_wait_http_ready(procs, urls, timeout=30.0):
        waited.append((procs, urls, timeout))
        return True, None

    monkeypatch.setattr(module, "_popen", fake_popen)
    monkeypatch.setattr(module, "wait_http_ready", fake_wait_http_ready)
    monkeypatch.setattr(module, "kill_tree", lambda process: stopped.append(process))
    opened = Mock(return_value=True)
    monkeypatch.setattr(module.webbrowser, "open_new_tab", opened)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "tests/server/test_setup_ipv4_contract.py::test")
    for name in ("check_uv", "check_ffmpeg", "check_models", "check_ollama"):
        monkeypatch.setattr(module, name, lambda: (True, "ready"))
    monkeypatch.setattr(module, "ensure_model_env", lambda name, rebuild=False: (True, "ready"))
    monkeypatch.setattr(module, "setup_frontend", lambda: ("ready", "ready"))

    def stop_after_first_iteration(_seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(module.time, "sleep", stop_after_first_iteration)
    assert module.main([]) == 0

    backend = next(call for call in launched if call[2] == "backend.log")
    frontend = next(call for call in launched if call[2] == "frontend.log")
    assert backend[0] == [
        str(module.venv_python(module.SERVER_DIR)),
        "-m",
        "uvicorn",
        "app:app",
        "--host",
        "127.0.0.1",
        "--port",
        "8000",
        "--workers",
        "1",
    ]
    assert frontend[0][-2:] == ["run", "dev"]
    assert "--host" not in frontend[0]
    assert waited == [(
        [processes["backend.log"], processes["frontend.log"]],
        ["http://127.0.0.1:8000/api/voices", "http://127.0.0.1:5173/"],
        30.0,
    )]
    assert stopped == [processes["backend.log"], processes["frontend.log"]]
    opened.assert_not_called()

    output = capsys.readouterr().out
    assert "仅 IPv4 回环地址" in output
    assert f"前端 dev server 启动中（访问 {module.FRONTEND_URL}，" in output
    assert "[OK] 后端: http://127.0.0.1:8000" in output
    assert output.count("http://127.0.0.1:5173/") == 1
