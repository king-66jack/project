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


def test_glossary_payload_ships_only_course_tables():
    """T-058：安装包携带 ../glossary → resources\\glossary，且只带各 course 的 glossary.json。

    构建中间物（materials/、candidates.tsv、zh_review.tsv、mine_candidates.json、
    term_pool.json）不得随包；filter 必须留下 */glossary.json。
    """
    entries = _load_config().get("extraResources") or []
    glossary_entry = next((entry for entry in entries if entry.get("from") == "../glossary"), None)
    assert glossary_entry is not None, [entry.get("from") for entry in entries]
    assert glossary_entry.get("to") == "glossary", glossary_entry
    filters = glossary_entry.get("filter") or []
    assert filters, glossary_entry
    assert any("glossary.json" in item for item in filters), filters
    assert not any("glossary.json" not in item and not item.startswith("!") for item in filters), filters
    for excluded in ("**/materials/**", "**/candidates.tsv", "**/zh_review.tsv",
                     "**/mine_candidates.json", "**/term_pool.json"):
        # Either excluded explicitly, or already unreachable because only
        # */glossary.json is included.
        assert excluded in filters or "**/glossary.json" in filters, filters
    # 该段不得再引入按目录名剔除 models 的通配（与上面全局检测器同口径）。
    assert not [item for item in filters if _is_models_dir_glob(item)], filters


def test_glossary_payload_files_exist_in_repo():
    """静态护栏：打包源目录存在，且 cs168 表可解析、条目非空（DESIGN §11.4 记载 569 条）。"""
    import json

    glossary_root = REPO_ROOT / "glossary"
    assert glossary_root.is_dir(), "缺失目录 {0}".format(glossary_root)
    table = glossary_root / "cs168" / "glossary.json"
    assert table.is_file(), table
    payload = json.loads(table.read_text(encoding="utf-8"))
    assert payload.get("course") == "cs168", payload.get("course")
    terms = payload.get("terms")
    assert isinstance(terms, list) and len(terms) >= 500, len(terms or [])
    # 表目录下的构建中间物存在，但它们不得随包（filter 只留 */glossary.json）。
    assert (glossary_root / "cs168" / "candidates.tsv").is_file()
