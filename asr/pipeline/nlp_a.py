"""NLP-A 词级清理（M3 落地语气词/重复词；M8 落地术语匹配，§6/§7.2/§7.4）。

识别语气词与相邻重复词（M3）与术语灰区/纠错（M8），产出 delete/replace
edits（source 分 nlp/glossary），统一提交 validate_edits（Tier A span 经
glossary_tier_a_spans 豁免相似度，§6）；通过者写 REFINE_DIR/<video>/edits.json，
被拒者写 rejected.json（复用 edits.write_rejected，R6：禁止静默丢弃）。
不做断句（M4）、LLM 调用（3.4）、标点转移。

M3 规则（卡片 A/B/C）：
  A. 语气词：normalize_text(word.text) ∈ edits.filler_whitelist
     -> 候选 delete [i, i]，reason="filler:<词>"。
  B. 相邻重复：当前词归一化 == 源词流上一词的归一化，且当前词 ∈
     edits.dedup_whitelist -> 候选 delete 当前词（保留首次出现），
     reason="dup:<词>"；连续三词及以上逐一删除。
  C. 只处理源词流上的相邻关系：语气词也占据源流位置（其归一化参与
     上一词比较），因此 "the um the" 的第二个 the 不删，属已知限制，
     禁止扩大范围。

M8 术语匹配（运行期，§7.2/§7.4）：
  - surface = term/alias 经缩写折叠（"B G P"->"BGP"）后的规范串，
    按词数分组对源词流滑窗匹配（fuzz.ratio 与审核管道同式，R9 阈值）；
  - 窗口去空格长度 < min_fuzzy_term_len 的位置不做 fuzzy 打分（短窗口
    打分纯噪声，如 "or"≈"Core"）；精确/形态守卫先于打分且无副作用；
  - 精确相等（含纯大小写差异）与形态/空格变体（去空格+剥尾 s）->
    matched-no-op 不产编辑：显示文本是 ASR 原文切片（§9.5），大小写与
    合法形态差异非 ASR 错误（M8 审核点 1 同守卫）；翻译期 zh 命中走
    casefold，不受影响（§13）；
  - 短缩写（折叠串全大写且 <= glossary.acronym_max_len）：仅大小写敏感
    精确命中（AS ≠ as），其余差异不匹配、不打分；
  - fuzzy >= glossary.auto_apply_score 且 §6 同式 Levenshtein 归一距离
    <= 1-auto_apply_score 且 surface 去空格长度 >= min_fuzzy_term_len
    且 tier=A 且 surface >= 2 词 -> replace edit（替换文本=命中 pool 串；
    reason="glossary:A:<term>"，validate_edits 经 glossary_tier_a_spans
    豁免相似度）。Levenshtein 守卫依据 §13：fuzz 的 InDel 度量对功能词
    重合过宽（实测 "this network"≈"ISP Network" 0.87 触发误替换），
    与相似度门同式度量 <= 0.15 自洽收紧；
  - 其余 fuzzy >= glossary.gray_zone_low（含短术语非精确命中、Tier B/C
    全部 fuzzy 命中）-> 只产 glossary_ambiguous flag（§8.1；M10 仲裁
    accept -> edit source=llm 过全部门。运行期自动 replace 收窄为
    Tier A 多词 surface 的偏差依据见 §13：审核点 1 实测纠错候选
    27/27 全为误报，且 "packed"/"packets" InDel 0.77 属合法形态）。

glossary_ambiguous 分区写回（flags.json，与 nlp_b 对称）：本步只替换
glossary_ambiguous 条目、保留 nlp_b 产出的其余 4 类；nlp_b 重建 4 类时
对称保留本类。sentence_id 在 nlp_b 断句后才存在，本步写 None，
定位靠 word_span。

预期行为（不得当作 bug 修）：
  - 密度门可能拒绝密集语气词簇中的部分删除，这是保守设计，
    不放宽、不绕过校验门；
  - 语气词候选占比 > edits.filler_warn_ratio 时打印显著警告
    （可能白名单误伤），仅告警不中断。

诊断（只统计不处理，禁止实现标点转移）：被删词中携带句末标点
（. ? !；检查词文本与该词标注 punct_after）的数量，打印并写入
完成报告，数量可观时由后续里程碑决策。

写回策略（按 source 分区合并，F）：edits.json 保留非 nlp/glossary
source 条目（例如其他阶段写入的 source="llm"），替换 source ∈
{nlp, glossary} 条目（两类均由本步全量重建，防重跑重复）；
禁止整文件覆盖导致其他阶段成果丢失。

断点续跑：edits.json 已存在则跳过，--force 重建（I）。
零候选也写空列表，表示该阶段已执行（J）。

CLI：python -m pipeline.nlp_a --video <video> [--force]
"""

import argparse
import json
import sys
from pathlib import Path

from rapidfuzz import fuzz
from rapidfuzz.distance import Levenshtein

from glossary_engine.match import _morph_key, fold_abbreviations
from glossary_engine.schema import validate_glossary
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
            glossary = json.load(f)
    except json.JSONDecodeError as exc:
        print(f"警告: 术语表解析失败，跳过术语匹配: {glossary_path} ({exc})")
        return None
    try:
        validate_glossary(glossary)
    except ValueError as exc:
        print(f"警告: 术语表校验失败，跳过术语匹配: {glossary_path} ({exc})")
        return None
    return glossary


def _glossary_value(cfg: dict, key: str):
    try:
        return cfg["glossary"][key]
    except (KeyError, TypeError) as exc:
        raise ValueError(
            f"config 缺少 glossary.{key}（R9：数值参数必须来自 config.yaml）") from exc


def _glossary_surfaces(glossary: dict, abbr_max: int) -> dict[int, list[dict]]:
    """glossary terms -> 按 surface 词数分组的匹配表（joined 去重，首个胜出）。

    surface = term/alias 经 fold_abbreviations 折叠后的规范串（§7.4 匹配前
    折叠），字段：term（canonical，reason/证据用）、tier、string（折叠形态，
    即替换文本）、joined（空格连接的 casefold 词序）、morph（形态键）、
    compact_len（去空格长度）、short_acro（全大写且 <= abbr_max）。
    同一 joined 串出现在多个术语时保留 glossary 顺序首个（确定性）。
    """
    groups: dict[int, list[dict]] = {}
    seen: set[str] = set()
    for term in glossary.get("terms", []):
        name = term["term"]
        tier = term.get("tier", "B")
        for string in [name, *term.get("aliases", [])]:
            folded = fold_abbreviations(str(string))
            words = [normalize_text(x) for x in folded.split()]
            words = [x for x in words if x]
            if not words:
                continue
            joined = " ".join(words)
            if joined in seen:
                continue
            seen.add(joined)
            compact = joined.replace(" ", "")
            groups.setdefault(len(words), []).append({
                "term": name,
                "tier": tier,
                "string": folded,
                "joined": joined,
                "morph": _morph_key(joined),
                "compact_len": len(compact),
                "compact": compact,
                "short_acro": folded.isupper() and len(compact) <= abbr_max,
            })
    return groups


def scan_glossary(
    words: list[Word],
    glossary: dict,
    cfg: dict,
) -> tuple[list[Edit], list[dict]]:
    """运行期术语扫描（§7.2/§7.4，纯函数）-> (replace edits, 灰区 flags)。

    匹配与裁决规则见模块 docstring（M8 术语匹配节）。重叠消解按
    （起点升、词数降、edit 先于 flag、分高者先、串字典序）贪心互斥：
    先占者胜，后续重叠候选丢弃（含被丢弃 edit 压住的 flag）。
    """
    auto_score = float(_glossary_value(cfg, "auto_apply_score"))
    gray_score = float(_glossary_value(cfg, "gray_zone_low"))
    min_len = int(_glossary_value(cfg, "min_fuzzy_term_len"))
    abbr_max = int(_glossary_value(cfg, "acronym_max_len"))
    gray_ceiling = 1.0 - gray_score  # Indel 距离下界对应的 score 上界预滤

    texts = [word.text for word in words]
    n = len(texts)
    groups = _glossary_surfaces(glossary, abbr_max)

    hits: list[tuple] = []  # (start, width, score, auto_edit, surface, raw)
    for width in sorted(groups):
        if width > n:
            continue
        surfaces = groups[width]
        for start in range(n - width + 1):
            window = texts[start:start + width]
            win_words = [normalize_text(t) for t in window]
            if not all(win_words):
                continue  # 纯标点 token 归一为空，不参与匹配
            win_joined = " ".join(win_words)
            win_compact = win_joined.replace(" ", "")
            if len(win_compact) < min_len:
                continue  # 短窗口 fuzzy 打分无意义（"or"≈"Core" 噪声）；精确路径见下
            win_morph = _morph_key(win_joined)
            for surface in surfaces:
                # 精确相等（含纯大小写差异）与形态/空格变体 -> matched-no-op
                if win_joined == surface["joined"] or win_morph == surface["morph"]:
                    continue
                if surface["short_acro"]:
                    continue  # 短缩写仅大小写敏感精确命中（AS ≠ as）
                # 长度预滤：Indel 距离 >= |len1-len2|，score 上界 < gray 即跳过
                diff = abs(len(win_compact) - surface["compact_len"])
                if diff / (len(win_compact) + surface["compact_len"]) > gray_ceiling:
                    continue
                score = fuzz.ratio(surface["joined"], win_joined) / 100.0
                if score < gray_score:
                    continue
                # 运行期自动 replace 仅限 Tier A 多词 surface，且追加 §6 同式
                # Levenshtein 守卫（fuzz 的 InDel 度量对功能词重合过宽，实测
                # "this network"≈"ISP Network" 0.87 触发误替换；lev <= 1-auto
                # 与 §6 相似度门同式度量自洽，§13）；Tier B/C 与单词 surface
                # 一律灰区，M10 仲裁 accept 后过全部门
                lev = Levenshtein.normalized_distance(
                    surface["compact"], win_compact)
                auto_edit = (
                    score >= auto_score
                    and lev <= 1.0 - auto_score
                    and surface["compact_len"] >= min_len
                    and surface["tier"] == "A"
                    and width >= 2
                )
                hits.append(
                    (start, width, score, auto_edit, surface, " ".join(window)))

    hits.sort(key=lambda h: (h[0], -h[1], not h[3], -h[2], h[4]["string"]))
    edits: list[Edit] = []
    flags: list[dict] = []
    occupied: list[tuple[int, int]] = []
    for start, width, score, auto_edit, surface, raw in hits:
        end = start + width - 1
        if any(start <= o_end and o_start <= end for o_start, o_end in occupied):
            continue
        occupied.append((start, end))
        if auto_edit:
            edits.append(Edit(
                op="replace", span=(start, end), text=surface["string"],
                source="glossary",
                reason=f"glossary:{surface['tier']}:{surface['term']}"))
        else:
            context = " ".join(texts[max(0, start - 8):min(n, end + 9)])
            flags.append({
                "type": "glossary_ambiguous",
                "sentence_id": None,  # nlp_a 阶段句号未分配；定位靠 word_span
                "word_span": [start, end],
                "context": context,
                "evidence": (
                    f"{raw!r} ≈ {surface['string']!r} "
                    f"(score {score:.2f}, tier {surface['tier']}, "
                    f"term {surface['term']!r})"),
            })
    return edits, flags


def glossary_tier_a_spans(edits: list[Edit]) -> frozenset:
    """Tier A 豁免落点：Edit.reason 以 "glossary:A:" 前缀编码（§6/§7.2）。

    build_glossary_edits 产出后、validate_edits 消费前调用；
    不改 build_glossary_edits 的 M3 预留签名。
    """
    return frozenset(
        tuple(edit.span) for edit in edits
        if edit.reason.startswith("glossary:A:"))


def build_glossary_edits(
    words: list[Word],
    annotations: list[Annotation],
    glossary: dict,
    cfg: dict,
) -> list[Edit]:
    """术语匹配 replace edits（M8 实现，§7.2/§7.4）。

    签名保持 M3 预留形状：words 为全局词流；annotations 与 words 等长同序
    （本步仅做 span 匹配，不消费标注）；glossary 为 resolve_glossary 的
    返回值（调用方保证非 None 且已过 validate_glossary）；cfg 为
    load_config() 结果。灰区 glossary_ambiguous flags 由
    build_glossary_flags 产出（与本次扫描同一裁决）。
    """
    return scan_glossary(words, glossary, cfg)[0]


def build_glossary_flags(
    words: list[Word],
    glossary: dict,
    cfg: dict,
) -> list[dict]:
    """术语灰区 glossary_ambiguous flags（与 build_glossary_edits 同一扫描）。"""
    return scan_glossary(words, glossary, cfg)[1]


def _write_glossary_flags(flags_path: Path, new_flags: list[dict]) -> None:
    """flags.json 分区写回：替换 glossary_ambiguous，保留其余 4 类（与 nlp_b 对称）。

    既有文件损坏（JSONDecodeError）时警告并按空处理——4 类 flags 可由
    nlp_b --force 重建；顶层非数组属结构性损坏，显式报错。
    """
    preserved: list[dict] = []
    if flags_path.exists():
        try:
            with flags_path.open("r", encoding="utf-8") as f:
                existing = json.load(f)
        except json.JSONDecodeError as exc:
            print(f"警告: flags.json 解析失败，忽略既有内容重建: {flags_path} ({exc})")
            existing = None
        if existing is None:
            pass  # 损坏文件按空处理（其余 4 类可由 nlp_b --force 重建）
        elif not isinstance(existing, list):
            raise ValueError(f"flags.json 顶层必须是数组: {flags_path}")
        else:
            preserved = [
                item for item in existing
                if isinstance(item, dict) and item.get("type") != "glossary_ambiguous"
            ]
    flags_path.parent.mkdir(parents=True, exist_ok=True)
    with flags_path.open("w", encoding="utf-8") as f:
        json.dump(preserved + list(new_flags), f, ensure_ascii=False, indent=2)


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
    """读取 edits.json 中已有的非 nlp/glossary source 条目（F：按 source 分区合并）。

    nlp 与 glossary 两类均由本步全量重建（防 --force 重跑重复），其余
    （例如 source="llm"）原样保留。
    """
    if not edits_path.exists():
        return []
    with edits_path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError(f"edits.json 顶层必须是数组: {edits_path}")
    return [
        item for item in data
        if isinstance(item, dict) and item.get("source") not in ("nlp", "glossary")
    ]


def process_video(
    video: str,
    force: bool = False,
    *,
    alignment_dir: Path | None = None,
    refine_dir: Path | None = None,
    courses_path: Path | None = None,
    glossary_dir: Path | None = None,
) -> dict:
    """处理一个视频：扫描候选 -> 统一过校验门 -> 分区合并写回。

    alignment_dir / refine_dir 缺省用模块常量（测试注入临时目录用）；
    courses_path / glossary_dir 同理注入 resolve_glossary（M8）。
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

    # 术语匹配（M8，G）：缺表/未映射/校验失败已在 resolve_glossary 内警告
    glossary = resolve_glossary(
        video, courses_path=courses_path, glossary_dir=glossary_dir)
    tier_a_spans: frozenset = frozenset()
    glossary_edits: list[Edit] = []
    glossary_flags: list[dict] = []
    if glossary is not None:
        glossary_edits, glossary_flags = scan_glossary(words, glossary, cfg)
        tier_a_spans = glossary_tier_a_spans(glossary_edits)

    accepted, rejected = validate_edits(
        [*glossary_edits, *candidates], words,
        tier_a_spans=tier_a_spans, config=cfg)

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

    # glossary_ambiguous 分区写回（F 同风格）：仅当术语表存在时触达
    # flags.json，替换 glossary_ambiguous、保留 nlp_b 产出的其余 4 类
    if glossary is not None:
        _write_glossary_flags(video_refine_dir / "flags.json", glossary_flags)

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
        f"  术语匹配: glossary replace 候选={len(glossary_edits)} "
        f"glossary_ambiguous flags={len(glossary_flags)}"
    )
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
        "glossary_edit_candidates": len(glossary_edits),
        "glossary_flags": len(glossary_flags),
        "sentence_end_punct": punct_count,
        "edits_path": edits_path,
        "rejected_path": rejected_path,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="M3/M8: NLP-A 词级清理（语气词/相邻重复/术语匹配 -> edits 与灰区 flags）")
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
