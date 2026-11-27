"""路径约定与 config.yaml 读取（ARCHITECTURE §3、R9）。

- 代码与文档在 SCRIPT_DIR（asr/），数据在 PROJECT_ROOT（其父目录）。
- 全项目数值参数唯一来源是 config.yaml（R9）：任何模块需要阈值/上限时，
  通过 load_config() 读取，禁止硬编码。
"""

from pathlib import Path

import yaml

# D:\you-can-do-it\asr —— 代码与文档（与 inference.py 的 SCRIPT_DIR 同一语义）
# 注意本文件位于 asr/pipeline/ 下，需向上一级才是 SCRIPT_DIR
SCRIPT_DIR = Path(__file__).resolve().parents[1]
# D:\you-can-do-it —— 数据根目录（config 现位于 pipeline/asr/pipeline/，需多退一级）
PROJECT_ROOT = SCRIPT_DIR.parent.parent

# D:\you-can-do-it\resource —— 现有数据目录（与 inference.py 一致）
RESOURCE_DIR = PROJECT_ROOT / "resource"
# D:\you-can-do-it\resource\alignment —— 事实层（只读，Stage 3 产物）
ALIGNMENT_DIR = RESOURCE_DIR / "alignment"
# D:\you-can-do-it\resource\subtitle —— 字幕输出目录（旧 SRT 与预览共用）
SUBTITLE_DIR = RESOURCE_DIR / "subtitle"
# D:\you-can-do-it\resource\transcript —— 转写纯文本 full.txt（与 inference.py 的
# TRANSCRIPT_DIR 同一语义；inference.py 自带常量，此处供 glossary_engine.mine 消费）
TRANSCRIPT_DIR = RESOURCE_DIR / "transcript"
# D:\you-can-do-it\refine —— 新：文本精修数据
REFINE_DIR = PROJECT_ROOT / "refine"
# D:\you-can-do-it\glossary —— 新：术语表数据
GLOSSARY_DIR = PROJECT_ROOT / "glossary"

# 基线配置文件（与 config.py 同级）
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
