"""NLP-A 词级清理（M3，ARCHITECTURE 阶段 3.2、§6 校验门、R6/R9）。

识别语气词与相邻重复词，产出 delete edits，统一提交 validate_edits
（tier_a_spans 为空）；通过者写 REFINE_DIR/<video>/edits.json，
被拒者写 rejected.json（复用 edits.write_rejected，R6：禁止静默丢弃）。
不做术语匹配（M8）、断句（M4）、LLM 调用（3.4）、标点转移。

规则（卡片 A/B/C）：
  A. 语气词：normalize_text(word.text) ∈ edits.filler_whitelist
     -> 候选 delete [i, i]，reason="filler:<词>"。
  B. 相邻重复：当前词归一化 == 源词流上一词的归一化，且当前词 ∈
     edits.dedup_whitelist -> 候选 delete 当前词（保留首次出现），
     reason="dup:<词>"；连续三词及以上逐一删除。
  C. 只处理源词流上的相邻关系：语气词也占据源流位置（其归一化参与
     上一词比较），因此 "the um the" 的第二个 the 不删，属已知限制，
     禁止扩大范围。

预期行为（不得当作 bug 修）：
  - 密度门可能拒绝密集语气词簇中的部分删除，这是保守设计，
    不放宽、不绕过校验门；
  - 语气词候选占比 > edits.filler_warn_ratio 时打印显著警告
    （可能白名单误伤），仅告警不中断。

诊断（只统计不处理，禁止实现标点转移）：被删词中携带句末标点
（. ? !；检查词文本与该词标注 punct_after）的数量，打印并写入
完成报告，数量可观时由后续里程碑决策。

写回策略（按 source 分区合并，F）：保留 edits.json 中已有非 nlp
source 条目（例如其他阶段写入的 source="llm"），只替换 source="nlp"
条目；禁止整文件覆盖导致其他阶段成果丢失。

断点续跑：edits.json 已存在则跳过，--force 重建（I）。
零候选也写空列表，表示该阶段已执行（J）。

CLI：python -m pipeline.nlp_a --video <video> [--force]
"""

import argparse
import json
import sys
from pathlib import Path

from pipeline.config import (
    ALIGNMENT_DIR,
    GLOSSARY_DIR,
    REFINE_DIR,
    SCRIPT_DIR,
    load_config,
)
from pipeline.edits import normalize_text, validate_edits, write_rejected
from pipeline.schema import Annotation, Edit, Word

_SENTENCE_END_PUNCT = (".", "?", "!")


def scan_candidates(words: list[Word], cfg: dict) -> list[Edit]:
    """按规则 A/B/C 扫描词流，产出候选 delete edits（未过校验门）。

    纯函数：不读写文件；白名单来自 cfg["edits"]（R9）。
    """
    edits_cfg = cfg["edits"]
    filler_set = {normalize_text(t) for t in edits_cfg["filler_whitelist"]}
    dedup_set = {normalize_text(t) for t in edits_cfg["dedup_whitelist"]}

    candidates: list[Edit] = []
    prev_norm: str | None = None  # 源词流上一词的归一化（规则 C 的相邻锚点）
    for i, word in enumerate(words):
        norm = normalize_text(word.text)
        if norm in filler_set:
            # 规则 A：语气词候选；占据源流位置 -> 隔断相邻重复（规则 C）
            candidates.append(Edit(
                op="delete", span=(i, i), text=None,
                source="nlp", reason=f"filler:{word.text}"))
            prev_norm = norm
            continue
        if norm in dedup_set and prev_norm is not None and norm == prev_norm:
            # 规则 B：与上一词相邻重复 -> 删当前词，保留首次出现
            candidates.append(Edit(
                op="delete", span=(i, i), text=None,
                source="nlp", reason=f"dup:{word.text}"))
            prev_norm = norm  # 连续三词及以上：锚点不变值，逐词继续
            continue
        prev_norm = norm
    return candidates


def resolve_glossary(
    video: str,
    *,
    courses_path: Path | None = None,
    glossary_dir: Path | None = None,
) -> dict | None:
    """courses.yaml 找 video 所属 course -> GLOSSARY_DIR/<course>/glossary.json。

    未映射 / 文件缺失 / courses.yaml 为空或缺失 -> 警告 + 返回 None，
    禁止抛异常（M8 起由术语匹配消费；本步仅预留接口）。
    """
    courses_path = (
        courses_path if courses_path is not None else SCRIPT_DIR / "courses.yaml")
    glossary_dir = glossary_dir if glossary_dir is not None else GLOSSARY_DIR

    try:
        data = load_config(courses_path)
    except (FileNotFoundError, ValueError) as exc:
        print(f"警告: 读取 {courses_path} 失败，跳过术语匹配: {exc}")
        return None

    courses = data.get("courses") if isinstance(data, dict) else None
    if not isinstance(courses, dict) or not courses:
        print(f"警告: {courses_path} 无 courses 映射，跳过术语匹配")
        return None

    course_name = None
    for name, course_cfg in courses.items():
        videos = course_cfg.get("videos", []) if isinstance(course_cfg, dict) else []
        if video in videos:
            course_name = name
            break
    if course_name is None:
        print(f"警告: {video} 未映射到任何 course，跳过术语匹配")
        return None

    glossary_path = glossary_dir / course_name / "glossary.json"
    if not glossary_path.exists():
        print(f"警告: 术语表缺失，跳过术语匹配: {glossary_path}")
        return None
    try:
        with glossary_path.open("r", encoding="utf-8") as f:
            return json.load(f)
    except json.JSONDecodeError as exc:
        print(f"警告: 术语表解析失败，跳过术语匹配: {glossary_path} ({exc})")
        return None


def build_glossary_edits(
    words: list[Word],
    annotations: list[Annotation],
    glossary: dict,
    cfg: dict,
) -> list[Edit]:
    """术语匹配 edits（M8 实现；本步为桩，恒返回空列表）。

    签名保持稳定：words 为全局词流；annotations 与 words 等长同序
    （M2 产出）；glossary 为 resolve_glossary 的返回值（调用方保证非
    None）；cfg 为 load_config() 结果。禁止在本步实现模糊匹配。
    """
    return []


def _count_sentence_end_punct(
    accepted: list[Edit],
    words: list[Word],
    annotations: list[Annotation],
) -> int:
    """诊断计数：被删词中携带句末标点（. ? !）的数量（只统计不处理）。"""
    count = 0
    for edit in accepted:
        word = words[edit.span[0]]
        carried = word.text + annotations[edit.span[0]].punct_after
        if any(ch in _SENTENCE_END_PUNCT for ch in carried):
            count += 1
    return count


def _load_kept_edits(edits_path: Path) -> list[dict]:
    """读取 edits.json 中已有的非 nlp source 条目（F：按 source 分区合并）。"""
    if not edits_path.exists():
        return []
    with edits_path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError(f"edits.json 顶层必须是数组: {edits_path}")
    return [
        item for item in data
        if isinstance(item, dict) and item.get("source") != "nlp"
    ]


def process_video(
    video: str,
    force: bool = False,
    *,
    alignment_dir: Path | None = None,
    refine_dir: Path | None = None,
) -> dict:
    """处理一个视频：扫描候选 -> 统一过校验门 -> 分区合并写回。

    alignment_dir / refine_dir 缺省用模块常量（测试注入临时目录用）。
    返回诊断摘要 dict；断点续跑命中时返回 {}。
    """
    base_alignment = alignment_dir if alignment_dir is not None else ALIGNMENT_DIR
    base_refine = refine_dir if refine_dir is not None else REFINE_DIR
    video_refine_dir = base_refine / video
    edits_path = video_refine_dir / "edits.json"
    rejected_path = video_refine_dir / "rejected.json"

    if edits_path.exists() and not force:
        print(f"跳过（产物已存在，--force 可强制重算）: {edits_path}")
        return {}

    full_path = base_alignment / video / "full.json"
    with full_path.open("r", encoding="utf-8") as f:
        words = [Word.from_dict(item) for item in json.load(f)["words"]]

    annotations_path = video_refine_dir / "annotations.json"
    with annotations_path.open("r", encoding="utf-8") as f:
        annotations = [Annotation.from_dict(item) for item in json.load(f)]
    if len(annotations) != len(words):
        raise ValueError(
            f"annotations.json 与 full.json.words 长度不一致: "
            f"{len(annotations)} != {len(words)}")

    cfg = load_config()
    candidates = scan_candidates(words, cfg)

    # 术语接口预留（G）：缺表/未映射已在 resolve_glossary 内警告并返回 None
    glossary = resolve_glossary(video)
    glossary_edits = (
        build_glossary_edits(words, annotations, glossary, cfg)
        if glossary is not None else []
    )

    accepted, rejected = validate_edits(
        [*glossary_edits, *candidates], words, config=cfg)

    punct_count = _count_sentence_end_punct(accepted, words, annotations)

    filler_total = sum(1 for e in candidates if e.reason.startswith("filler:"))
    dup_total = len(candidates) - filler_total
    word_total = len(words)
    filler_ratio = filler_total / word_total if word_total else 0.0

    # 分区合并写回（F）：保留非 nlp 条目（原样、原序），替换 nlp 条目
    kept = _load_kept_edits(edits_path)
    video_refine_dir.mkdir(parents=True, exist_ok=True)
    with edits_path.open("w", encoding="utf-8") as f:
        json.dump(
            kept + [e.to_dict() for e in accepted],
            f,
            ensure_ascii=False,
            indent=2,
        )

    write_rejected(rejected, rejected_path)  # 复用 M1 落盘（R6）

    warn_ratio = float(cfg["edits"]["filler_warn_ratio"])
    if filler_ratio > warn_ratio:
        print(
            f"显著警告: 语气词占比 {filler_ratio:.2%} 超过 {warn_ratio}"
            "（可能白名单误伤），请人工核查；仅告警不中断"
        )

    print(f"NLP-A 完成: {edits_path}")
    print(
        f"  词总数={word_total} 语气词候选={filler_total} "
        f"重复词候选={dup_total} 接受={len(accepted)} 被拒={len(rejected)}"
    )
    print(f"  语气词占比={filler_ratio:.2%}")
    print(
        f"  句末标点诊断: 被删词中携带 . ? ! 的数量={punct_count}"
        "（本步只统计，不转移标点）"
    )
    return {
        "total_words": word_total,
        "filler_candidates": filler_total,
        "dup_candidates": dup_total,
        "accepted": len(accepted),
        "rejected": len(rejected),
        "filler_ratio": filler_ratio,
        "sentence_end_punct": punct_count,
        "edits_path": edits_path,
        "rejected_path": rejected_path,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="M3: NLP-A 词级清理（语气词与相邻重复 -> delete edits）")
    parser.add_argument("--video", required=True,
                        help="视频名（不含扩展名，即 alignment 子目录名）")
    parser.add_argument("--force", action="store_true",
                        help="忽略已存在产物，强制重算")
    args = parser.parse_args()

    try:
        process_video(args.video, force=args.force)
    except (FileNotFoundError, ValueError) as exc:
        print(f"错误: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
