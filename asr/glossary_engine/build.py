"""build 编排骨架（M6 落地 fetch/extract；M8 落地 mine/match/compile/glossary）。

CLI:
    python -m glossary_engine.build --course <id> --step <fetch|extract|mine|match|compile|glossary>
        [--plugins-root P] [--glossary-root G] [--video V] [--force]

- fetch:    version = plugin.fetch(materials_dir)；写 <glossary_root>/<course>/.version
- extract:  source_commit = 读 .version（缺失记 "manual"）；source_repo = plugin.source_repo；
            terms = plugin.extract(materials_dir)；validate_term_pool 通过后写 term_pool.json
- mine:     --video 必填；TRANSCRIPT_DIR/<video>/full.txt -> ASR 候选 ->
            mine_candidates.json（可再生中间产物，按视频覆盖，幂等重算）
- match:    mine_candidates.json + term_pool.json -> candidates.tsv（审核点 1 表；
            写表后打印审核指引并停止，人工填写 decision 列后继续）
- compile:  candidates.tsv decision 编译（review.compile_candidates）+
            Ollama zh/policy 批量提案（zh_compile，契约 §11、提示词外置
            templates/ R10）-> zh_review.tsv（审核点 2 表；写表后停止）
- glossary: zh_review.tsv 审核决策（review.apply_zh_review）-> glossary.json
            （validate_glossary 通过后落盘，NLP-A 术语匹配的运行期输入）
- 断点续跑约定（§12）：产物已存在时跳过，--force 强制重算。

引擎零课程知识：本模块不含任何课程专属逻辑（§7.3）。
"""

import argparse
import json
from pathlib import Path

from pipeline.config import GLOSSARY_DIR, load_config

from glossary_engine.base import CoursePlugin
from glossary_engine.loader import load_plugin
from glossary_engine.match import match_candidates
from glossary_engine.mine import mine_transcript
from glossary_engine.review import (
    apply_zh_review,
    compile_candidates,
    generate_candidates_tsv,
    generate_zh_review_tsv,
    read_candidates_tsv,
    read_zh_review_tsv,
)
from glossary_engine.schema import validate_glossary, validate_term_pool
from glossary_engine.zh_compile import check_llm_ready, propose_zh

STEPS = ("fetch", "extract", "mine", "match", "compile", "glossary")


def _read_existing_glossary(course_dir: Path) -> dict | None:
    """读既有 glossary.json；缺失/损坏返回 None（compile 可独立跑）。"""
    path = course_dir / "glossary.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"警告: 既有 glossary.json 解析失败，compile 不并入: {path} ({exc})")
        return None
    return data if isinstance(data, dict) else None


def merge_manual_supplements(compiled: list[dict], glossary: dict | None):
    """并入既有 glossary 的 source=manual:supplement 条目（Part 0 根因）。

    缺失条目追加（保序）；同名条目以既有 glossary 的 zh/policy 为人工
    直接修订，优先于 zh_review 提案。返回 (terms, manual_by_name)。
    """
    manual = {}
    if isinstance(glossary, dict):
        manual = {
            str(term["term"]): term
            for term in glossary.get("terms", [])
            if isinstance(term, dict)
            and term.get("source") == "manual:supplement"
        }
    if not manual:
        return compiled, {}
    by_name = {term["term"]: term for term in compiled}
    out = list(compiled)
    for name, term in manual.items():
        target = by_name.get(name)
        if target is None:
            out.append({**term, "aliases": list(term.get("aliases", []))})
        else:
            target["zh"] = term.get("zh", "")
            target["policy"] = term.get("policy", "")
    return out, manual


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


def build_mine(
    plugin: CoursePlugin,
    course_dir: Path,
    *,
    video: str | None,
    transcript_dir=None,
    cfg: dict | None = None,
) -> dict:
    """mine 步骤：TRANSCRIPT_DIR/<video>/full.txt -> ASR 候选 -> mine_candidates.json。

    - --video 必填（候选按视频挖掘，卡片：字典无关三信号 + mining.min_freq）；
    - 产物 {"course", "videos": {video: [candidate...]}}，同名视频条目重跑覆盖
      （确定性重算，天然幂等）；mine_candidates.json 为可再生中间产物
      （.gitignore 忽略，不进仓）。
    """
    if not video:
        raise ValueError("mine 步骤需要 --video（候选按视频的 full.txt 挖掘）")
    candidates = mine_transcript(video, transcript_dir=transcript_dir, cfg=cfg)

    state_path = course_dir / "mine_candidates.json"
    state: dict = {"course": plugin.course_id, "videos": {}}
    if state_path.is_file():
        try:
            existing = json.loads(state_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            print(f"警告: mine_candidates.json 解析失败，重建: {state_path}")
            existing = None
        if isinstance(existing, dict) and isinstance(existing.get("videos"), dict):
            state["videos"] = existing["videos"]
    state["videos"][video] = candidates

    course_dir.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"mine 完成: {state_path} (video={video!r}, candidates={len(candidates)})")
    return state


def build_match(course_dir: Path, *, cfg: dict | None = None) -> list[dict]:
    """match 步骤：mine_candidates.json + term_pool.json -> candidates.tsv（审核点 1）。

    - mine_candidates.json 缺失 -> 报错提示先跑 --step mine --video <video>；
    - 行按 count×score 降序写入，decision 列留空待人工填写；
    - 写表后打印审核指引；返回行列表（人工审核是流程停点，本函数不等待）。
    """
    cfg = cfg if cfg is not None else load_config()

    state_path = course_dir / "mine_candidates.json"
    if not state_path.is_file():
        raise FileNotFoundError(
            f"mine_candidates.json 缺失: {state_path}"
            "（先运行 --step mine --video <video>）")
    state = json.loads(state_path.read_text(encoding="utf-8"))

    pool_path = course_dir / "term_pool.json"
    if not pool_path.is_file():
        raise FileNotFoundError(
            f"term_pool.json 缺失: {pool_path}（先运行 --step extract）")
    pool = json.loads(pool_path.read_text(encoding="utf-8"))
    validate_term_pool(pool)

    candidates = [
        candidate
        for video_candidates in state.get("videos", {}).values()
        for candidate in video_candidates
    ]
    rows = match_candidates(candidates, pool["terms"], cfg)
    tsv_path = course_dir / "candidates.tsv"
    # 审核点 1 是人工产物：重跑 match 时保留既有 decision，并把本次未再
    # 命中的既有行追加回去（生成/追加语义），新行 decision 留空。
    if tsv_path.is_file():
        existing = read_candidates_tsv(tsv_path)
        existing_by_key = {
            (row.get("kind", ""), row.get("asr_text", ""),
             row.get("suggested_term", "")): row
            for row in existing
        }
        for row in rows:
            old = existing_by_key.pop(
                (row.get("kind", ""), row.get("asr_text", ""),
                 row.get("suggested_term", "")), None)
            if old is not None:
                row["decision"] = old.get("decision", "")
        rows.extend(existing_by_key.values())
    generate_candidates_tsv(rows, tsv_path)
    print(f"match 完成: {tsv_path} (rows={len(rows)})")
    print()
    print("=" * 72)
    print("⚠ 审核点 1：请人工审核 candidates.tsv（禁止自我批准）")
    print(f"  表格: {tsv_path}")
    print("  操作: 填写 decision 列（y = 纳入 -> Tier A；n = 剔除；留空 = 未审）")
    print("  指引: scrutinize 短/常见词别名与假别名（如 \"In IP\"、\"Core\"），疑似即 n；")
    print("        补充候选里的人名/裸缩写（Nagle/Jacobson/TCP/UDP）确认拼写后 y")
    print("  审核完成后回复 continue 进入 zh 提案阶段")
    print("=" * 72)
    return rows


def build_compile(course_dir: Path, *, force: bool = False, cfg: dict | None = None) -> list[dict]:
    """compile 步骤：candidates.tsv decision 编译 + zh/policy 提案 -> zh_review.tsv（审核点 2）。

    - zh 阶段前置检查（卡片）：llm.model 非 FILL_ME_OLLAMA_TAG 且 Ollama
      可达且模型已拉取，未通过抛 RuntimeError 停止；
    - 断点续跑（§12）：zh_review.tsv 已存在则跳过 LLM 与写表（编译本身
      纯函数、重算便宜，返回编译术语保持返回类型一致），--force 强制重算；
    - candidates.tsv / term_pool.json 缺失 -> 报错提示先跑前置步骤。
    """
    cfg = cfg if cfg is not None else load_config()

    review_path = course_dir / "zh_review.tsv"
    existing_glossary = _read_existing_glossary(course_dir)
    if not force and review_path.is_file():
        print(f"跳过（zh_review.tsv 已存在，--force 可强制重算）: {review_path}")
        rows = read_candidates_tsv(course_dir / "candidates.tsv")
        pool = json.loads((course_dir / "term_pool.json").read_text(encoding="utf-8"))
        validate_term_pool(pool)
        compiled, stats = compile_candidates(rows, pool["terms"])
        compiled, manual = merge_manual_supplements(compiled, existing_glossary)
        print(f"compile（重算，未调 LLM）: 术语 {len(compiled)} 项；"
              f"新增 {len(stats['supplements_added'])} / 升 A {len(stats['promoted'])}"
              f" / 并入 manual:supplement {len(manual)}")
        return compiled

    tsv_path = course_dir / "candidates.tsv"
    if not tsv_path.is_file():
        raise FileNotFoundError(
            f"candidates.tsv 缺失: {tsv_path}（先运行 --step match 并完成审核点 1）")
    rows = read_candidates_tsv(tsv_path)

    pool_path = course_dir / "term_pool.json"
    if not pool_path.is_file():
        raise FileNotFoundError(
            f"term_pool.json 缺失: {pool_path}（先运行 --step extract）")
    pool = json.loads(pool_path.read_text(encoding="utf-8"))
    validate_term_pool(pool)

    compiled, stats = compile_candidates(rows, pool["terms"])
    compiled, manual = merge_manual_supplements(compiled, existing_glossary)
    print(f"compile 完成: 纠错 y/n/未审 = {stats['correction_y']}/"
          f"{stats['correction_n']}/{stats['correction_blank']}，"
          f"补充 y/n/未审 = {stats['supplement_y']}/{stats['supplement_n']}/"
          f"{stats['supplement_blank']}；升 A {len(stats['promoted'])} 项，"
          f"加 alias {stats['aliases_added']} 个，"
          f"新增术语 {len(stats['supplements_added'])} 项 {stats['supplements_added']}"
          f"；并入 manual:supplement {len(manual)} 项")

    check_llm_ready(cfg)  # zh 阶段前置检查（卡片：否则停止提示）
    proposals = propose_zh(compiled, cfg)
    # B2/B3：既有 glossary 的 zh/policy 优先于新提案，对所有 source 生效。
    existing_by = {
        str(t["term"]): t for t in (existing_glossary or {}).get("terms", [])
    }
    preserved: set[str] = set()
    for name, proposal in proposals.items():
        old = existing_by.get(name)
        if old is None:
            continue
        old_zh, old_policy = str(old.get("zh", "")), str(old.get("policy", ""))
        if (old_zh != str(proposal.get("zh", ""))
                or old_policy != str(proposal.get("policy", ""))):
            proposal["zh"], proposal["policy"] = old_zh, old_policy
            preserved.add(name)
    # 人工 direct 修订（manual:supplement）同样保留并标注。
    for name, term in manual.items():
        value = {"zh": str(term.get("zh", "")),
                 "policy": str(term.get("policy", ""))}
        if proposals.get(name) != value:
            preserved.add(name)
        proposals[name] = value
    generate_zh_review_tsv(compiled, proposals, review_path, preserved=preserved)
    print(f"zh 提案完成: {review_path} (terms={len(compiled)})")
    print()
    print("=" * 72)
    print("⚠ 审核点 2：请人工审核 zh_review.tsv（禁止自我批准）")
    print(f"  表格: {review_path}")
    print("  操作: y = 采纳（可先改写 policy_proposed/zh_proposed 单元格）；"
          "n = 弃用提案改用兜底（zh=term 本身、policy=keep）；留空 = 未审默认采纳")
    print("  审核完成后回复 continue 进入 glossary.json 生成与 NLP-A 接线")
    print("=" * 72)
    return compiled


def build_glossary(course_dir: Path, *, force: bool = False) -> dict | None:
    """glossary 步骤：zh_review.tsv 审核决策 -> glossary.json（M8 Phase 3）。

    - 前置：zh_review.tsv / candidates.tsv / term_pool.json 缺失 -> 报错提示
      （人工审核点 1 / 2 未完成则产物缺失，属流程停点）；
    - 编译重算（compile_candidates 纯函数、确定性）后应用审核决策
      （apply_zh_review），过 validate_glossary 再落盘；
    - 断点续跑（§12）：glossary.json 已存在则校验后跳过，--force 强制重算。
    """
    out_path = course_dir / "glossary.json"
    if not force and out_path.is_file():
        glossary = json.loads(out_path.read_text(encoding="utf-8"))
        validate_glossary(glossary)
        print(f"跳过（glossary.json 已存在，--force 可强制重算）: {out_path}")
        return glossary

    review_path = course_dir / "zh_review.tsv"
    if not review_path.is_file():
        raise FileNotFoundError(
            f"zh_review.tsv 缺失: {review_path}"
            "（先运行 --step compile 并完成审核点 2 人工审核）")
    zh_rows = read_zh_review_tsv(review_path)

    tsv_path = course_dir / "candidates.tsv"
    if not tsv_path.is_file():
        raise FileNotFoundError(
            f"candidates.tsv 缺失: {tsv_path}（先运行 --step match 并完成审核点 1）")
    rows = read_candidates_tsv(tsv_path)

    pool_path = course_dir / "term_pool.json"
    if not pool_path.is_file():
        raise FileNotFoundError(
            f"term_pool.json 缺失: {pool_path}（先运行 --step extract）")
    pool = json.loads(pool_path.read_text(encoding="utf-8"))
    validate_term_pool(pool)

    compiled, stats = compile_candidates(rows, pool["terms"])
    existing_glossary = _read_existing_glossary(course_dir)
    compiled, manual = merge_manual_supplements(compiled, existing_glossary)
    print(f"compile（重算）: 纠错 y/n/未审 = {stats['correction_y']}/"
          f"{stats['correction_n']}/{stats['correction_blank']}，"
          f"补充 y/n/未审 = {stats['supplement_y']}/{stats['supplement_n']}/"
          f"{stats['supplement_blank']}；升 A {len(stats['promoted'])} 项，"
          f"加 alias {stats['aliases_added']} 个，"
          f"新增术语 {len(stats['supplements_added'])} 项"
          f"；并入 manual:supplement {len(manual)} 项")

    # B2：既有 glossary 的 zh/policy 对全部 source 优先于 zh_review 提案。
    reviewed = {row.get("term", "") for row in zh_rows}
    existing_by = {
        str(t["term"]): t for t in (existing_glossary or {}).get("terms", [])
    }
    for name, old in existing_by.items():
        if name not in reviewed:
            zh_rows.append({
                "term": name,
                "tier": old.get("tier", "A"),
                "policy_proposed": old.get("policy", ""),
                "zh_proposed": old.get("zh", ""),
                "decision": "y",
                "preserved_manual": "y",
            })
    terms = apply_zh_review(compiled, zh_rows)
    for term in terms:
        old = existing_by.get(term["term"])
        if old is not None:
            term["zh"] = old.get("zh", term["zh"])
            term["policy"] = old.get("policy", term["policy"])
    decisions = [row.get("decision", "").strip().casefold() for row in zh_rows]
    print(f"zh 审核应用: y={decisions.count('y')} "
          f"n={decisions.count('n')}（弃用提案走兜底）"
          f"未审={decisions.count('')}（默认采纳提案）")

    glossary = {
        "course": pool["course"],
        "source_repo": pool["source_repo"],
        "source_commit": pool["source_commit"],
        "terms": terms,
    }
    validate_glossary(glossary)

    course_dir.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(glossary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    keep = sum(1 for term in terms if term["policy"] == "keep")
    print(f"glossary 完成: {out_path} "
          f"(terms={len(terms)}, keep={keep}, translate={len(terms) - keep})")
    return glossary


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(
        prog="glossary_engine.build",
        description="glossary build 编排：fetch/extract/mine/match/compile/glossary（M6+M8）")
    parser.add_argument("--course", required=True, help="课程 ID（glossary_plugins/<course_id>）")
    parser.add_argument("--step", required=True, choices=STEPS, help="编排步骤")
    parser.add_argument("--plugins-root", default=None,
                        help="插件根目录覆盖（默认 <asr>/glossary_plugins）")
    parser.add_argument("--glossary-root", default=None,
                        help="数据根目录覆盖（默认 PROJECT_ROOT/glossary）")
    parser.add_argument("--video", default=None,
                        help="mine 步骤的转写视频名（不含扩展名；mine 必填）")
    parser.add_argument("--force", action="store_true", help="产物已存在时强制重算")
    args = parser.parse_args(argv)

    plugin = load_plugin(args.course, plugins_root=args.plugins_root)
    root = Path(args.glossary_root) if args.glossary_root is not None else GLOSSARY_DIR
    course_dir = root / plugin.course_id

    if args.step == "fetch":
        build_fetch(plugin, course_dir, force=args.force)
    elif args.step == "extract":
        build_extract(plugin, course_dir, force=args.force)
    elif args.step == "mine":
        build_mine(plugin, course_dir, video=args.video)
    elif args.step == "match":
        build_match(course_dir)
    elif args.step == "compile":
        build_compile(course_dir, force=args.force)
    elif args.step == "glossary":
        build_glossary(course_dir, force=args.force)


if __name__ == "__main__":
    main()
