"""LLM 仲裁协议（M9，ARCHITECTURE §8.2/§8.3；纯 CPU，禁止任何 HTTP/Ollama 调用）。

三类 flag 的任务构造、响应校验（语义门）、覆写应用与句号重编号：

- flag_kind: flag.type -> 仲裁类别（boundary/punct/glossary），三者之外
  一律 ValueError（禁止自由文本通道）；
- build_task: 单个 flag -> 编号词序列 + 前后各一句上下文 + 命中术语与
  definition + 输出 JSON Schema + 模板渲染提示词（R10 外置
  templates/arbitrate_{kind}.md；模板以显式「仲裁材料（JSON）：」标记
  + {{payload}} 注入收尾——M8 实测：无显式批次标记模型会凭记忆自造内容）；
- validate_response: §8.2 语义门逐条执行，返回 (ok, reason)：
  * sentence_ends（边界三类）：索引在 flag.word_span 内、严格递增、
    新插边界两侧各 >= nlp.min_new_sentence_words 词、不切原子 span
    （atomic_spans 来自 replace edits）、新插边界必须落在合法候选位
    （_boundary_candidates 与 build_task payload 的 candidates 同源：
    split.is_forbidden_cut §9.2 禁止切点共享谓词——冠词/助动词/介词/
    连词/否定词后与孤立 not 不可切——+ 不切原子 + 最大视野两侧词数，
    M10 修正）；已有边界可保留/删除、不受 3 词/候选位限制；省略句末
    边界 = 与后一句合并（合并区域延伸到后一句句末，故其右侧词数按
    合并后计）；最后一词的句末边界不可删除；
  * punct_assign（unmapped_region）：idx 在 span 内、p ∈
    llm.punct_whitelist、idx 不重复；目标词不得为 fallback /
    asr_span=None（R5 宁缺勿错），已有标点的位置不得覆写（只填空位，
    ASR 映射标点为可信证据）；仅写 annotations.punct_after，不动文本；
  * verdict（glossary_ambiguous）：值 ∈ {accept, reject}；
  响应形状同时复查（与 pipeline/schemas/*.json 一致：未知字段、非法
  类型一律拒绝）。
- apply_sentence_ends / apply_punct_assign / apply_verdict: 把已通过
  validate_response 的裁决写入 annotations（原地）或返回 Edit；
  apply_verdict accept 生成 source="llm" 的 replace edit，不享受
  Tier A 相似度豁免，由调用方（M10 runner）提交 validate_edits 全部门，
  被拒者走 rejected.json（R6）；reject 不产 edit；
- renumber_sentences: 覆写完成后按词序首次出现次序确定性重编号
  0..K-1（幂等）。

词数口径：边界 3 词检查按源词索引差计（M9 任务构造无 edits 视野，被
删词计入，属已知简化，§13）。协议层只读写内存对象，事实层与文件只读
不写（R2/R3）。

M10 runner（process_video + CLI）：Ollama 仲裁端到端（协议层复用，不重
写语义门）——按 §8.3 顺序（glossary_ambiguous -> unmapped_region -> 边界
三类）逐 flag 活态 build_task（基于当下 annotations/edits，atomic_spans
含既有与本轮 accepted llm replace spans）、OllamaClient.chat_json、
validate_response、apply_*；被拒 llm edit 走 rejected.json（R6，按
source 分区写回）；重试耗尽 / 语义门拒绝 / 应用失败记 unresolved.json；
<= llm.max_passes 轮，轮间用 nlp_b.build_flags 重建边界/punct/unmapped
4 类（已裁决签名 = (type, word_span, evidence) 不重复处理，glossary 类
不重建）；覆写后 renumber_sentences 全局重编号；审计
llm/tasks/<flag_id>.json（payload/raw_output/parsed/gate_result/applied）、
llm/metrics.json、llm/spotcheck.json（<= 20 条 before/after 抽检）。
卸载策略（§11）：process_video 默认保温（M12 翻译共用窗口后显式卸载），
CLI 独立运行 unload_at_end=True。前置检查（ollama_client.check_ready）
未通过抛 RuntimeError（CLI 报错退出；inference 3.4 捕获后 R12 降级）。

CLI：python -m pipeline.arbitrate --video <video> [--force]
"""

import argparse
import ast
import copy
import functools
import hashlib
import json
import re
import sys
import time
from collections import Counter
from pathlib import Path

from pipeline import nlp_b
from pipeline import ollama_client as oc
from pipeline.config import ALIGNMENT_DIR, REFINE_DIR, SCRIPT_DIR, load_config
from pipeline.edits import validate_edits
from pipeline.nlp_a import glossary_tier_a_spans, resolve_glossary
from pipeline.payload import assert_budget, estimate_tokens
from pipeline.render import render_units
from pipeline.schema import Annotation, Edit, Word
from pipeline.split import is_forbidden_cut, word_cut_grade

SCHEMAS_DIR = Path(__file__).resolve().parent / "schemas"
TEMPLATES_DIR = SCRIPT_DIR / "templates"

BOUNDARY_FLAG_TYPES = ("long_run_on", "case_conflict", "tiny_sentence")
PUNCT_FLAG_TYPES = ("unmapped_region",)
GLOSSARY_FLAG_TYPES = ("glossary_ambiguous",)
VERDICT_VALUES = ("accept", "reject")

# 仲裁上下文仅用于理解语境（模板明令禁止使用 before/after 的编号）；
# 有界截断避免相邻超长句把 prompt 撑爆，导致细分退化为 1 词窗口。
_CONTEXT_TRUNCATE_WORDS = 60

# kind -> 输出 JSON Schema 名（pipeline/schemas/<name>.json，Ollama format）
KIND_SCHEMA = {
    "boundary": "sentence_ends",
    "punct": "punct_assign",
    "glossary": "verdict",
}


def flag_kind(flag_type: str) -> str:
    """flag.type -> 仲裁类别；三类之外一律 ValueError（禁止自由文本通道）。"""
    if flag_type in BOUNDARY_FLAG_TYPES:
        return "boundary"
    if flag_type in PUNCT_FLAG_TYPES:
        return "punct"
    if flag_type in GLOSSARY_FLAG_TYPES:
        return "glossary"
    raise ValueError(f"未知 flag 类型 {flag_type!r}（§8.2 三类之外一律拒绝）")


@functools.lru_cache(maxsize=None)
def load_schema(name: str) -> dict:
    """读 pipeline/schemas/<name>.json（name ∈ KIND_SCHEMA 值，R10/R12）。"""
    if name not in KIND_SCHEMA.values():
        raise ValueError(
            f"未知 schema 名 {name!r}，允许: {sorted(KIND_SCHEMA.values())}")
    path = SCHEMAS_DIR / f"{name}.json"
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------------------
# evidence 解析（nlp_a glossary_ambiguous 证据串，M8 格式即契约）
# ---------------------------------------------------------------------------

_EVIDENCE_RE = re.compile(
    r"^(?P<raw>.+?) ≈ (?P<surface>.+?) \(score (?P<score>\d+\.\d{2}), "
    r"tier (?P<tier>[A-C]), term (?P<term>.+)\)$")
_EVIDENCE_RE_GREEDY = re.compile(
    r"^(?P<raw>.+) ≈ (?P<surface>.+) \(score (?P<score>\d+\.\d{2}), "
    r"tier (?P<tier>[A-C]), term (?P<term>.+)\)$")


def parse_glossary_evidence(evidence: str) -> dict | None:
    """解析 nlp_a 灰区证据串 -> {raw, surface, score, tier, term}。

    raw/surface/term 为 repr 引号串，ast.literal_eval 还原原文；非贪心
    正则先试（raw/surface 自身含 " ≈ " 时换贪心再试），两种切分都无法
    还原为 str 三元组时返回 None（调用方显式处理，禁止静默丢判）。
    """
    text = evidence.strip()
    for pattern in (_EVIDENCE_RE, _EVIDENCE_RE_GREEDY):
        match = pattern.match(text)
        if match is None:
            continue
        try:
            raw = ast.literal_eval(match.group("raw"))
            surface = ast.literal_eval(match.group("surface"))
            term = ast.literal_eval(match.group("term"))
        except (ValueError, SyntaxError):
            continue
        if all(isinstance(x, str) for x in (raw, surface, term)):
            return {
                "raw": raw,
                "surface": surface,
                "score": float(match.group("score")),
                "tier": match.group("tier"),
                "term": term,
            }
    return None


# ---------------------------------------------------------------------------
# 内部辅助（span / 句界 / cfg）
# ---------------------------------------------------------------------------


def _flag_span(flag: dict) -> tuple[int, int]:
    span = flag.get("word_span")
    if (not isinstance(span, (list, tuple)) or len(span) != 2
            or any(isinstance(x, bool) or not isinstance(x, int) for x in span)
            or span[0] > span[1]):
        raise ValueError(f"flag.word_span 非法: {span!r}")
    return span[0], span[1]


def _cfg_value(cfg: dict, section: str, key: str):
    try:
        return cfg[section][key]
    except (KeyError, TypeError) as exc:
        raise ValueError(
            f"config 缺少 {section}.{key}（R9：参数必须来自 config.yaml）"
        ) from exc


def _sentence_bounds(annotations: list[Annotation]) -> dict[int, tuple[int, int]]:
    """sentence_id -> (首词下标, 末词下标)（按当前词序扫描，一次遍历）。"""
    bounds: dict[int, tuple[int, int]] = {}
    for i, ann in enumerate(annotations):
        sid = ann.sentence_id
        if sid is None:
            continue
        if sid in bounds:
            first, _ = bounds[sid]
            bounds[sid] = (first, i)
        else:
            bounds[sid] = (i, i)
    return bounds


def _existing_ends(annotations: list[Annotation], s: int, e: int) -> set[int]:
    """[s, e] 内已存在的句末边界（词 idx 之后句号变化；全局末词恒有）。"""
    n = len(annotations)
    return {idx for idx in range(s, e + 1)
            if idx == n - 1
            or annotations[idx].sentence_id != annotations[idx + 1].sentence_id}


def _region_end(annotations: list[Annotation], e: int) -> int:
    """删除 e 处句末边界后的合并区域终点（后一句的句末下标）。"""
    n = len(annotations)
    sid_next = annotations[e + 1].sentence_id
    j = e + 1
    while j < n and annotations[j].sentence_id == sid_next:
        j += 1
    return j - 1


def _candidate_grade(annotations: list[Annotation], idx: int) -> int:
    """候选位切点等级（§9.2 词级，split.word_cut_grade 同一函数）：
    1 左词句内标点后 / 2 右词连接词 / 3 右词介词 / 4 兜底。"""
    return word_cut_grade(
        annotations[idx].punct_after, annotations[idx + 1].text)


def _boundary_candidates(
    flag: dict,
    annotations: list[Annotation],
    *,
    cfg: dict | None = None,
    atomic_spans=frozenset(),
) -> list[int]:
    """边界类新增句末候选位枚举（M10 修正，§9.2 禁止切点共享谓词）。

    逐位必要条件（响应级成对约束仍由 validate_response 把关）：非已有
    句末、非全局末词、切点两侧词不触发 split.is_forbidden_cut（冠词/
    助动词/介词/连词/否定词悬挂与孤立 not，句界与 cue 界共用同一谓词，
    禁止两处各写一份）、不切原子 span（与语义门同式 a <= idx < b）、
    左侧距 span 起点与右侧距合并区域终点各 >= nlp.min_new_sentence_words
    词（左右均按最大视野计：全部已有边界删除 / 后续不再插边界的上界，
    实际响应可能更紧）。

    分级优先（M10b）：先只列等级 1–2（句内标点后 / 连接词前），为空才
    降级到等级 3，再为空才等级 4——禁止切点与既有全部门不放宽，仅把
    候选集合收窄到最高可用质量组。
    build_task 与 validate_response 必须经由本函数取同一候选集。
    """
    s, e = _flag_span(flag)
    n = len(annotations)
    if e >= n:
        raise ValueError(f"flag.word_span 越界: [{s},{e}] >= {n}")
    existing = _existing_ends(annotations, s, e)
    region_end = e if e in existing else _region_end(annotations, e)
    min_words = int(_cfg_value(
        cfg if cfg is not None else load_config(),
        "nlp", "min_new_sentence_words"))
    graded: dict[int, list[int]] = {1: [], 2: [], 3: [], 4: []}
    for idx in range(s, e + 1):
        if idx in existing:
            continue
        if idx + 1 >= n:
            continue  # 全局末词无右词，不构成新切点
        if is_forbidden_cut(annotations[idx].text, annotations[idx + 1].text):
            continue
        if any(a <= idx < b for a, b in atomic_spans):
            continue
        if idx - (s - 1) >= min_words and region_end - idx >= min_words:
            graded[_candidate_grade(annotations, idx)].append(idx)
    for grades in ((1, 2), (3,), (4,)):
        group = sorted(i for g in grades for i in graded[g])
        if group:
            return group
    return []


# ---------------------------------------------------------------------------
# 任务构造（build_task）
# ---------------------------------------------------------------------------


def build_task(
    flag: dict,
    words: list,
    annotations: list[Annotation],
    glossary: dict | None,
    *,
    cfg: dict | None = None,
    templates_dir: Path | None = None,
    atomic_spans=frozenset(),
    enforce_budget: bool = True,
) -> dict:
    """构造单个 flag 的仲裁任务（纯函数，不写文件、不联网）。

    返回 dict：
      type/kind       flag 类型与仲裁类别
      flag            原样引用（含 evidence/sentence_id）
      numbered_words  编号词序列 [[全局下标, 文本], ...]（glossary 类为
                      所在句全句，窗口由 payload.window_span 标明）
      context_before  前一句编号词序列（按当前 sentence_id 推导，无则空）
      context_after   后一句编号词序列
      term            glossary 类：命中术语 {term, definition, zh, policy,
                      tier}（查不到为 None）；其余类别恒 None
      schema          输出 JSON Schema（Ollama format 用，M10 直传）
      prompt          模板渲染后的完整提示词（{{payload}} 已注入）

    边界类 payload 另含 candidates（M10 修正；M10b 瘦身）：只枚举合法
    新增句末候选位（_boundary_candidates，§9.2 共享谓词 + 两侧词数 +
    原子 span + 分级优先），编号并附切点前词（含句内标点）/ 切点后词 /
    §9.2 等级，不为每个候选重复整句上下文；既有句末经 existing_ends
    单列（可保留/删除）。atomic_spans 为 replace edits 的 span 集合
    （runner 传入，缺省视为无原子约束）。

    words/annotations 为 pipeline.schema 对象列表（Word/Annotation，与
    nlp_b 写回一致）；flag 结构非法或类型未知抛 ValueError。
    """
    cfg = cfg if cfg is not None else load_config()
    kind = flag_kind(flag["type"])
    s, e = _flag_span(flag)
    if not isinstance(flag.get("evidence"), str):
        raise ValueError("flag.evidence 必须是 str")
    n = len(annotations)
    if len(words) != n:
        raise ValueError(
            f"words 与 annotations 等长约束破坏: {len(words)} != {n}")
    if e >= n:
        raise ValueError(f"flag.word_span 越界: [{s},{e}] >= {n}")

    bounds = _sentence_bounds(annotations)
    anchor = annotations[s].sentence_id  # 当前状态锚句（flag 上的 sid 可能过期）

    if kind == "glossary":
        t_first, t_last = bounds.get(anchor, (s, e))
    else:
        t_first, t_last = s, e

    target = [[i, words[i].text] for i in range(t_first, t_last + 1)]
    before: list[list] = []
    after: list[list] = []
    context_truncated = False
    if anchor is not None:
        before_sid = max((sid for sid in bounds if sid < anchor), default=None)
        after_sid = min((sid for sid in bounds if sid > anchor), default=None)
        if before_sid is not None:
            f, l = bounds[before_sid]
            before = [[i, words[i].text] for i in range(f, l + 1)]
            if len(before) > _CONTEXT_TRUNCATE_WORDS:
                before = before[-_CONTEXT_TRUNCATE_WORDS:]
                context_truncated = True
        if after_sid is not None:
            f, l = bounds[after_sid]
            after = [[i, words[i].text] for i in range(f, l + 1)]
            if len(after) > _CONTEXT_TRUNCATE_WORDS:
                after = after[:_CONTEXT_TRUNCATE_WORDS]
                context_truncated = True

    payload: dict = {
        "flag_type": flag["type"],
        "evidence": flag["evidence"],
        "before": before,
        "target": target,
        "after": after,
        "context_truncated": context_truncated,
    }
    term_info = None
    if kind == "boundary":
        payload["target_span"] = [s, e]
        payload["existing_ends"] = sorted(_existing_ends(annotations, s, e))
        candidates = _boundary_candidates(
            flag, annotations, cfg=cfg, atomic_spans=atomic_spans)
        payload["candidates"] = [
            {
                "no": k + 1,
                "idx": c,
                "left": words[c].text + annotations[c].punct_after,
                "right": words[c + 1].text,
                "level": _candidate_grade(annotations, c),
            }
            for k, c in enumerate(candidates)
        ]
    elif kind == "punct":
        payload["target_span"] = [s, e]
        payload["punct"] = [[i, annotations[i].punct_after]
                            for i in range(t_first, t_last + 1)]
        payload["no_punct_idx"] = [
            i for i in range(t_first, t_last + 1)
            if annotations[i].match == "fallback"
            or annotations[i].asr_span is None]
    else:
        info = parse_glossary_evidence(flag["evidence"])
        if info is not None and glossary is not None:
            for term in glossary.get("terms", []):
                if term.get("term") == info["term"]:
                    term_info = {
                        "term": term["term"],
                        "definition": term.get("definition", ""),
                        "zh": term.get("zh", ""),
                        "policy": term.get("policy", ""),
                        "tier": term.get("tier", ""),
                    }
                    break
        payload["target_span"] = [t_first, t_last]
        payload["window_span"] = [s, e]
        payload["window_raw"] = " ".join(words[i].text for i in range(s, e + 1))
        payload["term"] = term_info
        payload["proposed"] = info["surface"] if info else None

    base = Path(templates_dir) if templates_dir is not None else TEMPLATES_DIR
    template_path = base / f"arbitrate_{kind}.md"
    with template_path.open("r", encoding="utf-8") as f:
        template = f.read()
    # M10b C2：boundary 类 payload 以 compact 序列化注入（真实 prompt token
    # 实测 2495 -> 1805，达成边界类 ≤2000 token 目标）；glossary/punct 通道
    # 维持 indent=2 原渲染（收紧成果冻结，不改其提示词形态）。
    payload_json = json.dumps(
        payload, ensure_ascii=False,
        indent=None if kind == "boundary" else 2)
    prompt = template.replace("{{payload}}", payload_json)
    if enforce_budget:
        assert_budget(
            prompt, int(_cfg_value(cfg, "llm", "max_prompt_tokens")),
            f"{kind} prompt")

    return {
        "type": flag["type"],
        "kind": kind,
        "flag": flag,
        "numbered_words": target,
        "context_before": before,
        "context_after": after,
        "term": term_info,
        "schema": load_schema(KIND_SCHEMA[kind]),
        "prompt": prompt,
        "payload": payload,  # M10 审计直接复用（与 prompt 注入内容一致）
    }


# ---------------------------------------------------------------------------
# 语义门（validate_response，§8.2）
# ---------------------------------------------------------------------------


def validate_response(
    flag: dict,
    resp,
    annotations: list[Annotation],
    *,
    cfg: dict | None = None,
    atomic_spans=frozenset(),
) -> tuple[bool, str]:
    """§8.2 语义门：返回 (ok, reason)，ok=False 时 reason 可写入审计。

    形状与语义双重校验；annotations 必须为当前状态（已有边界动态推导，
    支持同句多 flag 的顺序仲裁）；atomic_spans 为 replace edits 的
    span 集合（不切原子单元）。cfg 缺省读 config.yaml（R9）。
    """
    try:
        kind = flag_kind(flag.get("type"))
    except ValueError as exc:
        return False, f"unknown_flag_type: {exc}"
    if not isinstance(resp, dict):
        return False, f"response_not_object: {type(resp).__name__}"
    try:
        s, e = _flag_span(flag)
    except ValueError as exc:
        return False, f"bad_word_span: {exc}"
    n = len(annotations)
    if e >= n:
        return False, f"span_out_of_range: [{s},{e}] >= {n}"

    if kind == "boundary":
        if set(resp) != {"sentence_ends"}:
            return False, f"unexpected_fields: {sorted(set(resp))}"
        ends = resp["sentence_ends"]
        if (not isinstance(ends, list)
                or any(isinstance(x, bool) or not isinstance(x, int)
                       for x in ends)):
            return False, f"sentence_ends_must_be_int_list: {ends!r}"
        if any(ends[k] >= ends[k + 1] for k in range(len(ends) - 1)):
            return False, "sentence_ends_not_strictly_increasing"
        for idx in ends:
            if not (s <= idx <= e):
                return False, f"index_out_of_span: {idx}"
        existing = _existing_ends(annotations, s, e)
        new_ends = [i for i in ends if i not in existing]
        for idx in new_ends:
            for a, b in atomic_spans:
                if a <= idx < b:
                    return False, f"cuts_atomic_span: {idx} in [{a},{b}]"
        if e in ends:
            region_end = e
        else:
            if e >= n - 1:
                return False, "cannot_remove_final_boundary"
            region_end = _region_end(annotations, e)
        min_words = int(_cfg_value(
            cfg if cfg is not None else load_config(),
            "nlp", "min_new_sentence_words"))
        for k, idx in enumerate(ends):
            if idx in existing:
                continue  # 已有边界可保留/删除，不受 3 词限制
            left = idx - (ends[k - 1] if k > 0 else s - 1)
            right = (ends[k + 1] if k + 1 < len(ends) else region_end) - idx
            if left < min_words or right < min_words:
                return False, (
                    f"new_boundary_side_under_{min_words}_words: "
                    f"idx {idx} left {left} right {right}")
        # M10 修正：新插边界必须落在合法候选位内（§9.2 禁止切点共享谓词
        # + 候选枚举同门，与 build_task payload 的 candidates 同源）
        allowed = frozenset(_boundary_candidates(
            flag, annotations, cfg=cfg if cfg is not None else load_config(),
            atomic_spans=atomic_spans))
        for idx in new_ends:
            if idx not in allowed:
                return False, f"new_end_not_in_candidates: {idx}"
        return True, ""

    if kind == "punct":
        if set(resp) != {"punct_assign"}:
            return False, f"unexpected_fields: {sorted(set(resp))}"
        items = resp["punct_assign"]
        if not isinstance(items, list):
            return False, f"punct_assign_must_be_list: {items!r}"
        whitelist = _cfg_value(cfg if cfg is not None else load_config(),
                               "llm", "punct_whitelist")
        seen: set[int] = set()
        for item in items:
            if not isinstance(item, dict) or set(item) != {"idx", "p"}:
                return False, f"bad_punct_item: {item!r}"
            idx, p = item["idx"], item["p"]
            if isinstance(idx, bool) or not isinstance(idx, int):
                return False, f"punct_idx_must_be_int: {idx!r}"
            if not isinstance(p, str):
                return False, f"punct_must_be_str: {p!r}"
            if p not in whitelist:
                return False, f"punct_not_allowed: {p!r}"
            if not (s <= idx <= e):
                return False, f"index_out_of_span: {idx}"
            if idx in seen:
                return False, f"duplicate_idx: {idx}"
            seen.add(idx)
            ann = annotations[idx]
            if ann.match == "fallback" or ann.asr_span is None:
                return False, f"fallback_word_untouchable (R5): idx {idx}"
            if ann.punct_after != "":
                return False, (
                    f"punct_occupied: idx {idx} already {ann.punct_after!r}")
        return True, ""

    # glossary
    if set(resp) != {"verdict"}:
        return False, f"unexpected_fields: {sorted(set(resp))}"
    verdict = resp["verdict"]
    if verdict not in VERDICT_VALUES:
        return False, f"illegal_verdict: {verdict!r}"
    return True, ""


# ---------------------------------------------------------------------------
# 覆写应用（apply_*，§8.2 下半）
# ---------------------------------------------------------------------------


def apply_sentence_ends(
    flag: dict, resp: dict, annotations: list[Annotation],
) -> dict:
    """把已通过 validate_response 的边界裁决写入 annotations（原地）。

    输出 ends 划分 [s..region_end]：首段继承本句 sentence_id，其余段
    分配新 id（现最大 id + 1 递增）；被省略的已有边界两侧词按新结构
    重归属。renumber_sentences 在全部裁决应用后统一收敛编号。
    返回 {"inserted", "removed", "kept", "region_end"} 供审计。
    """
    s, e = _flag_span(flag)
    n = len(annotations)
    ends = sorted(int(x) for x in resp["sentence_ends"])
    for idx in ends:
        if not (s <= idx <= e):
            raise ValueError(
                f"apply_sentence_ends: 索引越界 {idx}（span [{s},{e}]）")
    existing = _existing_ends(annotations, s, e)
    if e in ends:
        region_end = e
    else:
        if e >= n - 1:
            raise ValueError("apply_sentence_ends: 最后一词的句末边界不可删除")
        region_end = _region_end(annotations, e)
    sid = annotations[s].sentence_id
    if sid is None:
        raise ValueError("apply_sentence_ends: sentence_id 未分配（先运行 nlp_b）")
    next_new = max((a.sentence_id for a in annotations
                    if a.sentence_id is not None), default=-1) + 1

    segments: list[tuple[int, int]] = []
    prev = s - 1
    for b in ends:
        segments.append((prev + 1, b))
        prev = b
    segments.append((prev + 1, region_end))
    for k, (start, end) in enumerate(segments):
        if start > end:
            continue  # 空段（保留的句末边界恰好是 region_end）
        assign = sid if k == 0 else next_new
        for i in range(start, end + 1):
            annotations[i].sentence_id = assign
        if k > 0:
            next_new += 1

    return {
        "inserted": [i for i in ends if i not in existing],
        "removed": sorted(existing - set(ends)),
        "kept": sorted(existing & set(ends)),
        "region_end": region_end,
    }


def apply_punct_assign(
    flag: dict, resp: dict, annotations: list[Annotation],
) -> list[list]:
    """把已通过 validate_response 的标点裁决写入 annotations.punct_after。

    只写 punct_after，不动文本（§8.2）；目标词与位置的合法性由语义门
    保证，此处仅防御越界。返回 [[idx, p], ...] 应用清单供审计。
    """
    s, e = _flag_span(flag)
    assigned: list[list] = []
    for item in resp["punct_assign"]:
        idx = item["idx"]
        if not (s <= idx <= e):
            raise ValueError(
                f"apply_punct_assign: 索引越界 {idx}（span [{s},{e}]）")
        annotations[idx].punct_after = item["p"]
        assigned.append([idx, item["p"]])
    return assigned


def apply_verdict(flag: dict, resp: dict) -> Edit | None:
    """glossary_ambiguous 裁决应用：reject -> None；accept -> replace edit。

    accept 生成 source="llm" 的 replace（span=flag.word_span，替换文本 =
    evidence 中命中的 surface 规范写法，reason="llm:glossary:<term>"）。
    该 edit 不享受 Tier A 相似度豁免，必须由调用方提交 validate_edits
    全部门（§8.2），被拒者走 rejected.json（R6）。evidence 无法解析时
    抛 ValueError（禁止静默丢判）。
    """
    verdict = resp["verdict"]
    if verdict == "reject":
        return None
    info = parse_glossary_evidence(flag["evidence"])
    if info is None:
        raise ValueError(
            f"apply_verdict: evidence 无法解析: {flag['evidence']!r}")
    s, e = _flag_span(flag)
    return Edit(
        op="replace", span=(s, e), text=info["surface"], source="llm",
        reason=f"llm:glossary:{info['term']}")


# ---------------------------------------------------------------------------
# 全局重编号（renumber_sentences）
# ---------------------------------------------------------------------------


def renumber_sentences(annotations: list[Annotation]) -> int:
    """覆写后确定性全局重编号：按词序首次出现次序映射 0..K-1（原地）。

    sentence_id=None 的词保持 None（不参与编号；nlp_b 后不应存在）。
    幂等；返回句子总数。
    """
    order: dict[int, int] = {}
    for ann in annotations:
        sid = ann.sentence_id
        if sid is None or sid in order:
            continue
        order[sid] = len(order)
    for ann in annotations:
        if ann.sentence_id is not None:
            ann.sentence_id = order[ann.sentence_id]
    return len(order)


# ---------------------------------------------------------------------------
# M10 runner（Ollama 仲裁端到端；§8.3 顺序、活态构建、审计、指标、抽检）
# ---------------------------------------------------------------------------

# §8.3 仲裁顺序 + 同类内 word_span 升序（确定性）
_RUNNER_TYPE_ORDER = (
    "glossary_ambiguous",
    "unmapped_region",
    "long_run_on",
    "case_conflict",
    "tiny_sentence",
)

# 终态=未解决（unresolved.json）：任务构造失败 / LLM 重试耗尽 / 语义门拒 / 应用失败
_UNRESOLVED_STATUSES = ("task_failed", "llm_failed", "gate_rejected", "apply_failed")
# 终态=已裁决（解决）：applied（覆写生效）/ kept（裁决维持现状）/ rejected
# （glossary verdict=reject）/ edit_rejected（accept 的 edit 被 §6 门拒，
# 走 rejected.json，R6；解决率按已裁决计，rejected.json + spotcheck 供人工兜底）
_RESOLVED_STATUSES = ("applied", "kept", "rejected", "edit_rejected")

# 抽检清单条数上限（M10 卡片交付物：20 条，非调参，不走 config，R9 针对可调参数）
_SPOTCHECK_LIMIT = 20


def _flag_signature(flag: dict) -> tuple:
    """跨轮次去重签名 (type, s, e, evidence)（卡片 D：已裁决不重复处理）。"""
    s, e = _flag_span(flag)
    return (flag["type"], s, e, flag["evidence"])


def _flag_id(flag: dict) -> str:
    """审计文件名稳定 id：{type}_{s}_{e}_{sha1(evidence)[:8]}（跨轮次稳定）。"""
    s, e = _flag_span(flag)
    digest = hashlib.sha1(flag["evidence"].encode("utf-8")).hexdigest()[:8]
    return f"{flag['type']}_{s}_{e}_{digest}"


def _order_flags(flags: list[dict]) -> list[dict]:
    """§8.3 仲裁顺序：glossary_ambiguous -> unmapped_region -> 边界三类。

    同类内按 word_span 升序（确定性；nlp_a/nlp_b 产出已近似有序）。
    """
    rank = {t: i for i, t in enumerate(_RUNNER_TYPE_ORDER)}
    return sorted(
        flags,
        key=lambda f: (rank[f["type"]], f["word_span"][0], f["word_span"][1]))


def _submit_llm_edit(
    edit: Edit,
    existing_edits: list[Edit],
    tier_a_spans: frozenset,
    words: list,
    cfg: dict,
) -> tuple[Edit | None, str]:
    """llm edit 过 §6 全门店（不豁免；§8.2）-> (accepted_edit | None, 理由)。

    与既有 edits 同组提交 validate_edits：新 edit 的重叠/密度门必须看到
    既有 span 的占位。若新 edit 挤掉任何既有 edit（组合集中密度/重叠
    重评所致），保守拒绝新 edit、既有集合保持不变（R6：禁止静默丢弃
    既有补丁）；既有 Tier A span 照常豁免相似度（tier_a_spans 由调用方
    从既有 glossary:A: edits 派生）。
    """
    accepted, rejected = validate_edits(
        [*existing_edits, edit], words, tier_a_spans=tier_a_spans, config=cfg)
    accepted_spans = {tuple(e.span) for e in accepted}
    if tuple(edit.span) not in accepted_spans:
        reason = "unknown"
        for record in rejected:
            if tuple(record.get("span", ())) == tuple(edit.span):
                reason = str(record.get("reject_reason", "unknown"))
                break
        return None, f"edit_gate: {reason}"
    lost = sorted(
        tuple(e.span) for e in existing_edits
        if tuple(e.span) not in accepted_spans)
    if lost:
        spans = ", ".join(f"[{a},{b}]" for a, b in lost)
        return None, (
            f"edit_gate: 会挤掉既有补丁 span {spans}，保守拒绝新 edit"
            "（既有补丁已在 edits.json，R6 禁止静默丢弃）")
    return edit, ""


def _sentence_infos_from_annotations(
    units: list, annotations: list[Annotation],
) -> list[dict]:
    """活态句界 -> nlp_b.build_flags 需要的 sentence_infos（不重跑 pysbd）。

    每个显示单元归属其首词的 sentence_id（apply_sentence_ends 按词区间
    赋 id，单元与句界天然同向）；同句连续单元合并为一个
    {sentence_id, du_start, du_end} 区间。sentence_id=None 的单元跳过
    （nlp_b 之后不应存在，防御）。
    """
    infos: list[dict] = []
    for u, unit in enumerate(units):
        sid = annotations[unit.word_span[0]].sentence_id
        if sid is None:
            continue
        if infos and infos[-1]["sentence_id"] == sid:
            infos[-1]["du_end"] = u
        else:
            infos.append({"sentence_id": sid, "du_start": u, "du_end": u})
    return infos


def _rebuild_flags(
    video: str,
    annotations: list[Annotation],
    cfg: dict,
    *,
    alignment_dir: Path | None,
    refine_dir: Path | None,
    skip_case_conflict_at: set[int] | None = None,
) -> list[dict]:
    """轮间重建边界/punct/unmapped 4 类 flag（卡片 D；复用 nlp_b.build_flags）。

    句结构来自活态 annotations（LLM 覆写生效，不重跑 pysbd）；display
    units 沿用 render_units 的磁盘视野（本轮新 accepted llm edits 与 llm
    punct 赋值不反映在单元文本——句结构活态为主信号，真实数据
    unmapped_region/case_conflict 均为 0，§13）。glossary_ambiguous 不
    重建（nlp_b.build_flags 只产 4 类，且该类不随覆写变化）。

    skip_case_conflict_at：本轮及此前轮仲裁插入句界的起始词索引（D2），
    自己造的句界不再产 case_conflict。
    """
    units = render_units(video, alignment_dir=alignment_dir, refine_dir=refine_dir)
    infos = _sentence_infos_from_annotations(units, annotations)
    return nlp_b.build_flags(
        units, infos, annotations, cfg,
        skip_case_conflict_at=skip_case_conflict_at)


def _load_preserved_rejected(path: Path) -> list[dict]:
    """读 rejected.json 的非 llm 记录（分区写回：保留非 llm、替换 llm）。

    缺失 -> []；JSON 损坏 -> 警告按空（nlp 侧记录可由重跑重建）；
    顶层非数组 -> ValueError（结构性损坏）。
    """
    if not path.exists():
        return []
    try:
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as exc:
        print(f"警告: rejected.json 解析失败，按空处理: {path} ({exc})")
        return []
    if not isinstance(data, list):
        raise ValueError(f"rejected.json 顶层必须是数组: {path}")
    return [
        item for item in data
        if isinstance(item, dict) and item.get("source") != "llm"
    ]


def _region_display(
    words: list,
    annotations: list[Annotation],
    edits: list[Edit],
    start: int,
    end: int,
) -> str:
    """[start, end] 词区间的显示文本（edit 覆盖 + punct_after + 句界 ' | '）。

    供 spotcheck before/after 渲染：replace span 首词显示 edit.text，
    replace/delete span 内部词不显示；sentence_id 变化处标 ' | '。
    """
    replace_at: dict[int, str] = {}
    skip: set[int] = set()
    for edit in edits:
        i, j = edit.span
        if edit.op == "replace":
            replace_at[i] = edit.text
            skip.update(range(i + 1, j + 1))
        else:  # delete：span 内词不产生显示
            skip.update(range(i, j + 1))
    parts: list[str] = []
    n = len(annotations)
    for i in range(start, end + 1):
        if i in skip:
            continue
        parts.append(replace_at.get(i, words[i].text) + annotations[i].punct_after)
        if i == end or i + 1 >= n or (
                annotations[i].sentence_id != annotations[i + 1].sentence_id):
            parts.append("|")
    return " ".join(parts)


def _flag_window(flag: dict, annotations: list[Annotation]) -> tuple[int, int]:
    """spotcheck 渲染窗口：flag span 所在（原始）句范围；跨句时取并集。"""
    s, e = _flag_span(flag)
    n = len(annotations)
    ws = s
    while ws > 0 and annotations[ws - 1].sentence_id == annotations[s].sentence_id:
        ws -= 1
    we = e
    while we + 1 < n and annotations[we + 1].sentence_id == annotations[e].sentence_id:
        we += 1
    return ws, we


def _build_spotcheck(
    adjudicated: dict[tuple, tuple[dict, dict]],
    words: list,
    original: list[Annotation],
    final_annotations: list[Annotation],
    final_edits: list[Edit],
    disk_edits: list[Edit],
) -> list[dict]:
    """抽检清单（<= _SPOTCHECK_LIMIT 条）：已裁决 flag 的 before/after。

    选择优先级：applied > edit_rejected > 未解决 > kept/rejected（同优先
    级按 word_span 升序），把"发生改写 / 需人工兜底"的条目排在前面。
    before = 原始标注 + 磁盘 edits（进入本步前的状态）；
    after = 终态标注 + 终态 edits（含本轮 accepted llm）。
    """
    priority = {
        "applied": 0, "edit_rejected": 1,
        "gate_rejected": 2, "llm_failed": 2, "apply_failed": 2, "task_failed": 2,
        "kept": 3, "rejected": 3,
    }
    pairs = sorted(
        adjudicated.values(),
        key=lambda pair: (
            priority.get(pair[1]["status"], 9),
            pair[0]["word_span"][0], pair[0]["word_span"][1]))
    entries: list[dict] = []
    for flag, record in pairs[:_SPOTCHECK_LIMIT]:
        ws, we = _flag_window(flag, original)
        entries.append({
            "flag_id": record["flag_id"],
            "type": flag["type"],
            "kind": flag_kind(flag["type"]),
            "word_span": list(_flag_span(flag)),
            "window_span": [ws, we],
            "status": record["status"],
            "detail": record.get("applied") if record.get("applied") is not None
            else record.get("reason", ""),
            "before": _region_display(words, original, disk_edits, ws, we),
            "after": _region_display(
                words, final_annotations, final_edits, ws, we),
        })
    return entries


def _make_subflag(flag: dict, start: int, end: int) -> dict:
    """父 flag -> 子窗 flag（保留类型/evidence 并标注子窗范围）。"""
    parent_s, parent_e = _flag_span(flag)
    return {
        **flag,
        "word_span": [start, end],
        "evidence": (
            f"{flag['evidence']}; subdivided [{start},{end}] "
            f"of parent [{parent_s},{parent_e}]"
        ),
    }


def _boundary_task_estimate(
    flag: dict,
    *, words: list, annotations: list[Annotation], glossary: dict | None,
    cfg: dict, atomic_spans,
) -> int:
    """子窗 prompt 估算（enforce_budget=False，仅用于细分尺寸选择）。"""
    task = build_task(
        flag, words, annotations, glossary, cfg=cfg,
        atomic_spans=atomic_spans, enforce_budget=False)
    return estimate_tokens(task["prompt"])


def _subdivide_long_flag(
    flag: dict,
    *,
    words: list,
    annotations: list[Annotation],
    glossary: dict | None,
    cfg: dict,
    atomic_spans,
) -> list[dict]:
    """B2：超长 long_run_on 按合法候选位细分为 <= max_flag_words 的子窗。

    等级 1–2 候选位优先（_boundary_candidates 已按等级组收窄）；当前窗
    内无合法候选位时在词边界等分并警告。每个子窗再经 prompt 预算估算，
    超预算则把步长减半，保证 build_task 运行时 assert_budget 可通过。
    """
    s, e = _flag_span(flag)
    max_words = int(_cfg_value(cfg, "llm", "max_flag_words"))
    max_tokens = int(_cfg_value(cfg, "llm", "max_prompt_tokens"))
    candidates = _boundary_candidates(
        flag, annotations, cfg=cfg, atomic_spans=atomic_spans)
    min_step = max(20, int(_cfg_value(cfg, "nlp", "min_new_sentence_words")))
    spans: list[tuple[int, int]] = []
    start = s
    warned_equal = False
    while start <= e:
        remain = e - start + 1
        step = max_words if remain > max_words else remain
        est = max_tokens + 1
        while step > min_step:
            end = start + step - 1
            sub = _make_subflag(flag, start, end)
            try:
                est = _boundary_task_estimate(
                    sub, words=words, annotations=annotations,
                    glossary=glossary, cfg=cfg, atomic_spans=atomic_spans)
            except ValueError:
                est = max_tokens + 1
            if est <= max_tokens:
                break
            step = max(min_step, step // 2)
        if est > max_tokens:
            # 降至步长下限仍超预算：不再二分出单字词窗，交由调用方记录
            # subdivide_budget_exhausted 并单次降级，避免成千上万无效任务。
            return []
        end = start + step - 1
        legal = [c for c in candidates if start < c <= end]
        if legal:
            cut = max(legal)
        else:
            cut = end
            if not warned_equal:
                print(
                    "警告: 超长 flag 子窗无合法候选位，按词边界等分切窗: "
                    f"[{start},{end}]"
                )
                warned_equal = True
        spans.append((start, cut))
        start = cut + 1
    return [_make_subflag(flag, a, b) for a, b in spans]


def _merged_boundary_seams_ok(
    flag: dict,
    records: list[dict],
    annotations: list[Annotation],
    *,
    cfg: dict,
    atomic_spans=frozenset(),
) -> tuple[bool, str]:
    """子窗合并后按父 flag 再跑一次全局句界门（跨接缝校验）。

    每个子窗自身的 validate_response 只看得见本窗 span，无法发现接缝两侧
    各插一个边界后形成的 2 词短句；这里把各子窗已 applied 的新边界汇总，
    连同当前 annotations 中已有边界一起交给父 flag 的全局门复核。
    """
    s, e = _flag_span(flag)
    inserted_all: set[int] = set()
    for record in records:
        if record.get("type") != "boundary" or record.get("status") != "applied":
            continue
        detail = record.get("applied") or {}
        inserted_all.update(
            int(idx) for idx in detail.get("inserted", [])
            if isinstance(idx, int) and not isinstance(idx, bool))
    merged = {"sentence_ends": sorted(
        _existing_ends(annotations, s, e) | inserted_all)}
    return validate_response(
        flag, merged, annotations, cfg=cfg, atomic_spans=atomic_spans)


def _adjudicate_flag_with_subdivision(
    flag: dict,
    *,
    words: list,
    annotations: list[Annotation],
    glossary: dict | None,
    cfg: dict,
    client: "oc.OllamaClient",
    existing_edits: list[Edit],
    tier_a_spans: frozenset,
    atomic_spans: set,
    rejected_records: list[dict],
    pass_no: int,
    tasks_dir: Path,
) -> tuple[dict, int]:
    """long_run_on 超词数/预算时分窗仲裁；返回 (父记录, 子窗数)。"""
    s, e = _flag_span(flag)
    if flag.get("type") != "long_run_on":
        record = _adjudicate_flag(
            flag, words=words, annotations=annotations, glossary=glossary,
            cfg=cfg, client=client, existing_edits=existing_edits,
            tier_a_spans=tier_a_spans, atomic_spans=atomic_spans,
            rejected_records=rejected_records, pass_no=pass_no,
            tasks_dir=tasks_dir)
        return record, 1

    max_words = int(_cfg_value(cfg, "llm", "max_flag_words"))
    max_tokens = int(_cfg_value(cfg, "llm", "max_prompt_tokens"))
    try:
        est = _boundary_task_estimate(
            flag, words=words, annotations=annotations, glossary=glossary,
            cfg=cfg, atomic_spans=atomic_spans)
    except ValueError:
        est = max_tokens + 1
    if e - s + 1 <= max_words and est <= max_tokens:
        record = _adjudicate_flag(
            flag, words=words, annotations=annotations, glossary=glossary,
            cfg=cfg, client=client, existing_edits=existing_edits,
            tier_a_spans=tier_a_spans, atomic_spans=atomic_spans,
            rejected_records=rejected_records, pass_no=pass_no,
            tasks_dir=tasks_dir)
        return record, 1

    subflags = _subdivide_long_flag(
        flag, words=words, annotations=annotations, glossary=glossary,
        cfg=cfg, atomic_spans=atomic_spans)
    if not subflags:
        record = _adjudicate_flag(
            flag, words=words, annotations=annotations, glossary=glossary,
            cfg=cfg, client=client, existing_edits=existing_edits,
            tier_a_spans=tier_a_spans, atomic_spans=atomic_spans,
            rejected_records=rejected_records, pass_no=pass_no,
            tasks_dir=tasks_dir)
        record["subdivide_budget_exhausted"] = True
        print(f"警告: 超长 flag 细分预算耗尽，单次降级: [{s},{e}]")
        return record, 0
    if len(subflags) == 1:
        record = _adjudicate_flag(
            flag, words=words, annotations=annotations, glossary=glossary,
            cfg=cfg, client=client, existing_edits=existing_edits,
            tier_a_spans=tier_a_spans, atomic_spans=atomic_spans,
            rejected_records=rejected_records, pass_no=pass_no,
            tasks_dir=tasks_dir)
        return record, 1

    print(
        f"超长 flag 细分: {flag['type']} [{s},{e}] "
        f"({e - s + 1} 词) -> {len(subflags)} 子窗"
    )
    records = [
        _adjudicate_flag(
            sub, words=words, annotations=annotations, glossary=glossary,
            cfg=cfg, client=client, existing_edits=existing_edits,
            tier_a_spans=tier_a_spans, atomic_spans=atomic_spans,
            rejected_records=rejected_records, pass_no=pass_no,
            tasks_dir=tasks_dir)
        for sub in subflags
    ]
    statuses = [r["status"] for r in records]
    if "applied" in statuses:
        status = "applied"
    elif all(s == "kept" for s in statuses):
        status = "kept"
    elif "llm_failed" in statuses:
        status = "llm_failed"
    elif any(s in ("gate_rejected", "task_failed", "apply_failed")
             for s in statuses):
        status = "gate_rejected"
    else:
        status = records[-1]["status"] if records else "kept"

    inserted: list[int] = []
    removed: list[int] = []
    region_end = e
    for r in records:
        detail = r.get("applied")
        if isinstance(detail, dict):
            inserted.extend(detail.get("inserted", []))
            removed.extend(detail.get("removed", []))
            if detail.get("region_end") is not None:
                region_end = max(region_end, int(detail["region_end"]))
    parent = {
        "flag_id": _flag_id(flag),
        "type": flag["type"],
        "kind": "boundary",
        "pass": pass_no,
        "word_span": [s, e],
        "payload": None,
        "raw_output": None,
        "parsed": None,
        "gate_result": None,
        "applied": {
            "subdivided": len(subflags),
            "windows": [[a, b] for a, b in
                        (_flag_span(sub) for sub in subflags)],
            "inserted": sorted(set(inserted)),
            "removed": sorted(set(removed)),
            "region_end": region_end,
        },
        "status": status,
    }
    # B5：子窗各自的语义门看不见跨子窗接缝，合并后必须整体过全局门。
    seam_ok, seam_reason = _merged_boundary_seams_ok(
        flag, records, annotations, cfg=cfg, atomic_spans=atomic_spans)
    if not seam_ok:
        parent["status"] = "gate_rejected"
        parent["gate_result"] = {"ok": False, "reason": seam_reason}
    return parent, len(subflags)


def _adjudicate_flag(
    flag: dict,
    *,
    words: list,
    annotations: list[Annotation],
    glossary: dict | None,
    cfg: dict,
    client: "oc.OllamaClient",
    existing_edits: list[Edit],
    tier_a_spans: frozenset,
    atomic_spans: set,
    rejected_records: list[dict],
    pass_no: int,
    tasks_dir: Path,
) -> dict:
    """仲裁单个 flag：build_task -> chat_json -> validate_response -> apply_*。

    返回审计记录并同时写 llm/tasks/<flag_id>.json（F：payload / raw_output
    / parsed / gate_result / applied + 标识与状态）。失败一律转为终态
    记录返回（llm_failed / gate_rejected / apply_failed / task_failed），
    不向上抛（R12：单点失败降级，禁止中断整轮仲裁）。
    """
    flag_id = _flag_id(flag)
    record: dict = {
        "flag_id": flag_id,
        "type": flag["type"],
        "kind": flag_kind(flag["type"]),
        "pass": pass_no,
        "word_span": list(_flag_span(flag)),
        "payload": None,
        "raw_output": None,
        "parsed": None,
        "gate_result": None,
        "applied": None,
        "status": None,
    }

    def finish(status: str, *, reason: str = "", detail=None) -> dict:
        record["status"] = status
        if reason:
            record["reason"] = reason
        if detail is not None:
            record["applied"] = detail
        with (tasks_dir / f"{flag_id}.json").open("w", encoding="utf-8") as f:
            json.dump(record, f, ensure_ascii=False, indent=2)
        return record

    try:
        task = build_task(flag, words, annotations, glossary, cfg=cfg,
                          atomic_spans=atomic_spans)
    except ValueError as exc:
        return finish("task_failed", reason=f"task_failed: {exc}")
    record["payload"] = task["payload"]

    try:
        parsed, raw = client.chat_json(task["prompt"], task["schema"])
    except oc.OllamaError as exc:
        raw = getattr(exc, "raw_output", None)
        record["raw_output"] = raw
        record["raw_output_unavailable_reason"] = (
            None if raw is not None
            else "Ollama 未返回可解析原始文本；错误位置见 error_detail")
        record["error_detail"] = {
            "error": str(exc),
            "position": getattr(exc, "error_position", None),
            "attempts": getattr(exc, "attempts", None),
            "last_error": getattr(exc, "last_error", None),
        }
        return finish("llm_failed", reason=f"llm_failed: {exc}")
    record["raw_output"] = raw
    record["parsed"] = parsed

    ok, gate_reason = validate_response(
        flag, parsed, annotations, cfg=cfg, atomic_spans=atomic_spans)
    record["gate_result"] = {"ok": ok, "reason": gate_reason}
    if not ok:
        return finish("gate_rejected", reason=f"gate_rejected: {gate_reason}")

    try:
        if task["kind"] == "boundary":
            summary = apply_sentence_ends(flag, parsed, annotations)
            changed = bool(summary["inserted"] or summary["removed"])
            return finish("applied" if changed else "kept", detail=summary)
        if task["kind"] == "punct":
            assigned = apply_punct_assign(flag, parsed, annotations)
            return finish(
                "applied" if assigned else "kept", detail={"assigned": assigned})
        # glossary：reject -> 终态；accept -> edit 过 §6 全门店（不豁免）
        edit = apply_verdict(flag, parsed)
        if edit is None:
            return finish("rejected", detail={"verdict": "reject"})
        # 跨句守卫（§13）：nlp_a 造 flag 早于句界，glossary span 可能横跨
        # 句末；跨句 replace 会产生跨句原子单元，下游 cue 跨句（R7）。
        # 保守拒入 rejected.json（edit_rejected，可人工兜底）。
        sid_a = annotations[edit.span[0]].sentence_id
        sid_b = annotations[edit.span[1]].sentence_id
        if sid_a is None or sid_b is None or sid_a != sid_b:
            reason = (
                f"edit_gate: 跨句 span [{edit.span[0]},{edit.span[1]}]"
                f"（词分属句 {sid_a}/{sid_b}，R7 cue 不跨句），保守拒绝")
            rejected_records.append(
                {**edit.to_dict(), "reject_reason": reason})
            return finish("edit_rejected", detail={
                "edit": edit.to_dict(), "reject_reason": reason})
        accepted_edit, reject_reason = _submit_llm_edit(
            edit, existing_edits, tier_a_spans, words, cfg)
        if accepted_edit is None:
            rejected_records.append(
                {**edit.to_dict(), "reject_reason": reject_reason})
            return finish("edit_rejected", detail={
                "edit": edit.to_dict(), "reject_reason": reject_reason})
        existing_edits.append(accepted_edit)
        # 活态：后续边界门不切新原子 span（闭区间 -> 半开）
        atomic_spans.add(
            (accepted_edit.span[0], accepted_edit.span[1] + 1))
        return finish("applied", detail={"edit": accepted_edit.to_dict()})
    except ValueError as exc:
        return finish("apply_failed", reason=f"apply_failed: {exc}")


def process_video(
    video: str,
    force: bool = False,
    *,
    unload_at_end: bool = False,
    alignment_dir: Path | None = None,
    refine_dir: Path | None = None,
    courses_path: Path | None = None,
    glossary_dir: Path | None = None,
) -> dict:
    """M10：对一个视频执行 LLM 仲裁端到端（§8.3；R2/R3/R6/R9/R10/R12）。

    流程：读态（事实层只读）->（有 flag 时 ollama_client.check_ready 前置
    检查，未通过抛 RuntimeError）-> 按 §8.3 顺序逐 flag 活态仲裁
    （build_task 基于当下 annotations/edits；atomic_spans = 既有非 llm
    replace spans + 本轮 accepted llm spans；被拒 llm edit 走 rejected.json，
    重试耗尽/语义门拒/应用失败记 unresolved）-> <= llm.max_passes 轮
    （轮间 nlp_b.build_flags 重建 4 类，已裁决签名不重复处理；无覆写则
    不再进位）-> renumber_sentences -> annotations 全量写回 + edits/
    rejected 按 source 分区写回（保留非 llm、替换 llm，重跑幂等）->
    unresolved/metrics/spotcheck 落盘 ->（unload_at_end=True 时显式卸载）。

    断点续跑：llm/metrics.json 已存在且未 --force -> 跳过（返回 {}）；
    --force 清空 llm/tasks 审计后全量重裁。全部 flag 未解决时不写
    metrics.json（保留重试机会，下次运行不再被断点跳过）。

    alignment_dir / refine_dir / courses_path / glossary_dir 缺省用模块
    常量（测试注入临时目录用）。返回诊断摘要 dict。
    """
    started = time.perf_counter()
    base_alignment = alignment_dir if alignment_dir is not None else ALIGNMENT_DIR
    base_refine = refine_dir if refine_dir is not None else REFINE_DIR
    video_refine_dir = base_refine / video
    llm_dir = video_refine_dir / "llm"
    tasks_dir = llm_dir / "tasks"
    metrics_path = llm_dir / "metrics.json"

    if not force and metrics_path.exists():
        print(f"跳过（产物已存在，--force 可强制重算）: {metrics_path}")
        return {}

    annotations_path = video_refine_dir / "annotations.json"
    edits_path = video_refine_dir / "edits.json"
    flags_path = video_refine_dir / "flags.json"
    with annotations_path.open("r", encoding="utf-8") as f:
        annotations = [Annotation.from_dict(item) for item in json.load(f)]
    full_path = base_alignment / video / "full.json"
    with full_path.open("r", encoding="utf-8") as f:
        words = [Word.from_dict(item) for item in json.load(f)["words"]]
    if len(annotations) != len(words):
        raise ValueError(
            f"annotations.json 与 full.json.words 长度不一致: "
            f"{len(annotations)} != {len(words)}")
    original = [copy.copy(a) for a in annotations]  # spotcheck before 快照

    with edits_path.open("r", encoding="utf-8") as f:
        disk_edits = [Edit.from_dict(item) for item in json.load(f)]
    # 本轮替换 llm 分区（E）：基线 = 既有非 llm edits + 本轮 accepted llm edits
    preserved_edits = [e for e in disk_edits if e.source != "llm"]
    existing_edits: list[Edit] = list(preserved_edits)
    llm_edits: list[Edit] = []
    atomic_spans = {
        (e.span[0], e.span[1] + 1)  # Edit.span 闭区间 -> 门用半开 [a, b)
        for e in preserved_edits if e.op == "replace"}
    tier_a_spans = glossary_tier_a_spans(preserved_edits)

    with flags_path.open("r", encoding="utf-8") as f:
        flags = json.load(f)
    if not isinstance(flags, list):
        raise ValueError(f"flags.json 顶层必须是数组: {flags_path}")
    for flag in flags:
        if not isinstance(flag, dict) or flag.get("type") not in _RUNNER_TYPE_ORDER:
            raise ValueError(f"flags.json 含未知/非法条目: {flag!r}")
        _flag_span(flag)  # 结构校验（非法抛 ValueError）
        if not isinstance(flag.get("evidence"), str):
            raise ValueError(f"flags.json 条目 evidence 必须是 str: {flag!r}")

    cfg = load_config()
    ordered = _order_flags(flags)
    if not ordered:
        # 无 flag：零 LLM 调用完成（写零 metrics 供断点续跑，不动其他产物）
        metrics = {
            "video": video, "passes": 0, "flag_total": 0, "flag_by_type": {},
            "resolved_total": 0, "resolved_by_type": {}, "status_counts": {},
            "unresolved_total": 0, "edit_accepted": 0, "edit_rejected": 0,
            "flag_subdivided": 0, "subwindow_total": 0,
            "llm_calls": 0, "llm_retries": 0,
            "sentence_total_before": len({
                a.sentence_id for a in original if a.sentence_id is not None}),
            "sentence_total_after": len({
                a.sentence_id for a in annotations if a.sentence_id is not None}),
            "elapsed_seconds": round(time.perf_counter() - started, 3),
        }
        tasks_dir.mkdir(parents=True, exist_ok=True)
        _dump_json(metrics_path, metrics)
        _dump_json(llm_dir / "unresolved.json", [])
        _dump_json(llm_dir / "spotcheck.json", [])
        print(f"LLM 仲裁完成: 无 flag，零调用 -> {metrics_path}")
        return metrics

    oc.check_ready(cfg)  # 未通过抛 RuntimeError（CLI 报错 / inference R12 降级）
    client = oc.OllamaClient(cfg)
    max_passes = int(_cfg_value(cfg, "llm", "max_passes"))

    tasks_dir.mkdir(parents=True, exist_ok=True)
    for stale in tasks_dir.glob("*.json"):
        stale.unlink()  # --force 重裁：清空本视频旧审计（防跨轮混排）

    glossary = resolve_glossary(
        video, courses_path=courses_path, glossary_dir=glossary_dir)

    adjudicated: dict[tuple, tuple[dict, dict]] = {}
    rejected_records: list[dict] = []
    state_changed = False
    passes_used = 0
    flag_subdivided = 0
    subwindow_total = 0
    # D2：本轮及此前轮仲裁插入的句界起点（word 索引），轮间累积传给
    # nlp_b.build_flags，避免把自造句界当可疑句首反复 flag。
    inserted_sentence_starts: set[int] = set()
    pass_flags = ordered
    for pass_no in range(1, max_passes + 1):
        passes_used = pass_no
        print(f"第 {pass_no}/{max_passes} 轮仲裁: {len(pass_flags)} 个候选 flag")
        for flag in pass_flags:
            signature = _flag_signature(flag)
            if signature in adjudicated:
                continue  # 卡片 D：已裁决（含未解决）签名不重复处理
            record, window_count = _adjudicate_flag_with_subdivision(
                flag,
                words=words, annotations=annotations, glossary=glossary,
                cfg=cfg, client=client, existing_edits=existing_edits,
                tier_a_spans=tier_a_spans, atomic_spans=atomic_spans,
                rejected_records=rejected_records, pass_no=pass_no,
                tasks_dir=tasks_dir)
            if window_count > 1:
                flag_subdivided += 1
                subwindow_total += window_count
            adjudicated[signature] = (flag, record)
            print(f"  [{len(adjudicated)}] {flag['type']} "
                  f"{flag['word_span']} -> {record['status']}")
            if record["status"] == "applied":
                state_changed = True
                detail = record.get("applied")
                if isinstance(detail, dict) and "inserted" in detail:
                    region_end = int(detail.get("region_end", -1))
                    for idx in detail["inserted"]:
                        if int(idx) < region_end:
                            inserted_sentence_starts.add(int(idx) + 1)
        if pass_no >= max_passes or not state_changed:
            break  # 无覆写时轮间重建必然同签名，直接收敛（§13）
        pass_flags = _rebuild_flags(
            video, annotations, cfg,
            alignment_dir=base_alignment, refine_dir=base_refine,
            skip_case_conflict_at=inserted_sentence_starts)

    # 指标口径：全部轮次处理的去重签名数（含轮间重建新出现的 flag）
    total_flags = len(adjudicated)

    # accepted llm edits 裁决时已追加进 existing_edits（门视图），此处按
    # source 收割供分区写回与指标（本轮 llm 分区：不混入磁盘旧 llm）
    llm_edits = [e for e in existing_edits if e.source == "llm"]

    # ---- 写回（E）：renumber -> annotations 全量 + edits/rejected 分区 ----
    sentence_total_before = len({
        a.sentence_id for a in original if a.sentence_id is not None})
    sentence_total_after = renumber_sentences(annotations)
    with annotations_path.open("w", encoding="utf-8") as f:
        json.dump([a.to_dict() for a in annotations], f,
                  ensure_ascii=False, indent=2)

    final_edits = preserved_edits + llm_edits
    with edits_path.open("w", encoding="utf-8") as f:
        json.dump([e.to_dict() for e in final_edits], f,
                  ensure_ascii=False, indent=2)

    rejected_path = video_refine_dir / "rejected.json"
    _dump_json(
        rejected_path, _load_preserved_rejected(rejected_path) + rejected_records)

    unresolved = []
    for flag, record in adjudicated.values():
        if record["status"] in _UNRESOLVED_STATUSES:
            unresolved.append({
                "type": flag["type"],
                "sentence_id": flag.get("sentence_id"),
                "word_span": flag["word_span"],
                "context": flag.get("context", ""),
                "evidence": flag["evidence"],
                "reason": record.get("reason", record["status"]),
            })
    unresolved.sort(key=lambda u: (u["word_span"][0], u["word_span"][1]))
    _dump_json(llm_dir / "unresolved.json", unresolved)

    # ---- 指标（G）----
    status_counts = Counter(record["status"] for _, record in adjudicated.values())
    resolved_total = sum(status_counts[s] for s in _RESOLVED_STATUSES)
    resolved_by_type = Counter(
        flag["type"] for flag, record in adjudicated.values()
        if record["status"] in _RESOLVED_STATUSES)
    elapsed = round(time.perf_counter() - started, 3)
    metrics = {
        "video": video,
        "passes": passes_used,
        "flag_total": total_flags,
        "flag_by_type": dict(sorted(Counter(
            flag["type"] for flag, _ in adjudicated.values()).items())),
        "resolved_total": resolved_total,
        "resolved_by_type": dict(sorted(resolved_by_type.items())),
        "status_counts": dict(sorted(status_counts.items())),
        "unresolved_total": len(unresolved),
        "edit_accepted": len(llm_edits),
        "edit_rejected": len(rejected_records),
        "flag_subdivided": flag_subdivided,
        "subwindow_total": subwindow_total,
        "llm_calls": client.calls,
        "llm_retries": client.retries,
        "sentence_total_before": sentence_total_before,
        "sentence_total_after": sentence_total_after,
        "elapsed_seconds": elapsed,
    }
    if total_flags and resolved_total == 0:
        # 全部 flag 未解决（如 Ollama 中途失联）：不写 metrics 断点，保留重试机会
        print("警告: 全部 flag 未解决，不写 llm/metrics.json（下次运行可重试）")
    else:
        _dump_json(metrics_path, metrics)

    spotcheck = _build_spotcheck(
        adjudicated, words, original, annotations, final_edits, disk_edits)
    _dump_json(llm_dir / "spotcheck.json", spotcheck)

    if unload_at_end:
        client.unload()
        print("模型已显式卸载（§11；CLI 独立运行）")

    rate = resolved_total / total_flags if total_flags else 0.0
    gate_rate = status_counts["gate_rejected"] / total_flags if total_flags else 0.0
    print(f"LLM 仲裁完成: flags={total_flags} "
          + " ".join(f"{k}={v}" for k, v in metrics["flag_by_type"].items()))
    print(f"  解决 {resolved_total}/{total_flags} ({rate:.1%}) "
          f"未解决={len(unresolved)}（门拒率 {gate_rate:.1%}；"
          f"llm_failed={status_counts['llm_failed']} "
          f"apply_failed={status_counts['apply_failed']}）")
    print(f"  裁决分布: " + " ".join(
        f"{k}={v}" for k, v in metrics["status_counts"].items()))
    print(f"  LLM 调用={client.calls} 重试={client.retries} "
          f"轮次={passes_used} 耗时={elapsed:.1f}s")
    print(f"  超长 flag 细分: {flag_subdivided} 个（子窗 {subwindow_total}）")
    print(f"  句子数: {sentence_total_before} -> {sentence_total_after}")
    print(f"  edit: accepted={len(llm_edits)} rejected={len(rejected_records)}")
    print(f"  产物: {metrics_path} / unresolved.json / spotcheck.json / tasks/")
    return metrics


def _dump_json(path: Path, data) -> None:
    """utf-8 + ensure_ascii=False 落盘（R12；父目录自动创建）。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="M10: LLM 仲裁 runner（Ollama；§8.3 顺序、<=2 轮、审计与抽检）")
    parser.add_argument("--video", required=True,
                        help="视频名（不含扩展名，即 alignment 子目录名）")
    parser.add_argument("--force", action="store_true",
                        help="忽略已存在产物，强制重算（清空 llm/tasks 审计）")
    args = parser.parse_args()

    try:
        process_video(args.video, force=args.force, unload_at_end=True)
    except (FileNotFoundError, ValueError) as exc:
        print(f"错误: {exc}")
        return 1
    except RuntimeError as exc:  # 前置检查未通过（Ollama 不可达 / 模型未拉取）
        print(f"错误: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
