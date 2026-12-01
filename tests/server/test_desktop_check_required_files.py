"""Backend fix regression: CosyVoice3 published snapshot has no spk2info.pt.

The file is optional in CosyVoice's frontend (loaded only when present), so it
must not appear in the required-file manifest for Fun-CosyVoice3-0.5B-2512.
Runs headlessly on server/asr/.venv/Scripts/python.exe -m pytest.
"""
from __future__ import annotations

import sys
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = TESTS_DIR.parent
SERVER_DIR = REPO_ROOT / "server"

sys.path.insert(0, str(SERVER_DIR))
import desktop_check as dc  # noqa: E402

MODEL = "Fun-CosyVoice3-0.5B-2512"


def test_cosyvoice3_required_files_exclude_spk2info():
    """必需清单不含 spk2info.pt，且未误删其余真实必需文件。"""
    files = dc.MODEL_MIN_BYTES[MODEL]
    names = [name for name, _size in files]
    assert "spk2info.pt" not in names, names
    assert {"llm.pt", "flow.pt", "hift.pt", "campplus.onnx"} <= set(names), names
