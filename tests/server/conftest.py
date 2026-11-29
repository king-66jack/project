"""Server verification bootstrap and test-local temporary directories."""

from __future__ import annotations

import shutil
import sys
import tempfile
import threading
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parents[1]
SERVER_DIR = REPO_ROOT / "server"
for path in (str(SERVER_DIR), str(TESTS_DIR)):
    if path not in sys.path:
        sys.path.insert(0, path)

_CALL_REPORT = pytest.StashKey()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.when == "call":
        item.stash[_CALL_REPORT] = report


@pytest.fixture
def tmp_path(request):
    """Keep artifacts under tests/ and retain them when the test call fails."""
    root = TESTS_DIR / ".tmp" / "pytest"
    root.mkdir(parents=True, exist_ok=True)
    path = Path(tempfile.mkdtemp(prefix="server-", dir=root))
    yield path
    report = request.node.stash.get(_CALL_REPORT, None)
    if report is None or report.failed:
        print("Preserved failed test artifacts: {0}".format(path))
        return
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def wait_until():
    def wait(predicate, timeout=30.0, *, check=None, diagnostics=None):
        import time

        def diagnostic_note():
            if diagnostics is None:
                return ""
            return "Diagnostics:\n{0}".format(diagnostics())

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if check is not None:
                    check()
                if predicate():
                    return
            except Exception as exc:
                note = diagnostic_note()
                if note:
                    exc.add_note(note)
                raise
            time.sleep(0.05)
        message = "condition did not become true within {0}s".format(timeout)
        note = diagnostic_note()
        if note:
            message += "\n" + note
        pytest.fail(message, pytrace=False)

    return wait


@pytest.fixture
def api_client(tmp_path, monkeypatch):
    """FastAPI client backed by an isolated, non-started Runner (no real pipeline)."""
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    import app as app_module
    from api.deps import get_runner_service
    from runner import Runner, RunnerSettings
    from runner.store import JobStore

    settings = RunnerSettings.default(REPO_ROOT)
    settings.jobs_root = tmp_path / "isolated-jobs"
    runner = Runner(store=JobStore(settings.jobs_root), settings=settings, plans=())
    monkeypatch.setattr(app_module, "start_runner", lambda: runner)
    monkeypatch.setattr(app_module, "stop_runner", lambda: None)
    application = app_module.create_app()
    application.dependency_overrides[get_runner_service] = lambda: runner
    with TestClient(application, raise_server_exceptions=False) as client:
        yield client, runner, settings.jobs_root, application
    application.dependency_overrides.clear()
    runner.stop()
