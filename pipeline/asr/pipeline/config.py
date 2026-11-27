"""路径约定与 config.yaml 读取（ARCHITECTURE §3、R9）。

- 代码与文档在 SCRIPT_DIR（asr/），数据在 PROJECT_ROOT（其父目录）。
- 全项目数值参数唯一来源是 config.yaml（R9）：任何模块需要阈值/上限时，
  通过 load_config() 读取，禁止硬编码。
"""

from pathlib import Path

import yaml

# 数据根目录：本文件位于 <project>/pipeline/asr/pipeline/config.py，
# 因此 SCRIPT_DIR=<project>/pipeline/asr，PROJECT_ROOT=<project>。
SCRIPT_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = SCRIPT_DIR.parent.parent

RESOURCE_DIR = PROJECT_ROOT / "resource"
ALIGNMENT_DIR = RESOURCE_DIR / "alignment"
SUBTITLE_DIR = RESOURCE_DIR / "subtitle"
TRANSCRIPT_DIR = RESOURCE_DIR / "transcript"
REFINE_DIR = PROJECT_ROOT / "refine"
GLOSSARY_DIR = PROJECT_ROOT / "glossary"
CONFIG_PATH = SCRIPT_DIR / "config.yaml"


def load_config(path=None) -> dict:
    """读取 YAML 配置并返回 dict。

    path 为空时默认读 SCRIPT_DIR / "config.yaml"。
    文件不存在抛 FileNotFoundError；顶层不是映射抛 ValueError；
    空文件返回 {}。
    """
    config_path = Path(path) if path is not None else CONFIG_PATH

    with config_path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f)

    if data is None:
        return {}

    if not isinstance(data, dict):
        raise ValueError(f"配置顶层必须是映射: {config_path}")

    return data
