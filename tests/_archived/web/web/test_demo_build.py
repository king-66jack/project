"""T-024 one build, independent relative demo assets and no production entry."""
from __future__ import annotations

import re
from pathlib import Path


def test_single_build_outputs_production_and_relative_static_demo(frontend_build):
    root = Path(__file__).resolve().parent / ".tmp" / "build_workspace" / "web" / "dist"
    production = (root / "index.html").read_text(encoding="utf-8")
    demo = (root / "demo" / "index.html").read_text(encoding="utf-8")
    assert "built in" in frontend_build
    assert "Demo 演示" not in production
    assert "/demo/" not in production
    assert re.search(r'<script[^>]+src="\./assets/[^"]+\.js"', demo)
    assert re.search(r'<link[^>]+href="\./assets/[^"]+\.css"', demo)
    assert not re.search(r'(?:src|href)="/', demo)
    for name in ("sample.mp4", "sample.wav", "bilingual.srt", "zh.srt"):
        assert (root / "demo" / name).stat().st_size > 0
    bundles = "\n".join(path.read_text(encoding="utf-8") for path in (root / "assets").glob("*.js"))
    assert "/api/" in bundles
    assert "Demo 演示" not in bundles
