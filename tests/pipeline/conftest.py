"""Shared fixtures for frozen T-008/T-011/T-012 acceptance tests."""
import importlib
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="session")
def tts():
    """Import the production entry without loading the unavailable CosyVoice runtime.

    Only the model factory is stubbed; all timeline/audio/manifest logic under test is
    the real pipeline/subtitle_to_audio.py implementation.
    """
    from loader import load_production
    # The ASR venv intentionally does not contain the TTS runtime. Stub only
    # AutoModel even when a partial CosyVoice source tree is importable.
    cosyvoice = types.ModuleType("cosyvoice")
    cli = types.ModuleType("cosyvoice.cli")
    module = types.ModuleType("cosyvoice.cli.cosyvoice")
    module.AutoModel = object
    cosyvoice.cli = cli
    cli.cosyvoice = module
    sys.modules.update({"cosyvoice": cosyvoice, "cosyvoice.cli": cli,
                        "cosyvoice.cli.cosyvoice": module})
    return load_production("subtitle_to_audio")


@pytest.fixture(scope="session")
def rendered(tmp_path_factory):
    """Run real CPU Compress -> Render on a small synthetic bilingual sample."""
    from loader import load_production
    compress = load_production("stage3_compress")
    render = load_production("stage4_render")
    from media_fixtures import make_inputs

    root = tmp_path_factory.mktemp("render_integration")
    inputs = make_inputs(root, compress.FFMPEG)
    out = root / "output"
    cpayload = compress.compress(*map(str, inputs), str(root / "compress"))
    audit = render.render_video(
        str(root / "compress" / "compressed_silent.mp4"),
        str(root / "compress" / "final.wav"),
        str(root / "compress" / "bilingual.srt"),
        str(out / "final.mp4"), compress_map=str(root / "compress" / "compress_map.json"),
        work_dir=str(root / "render_work"))
    return root, cpayload, audit
