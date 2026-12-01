"""IPv4 regression: the real Vite dev config binds 127.0.0.1:5173 without --host."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parents[1]


def test_vite_default_dev_server_is_ipv4_loopback_and_serves_http_200():
    workspace = TESTS_DIR / ".tmp" / "ipv4_dev_server"
    if workspace.exists():
        shutil.rmtree(workspace)
    workspace.mkdir(parents=True)
    config_copy = workspace / "vite.config.ts"
    shutil.copy2(REPO_ROOT / "web" / "vite.config.ts", config_copy)
    dependency_link = workspace / "node_modules"
    if os.name == "nt":
        link_result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(dependency_link), str(REPO_ROOT / "web" / "node_modules")],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert link_result.returncode == 0, link_result.stdout + link_result.stderr
    else:
        dependency_link.symlink_to(REPO_ROOT / "web" / "node_modules", target_is_directory=True)

    result = subprocess.run(
        [
            "node",
            str(TESTS_DIR / "ipv4_dev_server.mjs"),
            str(config_copy),
            str(REPO_ROOT / "web"),
            str(workspace / "cache"),
        ],
        cwd=str(REPO_ROOT),
        env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    evidence = json.loads(result.stdout.strip().splitlines()[-1])
    assert evidence == {
        "address": "127.0.0.1",
        "port": 5173,
        "status": 200,
        "rootHtml": True,
        "stopped": True,
    }, evidence
