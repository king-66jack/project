"""HTTP-readiness and automatic-browser contracts for setup_and_start.

All processes, HTTP requests, sleeps and browser launches are replaced in tests.
"""
from __future__ import annotations

import http.client
import importlib.util
import time as real_time
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_URL = "http://127.0.0.1:8000/api/voices"
FRONTEND_URL = "http://127.0.0.1:5173/"


@pytest.fixture
def setup_module():
    path = REPO_ROOT / "server" / "setup_and_start.py"
    spec = importlib.util.spec_from_file_location("setup_and_start_browser_contract", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class FakeProcess:
    def __init__(self, pid: int):
        self.pid = pid
        self.returncode = None

    def poll(self):
        return self.returncode


class FakeResponse:
    def __init__(self, status: int):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def run_main_with_browser_enabled(startup, monkeypatch, argv=None):
    # pytest injects PYTEST_CURRENT_TEST after fixture setup; remove it at call
    # time to exercise the normal interactive path without launching a browser.
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    return startup.module.main([] if argv is None else argv)


@pytest.fixture
def startup(setup_module, monkeypatch):
    """Run main with no real environment checks, processes, HTTP or browser."""
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)

    for name in ("check_uv", "check_ffmpeg", "check_models", "check_ollama"):
        monkeypatch.setattr(setup_module, name, Mock(return_value=(True, "ready")))
    monkeypatch.setattr(setup_module, "ensure_model_env", Mock(return_value=(True, "ready")))
    monkeypatch.setattr(setup_module, "setup_frontend", Mock(return_value=("ready", "ready")))

    backend = FakeProcess(8100)
    frontend = FakeProcess(8101)
    start_backend = Mock(return_value=backend)
    start_frontend = Mock(return_value=frontend)
    monkeypatch.setattr(setup_module, "start_backend", start_backend)
    monkeypatch.setattr(setup_module, "start_frontend", start_frontend)

    urlopen = Mock(side_effect=lambda url, timeout: FakeResponse(200))
    monkeypatch.setattr(setup_module.urllib.request, "urlopen", urlopen)
    open_browser = Mock(return_value=True)
    monkeypatch.setattr(
        setup_module, "webbrowser", SimpleNamespace(open_new_tab=open_browser)
    )
    kill_tree = Mock()
    monkeypatch.setattr(setup_module, "kill_tree", kill_tree)

    # Readiness succeeds without sleeping; the first serving-loop sleep acts as
    # a deterministic Ctrl+C so main cannot run forever.
    sleep = Mock(side_effect=KeyboardInterrupt)
    monkeypatch.setattr(
        setup_module,
        "time",
        SimpleNamespace(monotonic=real_time.monotonic, sleep=sleep),
    )
    return SimpleNamespace(
        module=setup_module,
        backend=backend,
        frontend=frontend,
        start_backend=start_backend,
        start_frontend=start_frontend,
        urlopen=urlopen,
        open_browser=open_browser,
        kill_tree=kill_tree,
        sleep=sleep,
    )


@pytest.mark.parametrize(
    "not_ready",
    [
        FakeResponse(503),
        OSError("connection refused"),
        urllib.error.URLError("connection refused"),
        http.client.RemoteDisconnected("not ready"),
    ],
    ids=["http-503", "os-error", "url-error", "http-exception"],
)
def test_wait_http_ready_retries_until_http_200(setup_module, monkeypatch, not_ready):
    process = FakeProcess(8200)
    clock = FakeClock()
    urlopen = Mock(side_effect=[not_ready, FakeResponse(200)])
    monkeypatch.setattr(setup_module.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(
        setup_module, "time", SimpleNamespace(monotonic=clock.monotonic, sleep=clock.sleep)
    )

    assert setup_module.wait_http_ready([process], [BACKEND_URL], timeout=2.0) == (True, None)
    assert urlopen.call_args_list == [call(BACKEND_URL, timeout=1), call(BACKEND_URL, timeout=1)]
    assert clock.sleeps == [0.5]


def test_wait_http_ready_waits_for_every_url_and_does_not_repoll_ready_url(
    setup_module, monkeypatch
):
    process = FakeProcess(8201)
    sleep = Mock()
    urlopen = Mock(
        side_effect=[FakeResponse(200), FakeResponse(503), FakeResponse(200)]
    )
    monkeypatch.setattr(setup_module.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(
        setup_module, "time", SimpleNamespace(monotonic=real_time.monotonic, sleep=sleep)
    )

    result = setup_module.wait_http_ready(
        [process], [BACKEND_URL, FRONTEND_URL], timeout=30.0
    )

    assert result == (True, None)
    assert urlopen.call_args_list == [
        call(BACKEND_URL, timeout=1),
        call(FRONTEND_URL, timeout=1),
        call(FRONTEND_URL, timeout=1),
    ]
    sleep.assert_called_once_with(0.5)


def test_wait_http_ready_reports_process_exit_before_http_poll(setup_module, monkeypatch):
    backend = FakeProcess(8202)
    frontend = FakeProcess(8203)
    frontend.returncode = 7
    urlopen = Mock()
    sleep = Mock()
    monkeypatch.setattr(setup_module.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(
        setup_module, "time", SimpleNamespace(monotonic=real_time.monotonic, sleep=sleep)
    )

    result = setup_module.wait_http_ready(
        [backend, frontend], [BACKEND_URL, FRONTEND_URL], timeout=30.0
    )

    assert result == (False, frontend)
    urlopen.assert_not_called()
    sleep.assert_not_called()


def test_wait_http_ready_detects_process_exit_during_http_poll(setup_module, monkeypatch):
    process = FakeProcess(8204)

    def exit_during_request(url, timeout):
        process.returncode = 9
        return FakeResponse(200)

    urlopen = Mock(side_effect=exit_during_request)
    sleep = Mock()
    monkeypatch.setattr(setup_module.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(
        setup_module, "time", SimpleNamespace(monotonic=real_time.monotonic, sleep=sleep)
    )

    assert setup_module.wait_http_ready([process], [BACKEND_URL], timeout=30.0) == (
        False,
        process,
    )
    urlopen.assert_called_once_with(BACKEND_URL, timeout=1)
    sleep.assert_not_called()


def test_wait_http_ready_times_out_without_reporting_a_process_exit(
    setup_module, monkeypatch
):
    process = FakeProcess(8205)
    clock = FakeClock()
    urlopen = Mock(side_effect=urllib.error.URLError("not ready"))
    monkeypatch.setattr(setup_module.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(
        setup_module, "time", SimpleNamespace(monotonic=clock.monotonic, sleep=clock.sleep)
    )

    assert setup_module.wait_http_ready([process], [BACKEND_URL], timeout=1.0) == (
        False,
        None,
    )
    assert urlopen.call_count == 2
    assert clock.sleeps == [0.5, 0.5]


def test_main_opens_one_frontend_tab_only_after_both_urls_return_200(startup, monkeypatch):
    events = []

    def record_http(url, timeout):
        events.append(("http", url))
        if url == FRONTEND_URL and events.count(("http", FRONTEND_URL)) == 1:
            return FakeResponse(503)
        return FakeResponse(200)

    def record_browser(url):
        events.append(("browser", url))
        return True

    sleeps = []

    def stop_in_serving_loop(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise KeyboardInterrupt

    startup.urlopen.side_effect = record_http
    startup.open_browser.side_effect = record_browser
    startup.sleep.side_effect = stop_in_serving_loop

    assert run_main_with_browser_enabled(startup, monkeypatch) == 0

    startup.open_browser.assert_called_once_with(FRONTEND_URL)
    assert events == [
        ("http", BACKEND_URL),
        ("http", FRONTEND_URL),
        ("http", FRONTEND_URL),
        ("browser", FRONTEND_URL),
    ]
    assert sleeps == [0.5, 1]
    assert startup.kill_tree.call_args_list == [call(startup.backend), call(startup.frontend)]


@pytest.mark.parametrize(
    ("argv", "environment"),
    [
        (["--no-browser"], {}),
        ([], {"CI": "1"}),
        ([], {"CI": "false"}),
        ([], {"CI": ""}),
        ([], {"PYTEST_CURRENT_TEST": "tests/server/test_setup_browser_contract.py::test"}),
    ],
    ids=["no-browser-flag", "ci-true", "ci-false-string", "ci-empty", "pytest"],
)
def test_main_suppresses_browser_for_automation_and_opt_out(
    startup, monkeypatch, argv, environment
):
    for name, value in environment.items():
        monkeypatch.setenv(name, value)

    assert startup.module.main(argv) == 0

    startup.open_browser.assert_not_called()
    startup.start_backend.assert_called_once_with(8000)
    startup.start_frontend.assert_called_once_with()
    assert startup.kill_tree.call_args_list == [call(startup.backend), call(startup.frontend)]


def test_check_only_starts_nothing_and_never_opens_browser(startup, capsys):
    assert startup.module.main(["--check-only"]) == 0

    startup.start_backend.assert_not_called()
    startup.start_frontend.assert_not_called()
    startup.urlopen.assert_not_called()
    startup.open_browser.assert_not_called()
    startup.kill_tree.assert_not_called()
    assert "--check-only，未启动服务" in capsys.readouterr().out


@pytest.mark.parametrize(
    "open_result", [False, RuntimeError("browser unavailable")], ids=["false", "exception"]
)
def test_browser_open_failure_does_not_interrupt_services(
    startup, monkeypatch, capsys, open_result
):
    if isinstance(open_result, Exception):
        startup.open_browser.side_effect = open_result
    else:
        startup.open_browser.return_value = open_result

    assert run_main_with_browser_enabled(startup, monkeypatch) == 0

    startup.open_browser.assert_called_once_with(FRONTEND_URL)
    output = capsys.readouterr().out
    assert f"自动打开浏览器失败，请手动访问: {FRONTEND_URL}" in output
    assert "按 Ctrl+C 停止全部服务" in output
    assert startup.kill_tree.call_args_list == [call(startup.backend), call(startup.frontend)]


@pytest.mark.parametrize("reason", ["process-exit", "timeout"], ids=["process-exit", "timeout"])
def test_readiness_failure_cleans_up_all_started_processes(
    startup, monkeypatch, capsys, reason
):
    failed_process = startup.frontend if reason == "process-exit" else None
    wait_ready = Mock(return_value=(False, failed_process))
    monkeypatch.setattr(startup.module, "wait_http_ready", wait_ready)

    assert startup.module.main([]) == 1

    wait_ready.assert_called_once_with(
        [startup.backend, startup.frontend],
        [BACKEND_URL, FRONTEND_URL],
    )
    startup.open_browser.assert_not_called()
    assert startup.kill_tree.call_args_list == [call(startup.backend), call(startup.frontend)]
    output = capsys.readouterr().out
    if reason == "process-exit":
        assert f"子进程 pid={startup.frontend.pid} 意外退出" in output
    else:
        assert "服务未在 30 秒内就绪" in output
        assert "backend.log" in output and "frontend.log" in output


def test_process_exit_after_readiness_still_cleans_up_remaining_process(
    startup, monkeypatch, capsys
):
    def exit_frontend(_seconds):
        startup.frontend.returncode = 11

    startup.sleep.side_effect = exit_frontend

    assert run_main_with_browser_enabled(startup, monkeypatch) == 1

    startup.open_browser.assert_called_once_with(FRONTEND_URL)
    assert f"子进程 pid={startup.frontend.pid} 意外退出" in capsys.readouterr().out
    assert startup.kill_tree.call_args_list == [call(startup.backend), call(startup.frontend)]
