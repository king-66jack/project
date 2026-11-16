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
    （atomic_spans 来自 replace edits）；已有边界可保留/删除、不受 3 词
    限制；省略句末边界 = 与后一句合并（合并区域延伸到后一句句末，
    故其右侧词数按合并后计）；最后一词的句末边界不可删除；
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
删词计入，属已知简化，§13）。本模块只读写内存对象，事实层与文件只读
不写（R2/R3）；文件写回与仲裁循环、重试属 M10 runner。

CLI：无（禁止调用 LLM；runner 属 M10）。
"""

import ast
import functools
import json
import re
from pathlib import Path

from pipeline.config import SCRIPT_DIR, load_config
from pipeline.schema import Annotation, Edit

SCHEMAS_DIR = Path(__file__).resolve().parent / "schemas"
TEMPLATES_DIR = SCRIPT_DIR / "templates"

BOUNDARY_FLAG_TYPES = ("long_run_on", "case_conflict", "tiny_sentence")
PUNCT_FLAG_TYPES = ("unmapped_region",)
GLOSSARY_FLAG_TYPES = ("glossary_ambiguous",)
VERDICT_VALUES = ("accept", "reject")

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
    if anchor is not None:
        before_sid = max((sid for sid in bounds if sid < anchor), default=None)
        after_sid = min((sid for sid in bounds if sid > anchor), default=None)
        if before_sid is not None:
            f, l = bounds[before_sid]
            before = [[i, words[i].text] for i in range(f, l + 1)]
        if after_sid is not None:
            f, l = bounds[after_sid]
            after = [[i, words[i].text] for i in range(f, l + 1)]

    payload: dict = {
        "flag_type": flag["type"],
        "evidence": flag["evidence"],
        "before": before,
        "target": target,
        "after": after,
    }
    term_info = None
    if kind == "boundary":
        payload["target_span"] = [s, e]
        payload["existing_ends"] = sorted(_existing_ends(annotations, s, e))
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
    payload_json = json.dumps(payload, ensure_ascii=False, indent=2)

    return {
        "type": flag["type"],
        "kind": kind,
        "flag": flag,
        "numbered_words": target,
        "context_before": before,
        "context_after": after,
        "term": term_info,
        "schema": load_schema(KIND_SCHEMA[kind]),
        "prompt": template.replace("{{payload}}", payload_json),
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
