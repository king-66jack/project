"""Frontend verification helpers (Node checks stay entirely under tests/)."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parents[1]


@pytest.fixture
def run_frontend_checks():
    def run(group):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        result = subprocess.run(
            ["node", str(TESTS_DIR / "frontend_checks.mjs"), group],
            cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout.strip()

    return run


@pytest.fixture(scope="session")
def frontend_build():
    """Build an exact source copy under tests/; never write web/dist.

    vite.config.ts intentionally emits the independent demo to its own dist/demo.
    A test-local ``web`` directory plus a node_modules junction keeps that build
    behavior intact while respecting verify's tests-only write boundary.
    """
    workspace = TESTS_DIR / ".tmp" / "build_workspace"
    if workspace.exists():
        link = workspace / "web" / "node_modules"
        if link.exists():
            if os.name == "nt":
                subprocess.run(["cmd", "/c", "rmdir", str(link)], capture_output=True, timeout=30)
            else:
                link.unlink()
        shutil.rmtree(workspace)
    copied_web = workspace / "web"
    copied_web.mkdir(parents=True)
    for name in ("src", "demo", "public", "index.html", "package.json", "tsconfig.json", "vite.config.ts"):
        source = REPO_ROOT / "web" / name
        target = copied_web / name
        if source.is_dir():
            shutil.copytree(source, target)
        else:
            shutil.copy2(source, target)
    link = copied_web / "node_modules"
    if os.name == "nt":
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(REPO_ROOT / "web" / "node_modules")],
            capture_output=True, text=True, timeout=30,
        )
        assert result.returncode == 0, result.stdout + result.stderr
    else:
        link.symlink_to(REPO_ROOT / "web" / "node_modules", target_is_directory=True)
    typecheck = subprocess.run(
        ["npm", "run", "typecheck"], cwd=str(copied_web),
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    assert typecheck.returncode == 0, typecheck.stdout + typecheck.stderr
    build = subprocess.run(
        ["npm", "run", "build"], cwd=str(copied_web),
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    assert build.returncode == 0, build.stdout + build.stderr
    out = copied_web / "dist"
    assert (out / "index.html").is_file()
    assert (out / "demo" / "index.html").is_file()
    return typecheck.stdout + build.stdout
