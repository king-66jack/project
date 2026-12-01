"""干净装机回归：electron-builder 过滤器不得按目录名剔除 models 代码包。

背景：extraResources 曾有 '!**/models/**' 通配，把
server/tts/CosyVoice/third_party/Matcha-TTS/matcha/models（纯 .py 代码，
CosyVoice 硬依赖）从安装包剔除，安装后配音阶段 ModuleNotFoundError: matcha.models。
PyYAML 解析只取列表项，注释里的同名文本不构成回归。

DUBSTUDIO_BUILDER_YML 环境变量可指向临时 yml 副本，用于离线验证本测试的红色路径；
不设置时始终读取仓库真实配置。
"""
from __future__ import annotations

import os
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BUILDER_YML = REPO_ROOT / "web" / "desktop" / "electron-builder.yml"
MATCHA_MODELS_DIR = (REPO_ROOT / "server" / "tts" / "CosyVoice" / "third_party"
                     / "Matcha-TTS" / "matcha" / "models")


def _builder_yml_path() -> Path:
    override = os.environ.get("DUBSTUDIO_BUILDER_YML")
    return Path(override) if override else DEFAULT_BUILDER_YML


def _load_config() -> dict:
    config = yaml.safe_load(_builder_yml_path().read_text(encoding="utf-8"))
    assert isinstance(config, dict), config
    return config


def _iter_filter_lists(node):
    """遍历配置里所有名为 filter 的列表（files 段与 extraResources 段）。"""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "filter" and isinstance(value, list):
                yield value
            else:
                yield from _iter_filter_lists(value)
    elif isinstance(node, list):
        for item in node:
            yield from _iter_filter_lists(item)


def _is_models_dir_glob(item) -> bool:
    """识别 '!**/models/**' / '**/models/**' 这类按目录名通配的排除项。"""
    if not isinstance(item, str):
        return False
    normalized = item.strip().lstrip("!").strip().strip('"').strip("'")
    segments = normalized.split("/")
    return "models" in segments and "*" in normalized


def test_no_models_directory_glob_in_any_filter_list():
    """任何 filter 列表都不得含按目录名剔除 models 的通配项（注释不算）。"""
    filters = list(_iter_filter_lists(_load_config()))
    assert filters, "配置中未找到任何 filter 列表，YAML 结构可能已变化"
    offenders = [item for filter_list in filters for item in filter_list
                 if _is_models_dir_glob(item)]
    assert not offenders, "发现 models 目录名通配（会剔除 matcha/models 代码包）: {0}".format(offenders)


def test_server_extra_resources_keeps_venv_exclusion():
    """../server 段仍须排除 venv，避免把解释器/依赖打进安装包。"""
    entries = _load_config().get("extraResources") or []
    server_entry = next((entry for entry in entries if entry.get("from") == "../server"), None)
    assert server_entry is not None, entries
    assert "!**/.venv/**" in server_entry.get("filter", []), server_entry.get("filter")


def test_matcha_models_package_dir_survives():
    """静态护栏：CosyVoice 硬依赖的 matcha/models 纯代码目录必须存在且含 .py 文件。"""
    assert MATCHA_MODELS_DIR.is_dir(), "缺失目录 {0}".format(MATCHA_MODELS_DIR)
    py_files = [p for p in MATCHA_MODELS_DIR.rglob("*.py") if p.is_file()]
    assert py_files, "目录 {0} 下没有 .py 文件".format(MATCHA_MODELS_DIR)


def test_models_glob_detector_rejects_regression_patterns():
    """检测器自检：经典回归写法必须被识别（不含 pytest 副作用）。"""
    for item in ("!**/models/**", "**/models/**", "!**/models", "models/**"):
        assert _is_models_dir_glob(item), item
    for item in ("!**/.venv/**", "**/*.pyc", "**/*", "!**/logs/**"):
        assert not _is_models_dir_glob(item), item
