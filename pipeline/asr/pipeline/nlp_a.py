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
    casefold，不受影响（§13）；例外见 M9 Part 0 缩写大小写恢复；
  - 短缩写（折叠串全大写且 <= glossary.acronym_max_len）：仅大小写敏感
    精确命中（AS ≠ as），其余差异不匹配、不打分；
  - `glossary.fuzzy_auto_apply=false`（默认）：普通模糊命中即使分数
    >= auto_apply_score 也不自动 replace，改写为 glossary_ambiguous；
    仅纯大小写恢复与 glossary.exact_corrections 无条件自动 apply；
  - 显式开启 fuzzy_auto_apply=true 时，fuzzy >= auto_apply_score 且
    §6 同式 Levenshtein 归一距离 <= 1-auto_apply_score 且 surface
    去空格长度 >= min_fuzzy_term_len 且 tier ∈
    glossary.correction_tiers 且 surface >= 2 词 -> replace edit
    （替换文本=命中 pool 串；reason="glossary:<tier>:<term>"，
    validate_edits 经 glossary_tier_a_spans 豁免相似度）。Levenshtein
    守卫依据 §13：fuzz 的 InDel 度量对功能词重合过宽（实测
    "this network"≈"ISP Network" 0.87 触发误替换），与相似度门同式
    度量 <= 0.15 自洽收紧；
  - glossary.exact_corrections：人工审定的多词精确纠错对，按 casefold
    token 序列匹配，先于模糊匹配占位；产 source=glossary、
    reason="exact_correction" 的 Tier A replace（禁止裸 close）；
  - glossary.surface_stopword_guard=true：surface 或原始命中窗口任一
    token ∈ mining.stopwords -> 静默 no-op + glossary_stopword_skips；
    exact corrections 为人工审定，不受该守卫限制；
  - 其余 fuzzy >= glossary.gray_zone_low -> 只产 glossary_ambiguous
    flag（§8.1；M10 仲裁 accept -> edit source=llm 过全部门），但必须
    同时满足 M10 修正两道门（§13）：
    * A1 lev 守卫扩展到 flag 通道：归一化 Levenshtein 距离（与自动
      replace 同式同度量）<= glossary.flag_max_distance（0.15）——
      真错拼 conestion→congestion 为 0.059，M10 抽检假命中
      "be switching"≈"Packet Switching" 等 0.26–0.36 一律不进仲裁；
    * A2 纠错通道 Tier 限定：surface tier ∉ glossary.correction_tiers
      （默认仅 ["A"]）不产 flag、不产 replace——Tier B/C 为自动挖掘
      未审核项，只保留 zh 供翻译期命中（§10），纠错一律静默。
  - 运行期自动 replace 收窄的偏差依据见 §13：审核点 1 实测纠错候选
    27/27 全为误报，且 "packed"/"packets" InDel 0.77 属合法形态；
    M10 抽检实证 glossary 通道 8/8 accept 全为假接受（详见 §13）。

M9 Part 0 降噪与缩写恢复（在 M8 扫描同一路径上收窄）：
  - flag 抑制：单词 surface 且 policy=translate 静默 no-op（keep 的缩写/
    人名/品牌仍可 flag）；score < glossary.flag_min_score 不产 flag
    （0.65–0.75 命中仍匹配但不打标）；term 词数 > glossary.max_term_words
    或以 "?" 结尾整个术语跳过（章节问句标题非术语）；同 term 保留分值
    最高 glossary.max_occurrences_per_term 条、全视频截断
    glossary.max_flags_per_video（依据：M8 实测 240 flag/1519 词 p50
    0.69 全噪声，§13）；
  - 缩写大小写恢复：casefold 精确相等且 raw 大小写不同且 surface 全大写
    且 term 全大写或 type=acronym 且 surface 词形不在 mining.stopwords
    -> replace edit 恢复规范大写（"bgp"->"BGP"）；stopword 守卫拦截
    功能词重合（实测 "am"->"AM" 文本破坏，§13）；非全大写 surface 与
    普通术语维持 no-op，禁止标题化。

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
import time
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
from pipeline.edits import (
    literal_key,
    literal_priority,
    normalize_text,
    validate_edits,
    write_rejected,
)
from pipeline.metrics import write_metrics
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


# T-056：术语表=可选资源（Lead 批准，SPEC §6 增补）。resolve_glossary 恒
# 宽容，术语门状态经 ``last_glossary_status()`` 读取，由 translate 落
# ``translate/metrics.json`` 的 ``glossary_status`` 审计字段。
GLOSSARY_STATUSES = ("loaded", "missing", "unmapped", "invalid")
_LAST_GLOSSARY_STATUS = "unmapped"


def last_glossary_status() -> str:
    """最近一次 ``resolve_glossary`` 的术语门状态（T-056，只读审计）。"""
    return _LAST_GLOSSARY_STATUS


def _record_glossary_status(status: str) -> None:
    """记状态并（非 loaded 时）打印统一 warning：术语门未启用。"""
    global _LAST_GLOSSARY_STATUS
    _LAST_GLOSSARY_STATUS = status
    if status != "loaded":
        print(f"警告: 未配置术语表，术语门未启用（status={status}）")


def resolve_glossary(
    video: str,
    *,
    courses_path: Path | None = None,
    glossary_dir: Path | None = None,
    strict: bool = False,
) -> dict | None:
    """courses.yaml 找 video 所属 course -> GLOSSARY_DIR/<course>/glossary.json。

    T-056：术语表是可选项，本函数**恒宽容**——表缺失（missing）/ 无 courses
    映射或视频未映射（unmapped）/ 解析或校验失败（invalid）一律记
    ``last_glossary_status()`` + 警告并返回 None，整个术语门跳过，翻译照常。
    ``strict`` 形参仅为兼容既有调用方保留，不再改变行为（旧 T-027 的
    ``strict=True`` 硬失败路径已按 SPEC §6 T-056 增补废弃）。

    坏表口径：glossary.json 读取失败（权限/IO 错误、非 UTF-8 编码、非法
    JSON）或校验失败均按 invalid 处理——记状态 + 警告并返回 None，坏表
    整门跳过，绝不使作业硬失败。
    """
    courses_path = (
        courses_path if courses_path is not None else SCRIPT_DIR / "courses.yaml")
    glossary_dir = glossary_dir if glossary_dir is not None else GLOSSARY_DIR

    try:
        data = load_config(courses_path)
    except FileNotFoundError as exc:
        print(f"警告: 读取 {courses_path} 失败，跳过术语匹配: {exc}")
        _record_glossary_status("unmapped")
        return None
    except ValueError as exc:
        print(f"警告: 读取 {courses_path} 失败，跳过术语匹配: {exc}")
        _record_glossary_status("unmapped")
        return None

    courses = data.get("courses") if isinstance(data, dict) else None
    if not isinstance(courses, dict) or not courses:
        print(f"警告: {courses_path} 无 courses 映射，跳过术语匹配")
        _record_glossary_status("unmapped")
        return None

    course_name = None
    for name, course_cfg in courses.items():
        videos = course_cfg.get("videos", []) if isinstance(course_cfg, dict) else []
        if video in videos:
            course_name = name
            break
    if course_name is None:
        print(f"警告: {video} 未映射到任何 course，跳过术语匹配")
        _record_glossary_status("unmapped")
        return None

    glossary_path = glossary_dir / course_name / "glossary.json"
    if not glossary_path.exists():
        print(f"警告: 术语表缺失，跳过术语匹配: {glossary_path}")
        _record_glossary_status("missing")
        return None
    # UnicodeDecodeError 是 ValueError 的子类，一并列出保持可读。
    try:
        with glossary_path.open("r", encoding="utf-8") as f:
            glossary = json.load(f)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        print(f"警告: 术语表解析失败，跳过术语匹配: {glossary_path} ({exc})")
        _record_glossary_status("invalid")
        return None
    try:
        validate_glossary(glossary)
    except ValueError as exc:
        print(f"警告: 术语表校验失败，跳过术语匹配: {glossary_path} ({exc})")
        _record_glossary_status("invalid")
        return None
    _record_glossary_status("loaded")
    return glossary


def _glossary_value(cfg: dict, key: str):
    try:
        return cfg["glossary"][key]
    except (KeyError, TypeError) as exc:
        raise ValueError(
            f"config 缺少 glossary.{key}（R9：数值参数必须来自 config.yaml）") from exc


def _glossary_optional(cfg: dict, key: str, default):
    """新配置键的兼容读取（独立单测的最小 cfg 可能不含新键）。"""
    try:
        return cfg["glossary"][key]
    except (KeyError, TypeError):
        return default


def _has_stopword(tokens, stop_set: set[str]) -> bool:
    """任一 token 命中 mining.stopwords（B3 surface/窗口停词守卫）。"""
    return any(token in stop_set for token in tokens if token)


def _exact_correction_table(cfg: dict) -> dict[tuple[str, ...], str]:
    """B4：人工审定 exact corrections -> {casefold token 序列: 替换文本}。

    人类审定条目默认至少 2 词（禁止裸 close 之类功能词/短词自动改写）；
    Part 0 明确批准的单 token 精确拼写（bissection→bisection）同样允许。
    非法条目静默跳过，避免配置笔误影响整条管线。
    """
    entries = _glossary_optional(cfg, "exact_corrections", [])
    table: dict[tuple[str, ...], str] = {}
    if not isinstance(entries, list):
        return table
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        source = entry.get("from")
        target = entry.get("to")
        if not isinstance(source, str) or not isinstance(target, str):
            continue
        tokens = tuple(
            token for token in (normalize_text(part) for part in source.split())
            if token
        )
        if not tokens or not target.strip():
            continue
        table[tokens] = target.strip()
    return table


def _glossary_surfaces(
    glossary: dict,
    abbr_max: int,
    *,
    max_term_words: int | None = None,
) -> dict[int, list[dict]]:
    """glossary terms -> 按 surface 词数分组的匹配表（joined 去重，首个胜出）。

    surface = term/alias 经 fold_abbreviations 折叠后的规范串（§7.4 匹配前
    折叠），字段：term（canonical，reason/证据用）、tier、policy（flag 降噪
    规则 a 用）、acro_case（term 全大写或 type=acronym，大小写恢复条件）、
    string（折叠形态，即替换文本）、joined（空格连接的 casefold 词序）、
    morph（形态键）、compact_len（去空格长度）、compact、short_acro（全大写
    且 <= abbr_max）。
    同一 joined 且同一 literal 串出现在多个术语时保留 glossary 顺序首个；
    joined 相同但 literal 不同（如 DCTCP / DC-TCP）各保留一条 surface。
    literal 字段由 pipeline.edits.literal_key 生成，供 nlp_a 纠错与
    translate 注入共用同一消歧键。

    整个术语跳过匹配（Part 0 降噪规则 c）：canonical term 词数 >
    max_term_words（超长 fuzzy 窗口纯噪声）或 term 以 "?" 结尾（章节扫描
    产生的问句式标题不是术语）。max_term_words 为 None 时不启用（R9：
    由调用方从 config 传入）。
    """
    groups: dict[int, list[dict]] = {}
    seen: set[tuple[str, str]] = set()
    for term in glossary.get("terms", []):
        name = term["term"]
        if max_term_words is not None and (
                len(str(name).split()) > max_term_words
                or str(name).rstrip().endswith("?")):
            continue
        tier = term.get("tier", "B")
        for string in [name, *term.get("aliases", [])]:
            folded = fold_abbreviations(str(string))
            words = [normalize_text(x) for x in folded.split()]
            words = [x for x in words if x]
            if not words:
                continue
            joined = " ".join(words)
            # normalize_text 会抹掉连字符；literal 保留原词形，确保
            # DCTCP 与 DC-TCP 这类同形缩写各自保留一条 surface。
            literal = literal_key(folded)
            dedupe_key = (joined, literal)
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            compact = joined.replace(" ", "")
            groups.setdefault(len(words), []).append({
                "term": name,
                "tier": tier,
                "policy": term.get("policy", ""),
                "acro_case": str(name).isupper()
                or term.get("type") == "acronym",
                "string": folded,
                "joined": joined,
                "literal": literal,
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
    *,
    diagnostics: dict | None = None,
) -> tuple[list[Edit], list[dict]]:
    """运行期术语扫描（§7.2/§7.4，纯函数）-> (replace edits, 灰区 flags)。

    匹配与裁决规则见模块 docstring（M8 术语匹配节 + M9 Part 0 节）。
    重叠消解按（起点升、词数降、edit 先于 flag、分高者先、串字典序）贪心
    互斥：先占者胜，后续重叠候选丢弃（含被丢弃 edit 压住的 flag）。
    B4 exact corrections 先于模糊匹配占位（人工审定 Tier A replace）。
    diagnostics 可传入 dict 接收 B3 停词守卫跳过数等诊断（兼容两返回值）。
    """
    if diagnostics is not None:
        diagnostics.update(
            glossary_stopword_skips=0,
            exact_correction_hits=0,
            fuzzy_auto_applied=0,
        )
    auto_score = float(_glossary_value(cfg, "auto_apply_score"))
    gray_score = float(_glossary_value(cfg, "gray_zone_low"))
    min_len = int(_glossary_value(cfg, "min_fuzzy_term_len"))
    abbr_max = int(_glossary_value(cfg, "acronym_max_len"))
    flag_min = float(_glossary_value(cfg, "flag_min_score"))
    max_term_words = int(_glossary_value(cfg, "max_term_words"))
    max_per_term = int(_glossary_value(cfg, "max_occurrences_per_term"))
    max_flags = int(_glossary_value(cfg, "max_flags_per_video"))
    # M10 修正（R9）：flag 通道 lev 门阈值 + 纠错通道 Tier 限定集合
    flag_max_dist = float(_glossary_value(cfg, "flag_max_distance"))
    correction_tiers = frozenset(
        str(t) for t in _glossary_value(cfg, "correction_tiers"))
    gray_ceiling = 1.0 - gray_score  # Indel 距离下界对应的 score 上界预滤
    # B1/B2：模糊命中默认不自动改写（Tier A 多词改产 glossary_ambiguous）；
    # B3：surface/命中窗口停词守卫；B4：人工审定精确纠错。
    fuzzy_auto_apply = bool(
        _glossary_optional(cfg, "fuzzy_auto_apply", False))
    surface_stopword_guard = bool(
        _glossary_optional(cfg, "surface_stopword_guard", True))
    exact_table = _exact_correction_table(cfg)
    # 大小写恢复的 stopword 守卫（R9 复用 mining.stopwords：英文封闭类
    # 功能词小写形态禁止标题化，实测 "am"->"AM" 命中即此）
    try:
        stop_raw = cfg["mining"]["stopwords"]
    except (KeyError, TypeError) as exc:
        raise ValueError(
            "config 缺少 mining.stopwords"
            "（R9：参数必须来自 config.yaml）") from exc
    stop_set = {normalize_text(str(w)) for w in stop_raw}

    texts = [word.text for word in words]
    n = len(texts)
    groups = _glossary_surfaces(
        glossary, abbr_max, max_term_words=max_term_words)

    # B4：exact corrections 先于模糊匹配。按 casefold token 序列精确匹配，
    # 只接受配置中的多词条目；命中的 span 先占位，阻止后续 glossary 命中覆盖。
    exact_hits: list[tuple[int, int, str]] = []
    if exact_table and n:
        exact_widths = sorted({len(key) for key in exact_table})
        for width in exact_widths:
            if width > n:
                continue
            for start in range(n - width + 1):
                key = tuple(normalize_text(t) for t in texts[start:start + width])
                if any(not token for token in key):
                    continue
                target = exact_table.get(key)
                if target is not None:
                    exact_hits.append((start, width, target))
    exact_hits.sort(key=lambda hit: (hit[0], -hit[1], hit[2]))

    hits: list[tuple] = []  # (start, width, score, kind, surface, raw)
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
            win_morph = _morph_key(win_joined)
            raw = " ".join(window)
            # literal 优先：normalize_text 抹掉连字符后 DCTCP 与 DC-TCP
            # 同形；与 translate 注入共用 literal_priority，禁止互相替换。
            candidates = literal_priority(surfaces, raw)
            for surface in candidates:
                if win_joined == surface["joined"]:
                    # 精确 casefold 相等（含纯大小写差异）：默认 matched-
                    # no-op；全大写缩写 surface 恢复规范大写（Part 0）。
                    # 短窗口也进入本分支——缩写恢复的主场景（"bgp"->"BGP"）
                    if (
                        raw != surface["string"]
                        and surface["string"].isupper()
                        and surface["acro_case"]
                        and surface["compact"] not in stop_set
                        and surface["tier"] in correction_tiers
                    ):
                        if surface_stopword_guard and (
                            _has_stopword(win_words, stop_set)
                            or _has_stopword(surface["joined"].split(), stop_set)
                        ):
                            if diagnostics is not None:
                                diagnostics["glossary_stopword_skips"] += 1
                            continue
                        hits.append((start, width, 1.0, "case", surface, raw))
                    continue
                if win_morph == surface["morph"]:
                    continue  # 形态/空格变体：合法英文形态，no-op
                if surface["short_acro"]:
                    continue  # 短缩写仅大小写敏感精确命中（AS ≠ as）
                if len(win_compact) < min_len:
                    continue  # 短窗口 fuzzy 打分无意义（"or"≈"Core" 噪声）
                # 长度预滤：Indel 距离 >= |len1-len2|，score 上界 < gray 即跳过
                diff = abs(len(win_compact) - surface["compact_len"])
                if diff / (len(win_compact) + surface["compact_len"]) > gray_ceiling:
                    continue
                score = fuzz.ratio(surface["joined"], win_joined) / 100.0
                if score < gray_score:
                    continue
                # B3：surface 或原始命中窗口含停词 -> 静默 no-op + metric；
                # 例如 "network, it's" 窗口命中 "Network bits" 不得改写/flag。
                if surface_stopword_guard and (
                    _has_stopword(win_words, stop_set)
                    or _has_stopword(surface["joined"].split(), stop_set)
                ):
                    if diagnostics is not None:
                        diagnostics["glossary_stopword_skips"] += 1
                    continue
                # 运行期自动 replace 仅限配置显式开启 fuzzy_auto_apply
                # （B1/B2 默认关闭）；Tier A 多词 fuzzy 命中改产
                # glossary_ambiguous 交 LLM 仲裁。纯大小写恢复不受此开关影响。
                lev = Levenshtein.normalized_distance(
                    surface["compact"], win_compact)
                auto_edit = (
                    fuzzy_auto_apply
                    and score >= auto_score
                    and lev <= 1.0 - auto_score
                    and surface["compact_len"] >= min_len
                    and surface["tier"] in correction_tiers
                    and width >= 2
                )
                if not auto_edit:
                    # Part 0 降噪规则 a/b：在命中构造期即抑制（不进重叠
                    # 贪心、不产 flag；被抑制命中与其他候选互不遮挡）
                    if width == 1 and surface["policy"] == "translate":
                        continue
                    if score < flag_min:
                        continue
                    # M10 修正 A1：lev 守卫扩展到 flag 通道（R9：与自动
                    # replace 同式同度量，阈值 glossary.flag_max_distance；
                    # 真错拼 conestion→congestion 0.059，抽检假命中
                    # "be switching"≈"Packet Switching" 等 0.26–0.36）
                    if lev > flag_max_dist:
                        continue
                    # M10 修正 A2：纠错通道 Tier 限定（R9：
                    # glossary.correction_tiers，默认 ["A"]）——Tier B/C
                    # 为自动挖掘未审核项，只保留 zh 供翻译，不产 flag
                    if surface["tier"] not in correction_tiers:
                        continue
                hits.append(
                    (start, width, score,
                     "edit" if auto_edit else "flag", surface, raw))

    hits.sort(key=lambda h: (h[0], -h[1], h[3] == "flag", -h[2], h[4]["string"]))
    edits: list[Edit] = []
    gray: list[tuple[str, float, dict]] = []  # (term, score, flag)
    occupied: list[tuple[int, int]] = []
    # B4 exact corrections 先占位（人工审定，不受模糊 Tier/停词守卫限制）。
    for start, width, target in exact_hits:
        end = start + width - 1
        if any(start <= o_end and o_start <= end for o_start, o_end in occupied):
            continue
        occupied.append((start, end))
        edits.append(Edit(
            op="replace", span=(start, end), text=target,
            source="glossary", reason="exact_correction"))
        if diagnostics is not None:
            diagnostics["exact_correction_hits"] += 1

    for start, width, score, kind, surface, raw in hits:
        end = start + width - 1
        if any(start <= o_end and o_start <= end for o_start, o_end in occupied):
            continue
        occupied.append((start, end))
        if kind in ("edit", "case"):
            if kind == "edit" and diagnostics is not None:
                diagnostics["fuzzy_auto_applied"] += 1
            edits.append(Edit(
                op="replace", span=(start, end), text=surface["string"],
                source="glossary",
                reason=f"glossary:{surface['tier']}:{surface['term']}"))
        else:
            context = " ".join(texts[max(0, start - 8):min(n, end + 9)])
            gray.append((surface["term"], score, {
                "type": "glossary_ambiguous",
                "sentence_id": None,  # nlp_a 阶段句号未分配；定位靠 word_span
                "word_span": [start, end],
                "context": context,
                "evidence": (
                    f"{raw!r} ≈ {surface['string']!r} "
                    f"(score {score:.2f}, tier {surface['tier']}, "
                    f"term {surface['term']!r})"),
            }))

    # Part 0 降噪规则 d：同 term 保留分值最高 max_occurrences_per_term 条，
    # 全视频按分值截断 max_flags_per_video；平分按 word_span 升序（确定性），
    # 输出最终按 word_span 升序排列
    by_term: dict[str, list[tuple[float, dict]]] = {}
    for term, score, flag in gray:
        by_term.setdefault(term, []).append((score, flag))
    kept: list[tuple[float, dict]] = []
    for items in by_term.values():
        items.sort(key=lambda x: (-x[0], x[1]["word_span"]))
        kept.extend(items[:max_per_term])
    kept.sort(key=lambda x: (-x[0], x[1]["word_span"]))
    flags = [flag for _, flag in kept[:max_flags]]
    flags.sort(key=lambda f: f["word_span"])
    return edits, flags


def glossary_tier_a_spans(edits: list[Edit]) -> frozenset:
    """Tier A 豁免落点：Edit.reason 以 "glossary:A:" 前缀编码（§6/§7.2）。

    build_glossary_edits 产出后、validate_edits 消费前调用；
    不改 build_glossary_edits 的 M3 预留签名。
    """
    return frozenset(
        tuple(edit.span) for edit in edits
        if edit.reason.startswith("glossary:A:")
        or edit.reason == "exact_correction")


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

    started = time.perf_counter()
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
    glossary_diagnostics: dict = {}
    if glossary is not None:
        glossary_edits, glossary_flags = scan_glossary(
            words, glossary, cfg, diagnostics=glossary_diagnostics)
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
        f"  glossary 诊断: exact corrections="
        f"{glossary_diagnostics.get('exact_correction_hits', 0)} "
        f"停词守卫跳过={glossary_diagnostics.get('glossary_stopword_skips', 0)} "
        f"模糊自动改写={glossary_diagnostics.get('fuzzy_auto_applied', 0)}"
    )
    print(
        f"  句末标点诊断: 被删词中携带 . ? ! 的数量={punct_count}"
        "（本步只统计，不转移标点）"
    )
    elapsed = round(time.perf_counter() - started, 3)
    metrics = {
        "video": video,
        "total_words": word_total,
        "filler_candidates": filler_total,
        "dup_candidates": dup_total,
        "accepted": len(accepted),
        "rejected": len(rejected),
        "filler_ratio": filler_ratio,
        "glossary_edit_candidates": len(glossary_edits),
        "glossary_flags": len(glossary_flags),
        "glossary_exact_corrections": int(
            glossary_diagnostics.get("exact_correction_hits", 0)),
        "glossary_stopword_skips": int(
            glossary_diagnostics.get("glossary_stopword_skips", 0)),
        "glossary_fuzzy_auto_applied": int(
            glossary_diagnostics.get("fuzzy_auto_applied", 0)),
        "sentence_end_punct": punct_count,
        "edits_path": str(edits_path),
        "rejected_path": str(rejected_path),
        "elapsed_seconds": elapsed,
    }
    metrics_path = video_refine_dir / "nlp_a" / "metrics.json"
    write_metrics(metrics, metrics_path)
    return {
        **metrics,
        "edits_path": edits_path,
        "rejected_path": rejected_path,
        "metrics_path": metrics_path,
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
