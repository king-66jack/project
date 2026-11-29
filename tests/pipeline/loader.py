"""Explicit file loading avoids the legacy pipeline/asr/pipeline package shadowing."""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def load_production(name):
    path = ROOT / "pipeline" / f"{name}.py"
    module_name = f"acceptance_{name}"
    if module_name in sys.modules:
        return sys.modules[module_name]
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module
