"""Stdlib API acceptance harness for the existing server venv.

The frozen server environment intentionally has no pytest package.  These
unittest cases exercise the real FastAPI application without installing or
rebuilding anything.  The temporary ASR pytest environment lacks FastAPI, so
its full run skips these cases; the server-venv unittest run is authoritative.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
from collections import namedtuple
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parents[1]
SERVER_DIR = REPO_ROOT / "server"
for path in (str(SERVER_DIR), str(TESTS_DIR)):
    if path not in sys.path:
        sys.path.insert(0, path)


class ApiTestCase(unittest.TestCase):
    def setUp(self):
        if "pytest" in sys.modules:
            sys.modules["pytest"].importorskip("fastapi")
        from fastapi.testclient import TestClient
        import app as app_module
        from api.deps import get_runner_service
        from runner import Runner, RunnerSettings
        from runner.store import JobStore

        root = TESTS_DIR / ".tmp" / "phase2-api"
        root.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix="case-", dir=root))
        self.env_patch = mock.patch.dict(os.environ, {
            "STUDYHACK_JOBS_ROOT": str(self.tmp / "jobs"),
            "STUDYHACK_VOICES_ROOT": str(self.tmp / "voices"),
            "STUDYHACK_TTS_DIR": str(SERVER_DIR / "tts"),
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        self.env_patch.start()
        settings = RunnerSettings.default(REPO_ROOT)
        settings.jobs_root = self.tmp / "jobs"
        self.runner = Runner(store=JobStore(settings.jobs_root), settings=settings, plans=())
        self.start_patch = mock.patch.object(app_module, "start_runner", return_value=self.runner)
        self.stop_patch = mock.patch.object(app_module, "stop_runner", return_value=None)
        self.start_patch.start()
        self.stop_patch.start()
        self.application = app_module.create_app()
        self.application.dependency_overrides[get_runner_service] = lambda: self.runner
        self.client = TestClient(self.application, raise_server_exceptions=False)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.application.dependency_overrides.clear()
        self.runner.stop()
        self.stop_patch.stop()
        self.start_patch.stop()
        self.env_patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def assert_error(self, response, status, code=None):
        self.assertEqual(response.status_code, status, response.text)
        body = response.json()
        self.assertEqual(set(body), {"code", "message"})
        self.assertIsInstance(body["code"], str)
        self.assertTrue(body["code"])
        self.assertIsInstance(body["message"], str)
        self.assertTrue(body["message"])
        if code is not None:
            self.assertEqual(body["code"], code)
        return body
