"""插件发现与加载 + glossary.json 读取（M6，ARCHITECTURE §7.3）。

发现约定：glossary_plugins/<course_id>/plugin.py 暴露 Plugin 类（CoursePlugin 子类）。
所有路径函数接受可选 root 覆盖，测试可指向临时目录，不触碰真实 PROJECT_ROOT。
缺术语表 → 警告 + 返回 None，禁止抛异常（§7.3：管线照常跑通）。
"""

import importlib.util
import json
import sys
from pathlib import Path

from pipeline.config import GLOSSARY_DIR, SCRIPT_DIR

from glossary_engine.base import CoursePlugin
from glossary_engine.schema import validate_glossary

# <asr>/glossary_plugins —— 课程插件根目录（插件属代码，不进 glossary 数据区）
DEFAULT_PLUGINS_ROOT = SCRIPT_DIR / "glossary_plugins"


def load_plugin_from_path(path) -> CoursePlugin:
    """按显式路径加载插件（供测试与 load_plugin 复用）。

    path 可为 plugin.py 文件或其所在目录。校验 Plugin 是 CoursePlugin
    子类后实例化返回；文件缺失 / 未暴露 Plugin / 类型不符抛异常。
    """
    path = Path(path)
    plugin_path = path if path.is_file() else path / "plugin.py"
    if not plugin_path.is_file():
        raise FileNotFoundError(f"插件文件不存在: {plugin_path}")

    spec = importlib.util.spec_from_file_location(
        f"glossary_plugin_{plugin_path.parent.name}", plugin_path)
    if spec is None or spec.loader is None:
        raise ValueError(f"无法从路径加载插件模块: {plugin_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass 等依赖正确解包所需
    spec.loader.exec_module(module)

    plugin_cls = getattr(module, "Plugin", None)
    if plugin_cls is None:
        raise ValueError(f"插件未暴露 Plugin 类: {plugin_path}")
    if not (isinstance(plugin_cls, type) and issubclass(plugin_cls, CoursePlugin)):
        raise ValueError(f"Plugin 必须是 CoursePlugin 子类: {plugin_path} -> {plugin_cls!r}")
    return plugin_cls()


def load_plugin(course_id: str, plugins_root=None) -> CoursePlugin:
    """按发现约定加载课程插件：<plugins_root>/<course_id>/plugin.py。

    插件不存在抛 FileNotFoundError（信息含 course_id）；
    插件声明的 course_id 与目录名不一致抛 ValueError（§7.3 发现契约）。
    """
    root = Path(plugins_root) if plugins_root is not None else DEFAULT_PLUGINS_ROOT
    plugin_path = root / course_id / "plugin.py"
    if not plugin_path.is_file():
        raise FileNotFoundError(
            f"未找到课程插件: course_id={course_id!r}，期望路径 {plugin_path}")

    plugin = load_plugin_from_path(plugin_path)
    if plugin.course_id != course_id:
        raise ValueError(
            f"插件 course_id 与目录名不一致: 目录 {course_id!r}，"
            f"plugin.course_id={plugin.course_id!r}")
    return plugin


def list_courses(plugins_root=None) -> list[str]:
    """扫描 */plugin.py 返回 course_id 列表（排序）；根目录不存在返回 []。"""
    root = Path(plugins_root) if plugins_root is not None else DEFAULT_PLUGINS_ROOT
    if not root.is_dir():
        return []
    return sorted(p.parent.name for p in root.glob("*/plugin.py"))


def load_glossary(course_id: str, glossary_root=None) -> dict | None:
    """读 <glossary_root>/<course_id>/glossary.json，经 validate_glossary 后返回 dict。

    文件缺失 → 打印警告并返回 None（不抛异常，§7.3：跳过术语匹配照常跑通）；
    文件存在但非法 → ValueError 向上抛（数据损坏必须显式暴露）。
    """
    root = Path(glossary_root) if glossary_root is not None else GLOSSARY_DIR
    path = root / course_id / "glossary.json"
    if not path.is_file():
        print(f"警告: 术语表缺失，跳过术语匹配（§7.3）: {path}")
        return None

    with path.open("r", encoding="utf-8") as f:
        glossary = json.load(f)
    validate_glossary(glossary)
    return glossary
