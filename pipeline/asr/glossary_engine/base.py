"""课程插件基类（M6，ARCHITECTURE §7.3）。

引擎零课程知识：物料来源、解析、归一化全部由课程插件实现。
schema 即接口：extract 必须返回 pipeline.schema.Term 列表。
"""

from pathlib import Path

from pipeline.schema import Term


class CoursePlugin:
    """课程插件基类。

    子类必须设置 course_id 并实现 extract；source_repo 默认空串
    （manual 物料无仓库可 pin），可选覆盖 fetch。
    """

    course_id: str = ""
    source_repo: str = ""

    def fetch(self, dest: Path) -> str:
        """获取课程物料并 pin 版本（可选，M7 的 clone 入口）。

        dest 为物料落盘目录（<glossary_root>/<course_id>/materials）。
        默认无可获取物料，返回 "manual"，extract 由人工放置的物料工作。
        """
        return "manual"

    def extract(self, materials_dir: Path) -> list[Term]:
        """解析物料 -> list[Term]（必选，课程插件必须实现）。"""
        raise NotImplementedError("CoursePlugin.extract 必须由课程插件实现（§7.3）")
