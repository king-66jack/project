"""build 编排骨架（M6，ARCHITECTURE §7）：fetch / extract 落地，mine/match/compile 留 M8。

CLI:
    python -m glossary_engine.build --course <id> --step <fetch|extract|mine|match|compile>
        [--plugins-root P] [--glossary-root G] [--force]

- fetch:    version = plugin.fetch(materials_dir)；写 <glossary_root>/<course>/.version
- extract:  source_commit = 读 .version（缺失记 "manual"）；source_repo = plugin.source_repo；
            terms = plugin.extract(materials_dir)；validate_term_pool 通过后写 term_pool.json
- mine / match / compile: M8 实现
- 断点续跑约定（§12）：产物已存在时跳过，--force 强制重算。

引擎零课程知识：本模块不含任何课程专属逻辑（§7.3）。
"""

import argparse
import json
from pathlib import Path

from pipeline.config import GLOSSARY_DIR

from glossary_engine.base import CoursePlugin
from glossary_engine.loader import load_plugin
from glossary_engine.schema import validate_term_pool

STEPS = ("fetch", "extract", "mine", "match", "compile")


def build_fetch(plugin: CoursePlugin, course_dir: Path, *, force: bool = False) -> str | None:
    """fetch 步骤：调 plugin.fetch 取版本号并写入 <course_dir>/.version。

    已存在 .version 且未指定 force 时跳过（返回 None）。
    """
    version_path = course_dir / ".version"
    if not force and version_path.is_file():
        print(f"跳过（.version 已存在，--force 可强制重取）: {version_path}")
        return None

    course_dir.mkdir(parents=True, exist_ok=True)
    version = plugin.fetch(course_dir / "materials")
    version_path.write_text(str(version), encoding="utf-8")
    print(f"fetch 完成: {version_path} (version={version!r})")
    return str(version)


def build_extract(plugin: CoursePlugin, course_dir: Path, *, force: bool = False) -> dict | None:
    """extract 步骤：物料 -> Term 列表 -> term_pool.json。

    - source_commit 来自 <course_dir>/.version，缺失则记 "manual"（并警告）；
    - 组装 term_pool 后先 validate_term_pool 再落盘；
    - 已存在 term_pool.json 且未指定 force 时跳过（返回 None）。
    """
    out_path = course_dir / "term_pool.json"
    if not force and out_path.is_file():
        print(f"跳过（term_pool.json 已存在，--force 可强制重算）: {out_path}")
        return None

    version_path = course_dir / ".version"
    if version_path.is_file():
        source_commit = version_path.read_text(encoding="utf-8").strip()
    else:
        source_commit = "manual"
        print(f"警告: .version 缺失，source_commit 记为 manual: {version_path}")

    materials_dir = course_dir / "materials"
    terms = plugin.extract(materials_dir)
    pool = {
        "course": plugin.course_id,
        "source_repo": plugin.source_repo,
        "source_commit": source_commit,
        "terms": [term.to_dict() for term in terms],
    }
    validate_term_pool(pool)

    course_dir.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(pool, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"extract 完成: {out_path} (terms={len(pool['terms'])})")
    return pool


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(
        prog="glossary_engine.build",
        description="glossary build 编排：fetch/extract 落地（M6），mine/match/compile 留 M8")
    parser.add_argument("--course", required=True, help="课程 ID（glossary_plugins/<course_id>）")
    parser.add_argument("--step", required=True, choices=STEPS, help="编排步骤")
    parser.add_argument("--plugins-root", default=None,
                        help="插件根目录覆盖（默认 <asr>/glossary_plugins）")
    parser.add_argument("--glossary-root", default=None,
                        help="数据根目录覆盖（默认 PROJECT_ROOT/glossary）")
    parser.add_argument("--force", action="store_true", help="产物已存在时强制重算")
    args = parser.parse_args(argv)

    plugin = load_plugin(args.course, plugins_root=args.plugins_root)
    root = Path(args.glossary_root) if args.glossary_root is not None else GLOSSARY_DIR
    course_dir = root / plugin.course_id

    if args.step == "fetch":
        build_fetch(plugin, course_dir, force=args.force)
    elif args.step == "extract":
        build_extract(plugin, course_dir, force=args.force)
    elif args.step in ("mine", "match", "compile"):
        raise NotImplementedError("M8 实现")


if __name__ == "__main__":
    main()
