"""补丁引擎：校验门（ARCHITECTURE §6）+ 应用（§2.3）+ rejected.json（R6）。

- validate_edits: 按 §6 顺序执行校验门，返回 (accepted, rejected)；
  每条被拒补丁都带 reject_reason（R6：禁止静默丢弃）。
- apply_edits: 纯函数，把 edits 应用到词流，产出显示单元；不写任何文件。
- write_rejected: 把被拒补丁写入 rejected.json（utf-8, ensure_ascii=False）。

阈值全部来自 config.yaml（R9），不在此硬编码；测试可用 config 参数注入。
"""

import bisect
import json
import string
from pathlib import Path

from rapidfuzz.distance import Levenshtein

from pipeline.config import load_config
from pipeline.schema import DisplayUnit, Edit, Word


def normalize_text(s: str) -> str:
    """casefold 后仅保留字母与数字。"""
    return "".join(ch for ch in s.casefold() if ch.isalnum())


def literal_key(text: str) -> str:
    """保留词内连字符/大小写折叠的 literal 键（仅去词首尾标点）。

    normalize_text 会抹掉连字符，DCTCP 与 DC-TCP 归一后同形；术语匹配
    需要原文 literal 优先消歧。nlp_a 纠错与 translate 注入共用本函数，
    禁止两处各写一份。
    """
    parts = [token.strip(string.punctuation).casefold()
             for token in str(text).split()]
    return " ".join(part for part in parts if part)


def literal_priority(candidates: list[dict], raw_text: str) -> list[dict]:
    """候选 surface 的 literal 优先消歧（nlp_a / translate 共用）。

    原文 literal 与候选 literal 完全相等时只保留命中候选；没有 literal
    命中才回退原候选集。DCTCP / DC-TCP 归一后同形但 literal 不同，
    各自 literal 命中自身，禁止互相替换。
    """
    raw = literal_key(raw_text)
    hits = [item for item in candidates if item.get("literal") == raw]
    return hits if hits else list(candidates)


# ---------------------------------------------------------------------------
# 校验门（§6：越界 -> 不重叠 -> 相似度 -> delete 白名单 -> 密度）
# ---------------------------------------------------------------------------


def _cfg_value(config: dict, section: str, key: str):
    try:
        return config[section][key]
    except (KeyError, TypeError) as exc:
        raise ValueError(
            f"config 缺少 {section}.{key}（R9：数值参数必须来自 config.yaml）"
        ) from exc


def _as_words(words) -> list[Word]:
    result = []
    for item in words:
        if isinstance(item, Word):
            result.append(item)
        else:
            result.append(Word.from_dict(item))
    return result


def _rejected_payload(edit: Edit, reason: str) -> dict:
    """被拒补丁的记录条目：edit 字段 + reject_reason（R6）。"""
    try:
        payload = edit.to_dict()
    except ValueError:
        # schema 非法的 edit 无法走 to_dict（内部有 validate），手工展开字段
        span = edit.span
        payload = {
            "op": edit.op,
            "span": [span[0], span[1]] if isinstance(span, (list, tuple)) else span,
            "source": edit.source,
            "reason": edit.reason,
        }
        if edit.text is not None:
            payload["text"] = edit.text
    payload["reject_reason"] = reason
    return payload


def _delete_word_allowed(norm_texts: list[str], k: int,
                         filler_set: set, dedup_set: set) -> bool:
    """delete 白名单：语气词命中 filler_whitelist，
    或相邻重复词且该词在 dedup_whitelist（归一化后比较，大小写不敏感）。"""
    text = norm_texts[k]
    if text in filler_set:
        return True
    if text in dedup_set:
        if k > 0 and norm_texts[k - 1] == text:
            return True
        if k + 1 < len(norm_texts) and norm_texts[k + 1] == text:
            return True
    return False


def _max_window_edited_ratio(
    edited_indices: list[int], n: int, window: int, span: tuple[int, int],
) -> float:
    """当前编辑 span 附近有效滑窗内被编辑词的最大占比。

    只检查包含当前编辑 span 的滑窗，不扫描全片无关窗口：远处密集簇
    不得拦住无关位置的编辑。有效窗口 w = min(window, N)；N < window
    时整条词流视为一个窗口，短词流同样受保护。

    span 长于有效窗口时，单个窗口无法完整包含 span，退化为检查与
    span 相交的窗口（仍只看局部）。N=0 或无编辑词时返回 0.0（无门）。
    """
    if window <= 0 or n <= 0 or not edited_indices:
        return 0.0
    size = min(window, n)
    i, j = span
    # 包含整个 span 的窗口起点范围：start <= i 且 start+size-1 >= j。
    first = max(0, j - size + 1)
    last = min(i, n - size)
    if first > last:
        # span 长于窗口：改为与 span 相交的窗口。
        first = max(0, i - size + 1)
        last = min(j, n - size)
        if first > last:
            return 0.0
    merged = sorted(set(edited_indices))
    best = 0
    for start in range(first, last + 1):
        count = (
            bisect.bisect_right(merged, start + size - 1)
            - bisect.bisect_left(merged, start)
        )
        if count > best:
            best = count
    return best / size


def validate_edits(edits, words, *, tier_a_spans=frozenset(), config=None):
    """按 §6 顺序校验补丁，返回 (accepted: list[Edit], rejected: list[dict])。

    校验门顺序：越界 -> 不重叠（按 span 起点排序，与已接受 span 重叠者拒）
    -> 相似度（仅 replace；tier_a_spans 中的 span 豁免）
    -> delete 白名单 -> 密度（仅检查包含当前编辑 span 的有效滑窗
    w = min(density_window, N)，不扫描全片无关窗口；普通编辑词占比
    <= max_density；reason=exact_correction 的人工审定精确纠错豁免
    密度门且不计入分子，其余门照常）。

    tier_a_spans: 豁免相似度检查的 span 集合（仅 Tier A 术语，§7.2）。
    config: 缺省读 config.yaml；测试可注入同构 dict。
    每条 rejected 记录为 {**edit 字段, "reject_reason": ...}。
    """
    if config is None:
        config = load_config()

    max_distance = float(_cfg_value(config, "edits", "max_distance"))
    max_density = float(_cfg_value(config, "edits", "max_density"))
    density_window = int(_cfg_value(config, "edits", "density_window"))
    filler_whitelist = _cfg_value(config, "edits", "filler_whitelist")
    dedup_whitelist = _cfg_value(config, "edits", "dedup_whitelist")
    filler_set = {normalize_text(t) for t in filler_whitelist}
    dedup_set = {normalize_text(t) for t in dedup_whitelist}

    word_list = _as_words(words)
    n = len(word_list)
    norm_texts = [normalize_text(w.text) for w in word_list]
    tier_a = {tuple(span) for span in tier_a_spans}

    # 前置：schema 非法的 edit 直接拒绝（无法参与排序与各门）
    candidates: list[Edit] = []
    rejected: list[dict] = []
    for edit in edits:
        if not isinstance(edit, Edit):
            raise TypeError(f"edits 元素必须是 Edit，实际为 {type(edit).__name__}")
        try:
            edit.validate()
        except ValueError as exc:
            rejected.append(_rejected_payload(edit, f"invalid_edit: {exc}"))
        else:
            candidates.append(edit)

    candidates.sort(key=lambda e: (e.span[0], e.span[1]))

    accepted: list[Edit] = []
    accepted_spans: list[tuple[int, int]] = []
    # 密度分子只收普通编辑；curated exact_correction 虽 accepted 但不入。
    density_indices: list[int] = []

    for edit in candidates:
        i, j = edit.span

        # 门 1：越界 0 <= i <= j < N
        if not (0 <= i <= j < n):
            rejected.append(_rejected_payload(
                edit, f"out_of_range: span [{i}, {j}] 越界，词数 N={n}"))
            continue

        # 门 2：不重叠（闭区间共享端点也算重叠）
        clash = next(
            (s for s in accepted_spans if s[0] <= j and i <= s[1]), None)
        if clash is not None:
            rejected.append(_rejected_payload(
                edit,
                f"overlap: span [{i}, {j}] 与已接受 span [{clash[0]}, {clash[1]}] 重叠"))
            continue

        # 门 3：相似度（仅 replace；仅 Tier A span 豁免）
        if edit.op == "replace" and (i, j) not in tier_a:
            original = normalize_text(
                " ".join(w.text for w in word_list[i:j + 1]))
            distance = Levenshtein.normalized_distance(
                normalize_text(edit.text), original)
            if distance > max_distance:
                rejected.append(_rejected_payload(
                    edit,
                    f"similarity: 归一化编辑距离 {distance:.3f} > {max_distance}"))
                continue

        # 门 4：delete 白名单（语气词 / dedup 白名单内的相邻重复词）
        if edit.op == "delete":
            bad = next(
                (k for k in range(i, j + 1)
                 if not _delete_word_allowed(norm_texts, k, filler_set, dedup_set)),
                None)
            if bad is not None:
                rejected.append(_rejected_payload(
                    edit,
                    "delete_whitelist: "
                    f"word[{bad}]={word_list[bad].text!r} 不是语气词，"
                    "也不是 dedup_whitelist 内的相邻重复词"))
                continue

        # 门 5：密度（含本 span 后，仅检查包含当前 span 的有效滑窗
        # w = min(density_window, N) 内普通编辑词占比 <= max_density；
        # N=0 时无门）。远处密集簇不扫描，不得拦住无关位置的编辑。
        # A3/D：人工审定的 exact_correction 是零风险精确串替换，豁免
        # 密度门且不计入密度分子；其余 reason（含模糊/LLM 改写）仍照常
        # 受密度约束。
        if edit.reason != "exact_correction":
            edited = density_indices + list(range(i, j + 1))
            effective_window = min(density_window, n)
            if _max_window_edited_ratio(
                    edited, n, effective_window, (i, j)) > max_density:
                rejected.append(_rejected_payload(
                    edit,
                    f"density: 有效滑窗 {effective_window} 词内被编辑词占比超过 {max_density}"))
                continue

        accepted.append(edit)
        accepted_spans.append((i, j))
        if edit.reason != "exact_correction":
            for k in range(i, j + 1):
                bisect.insort(density_indices, k)

    return accepted, rejected


# ---------------------------------------------------------------------------
# 应用（§2.3：时间戳继承，span 为原子单元；纯函数，禁止写文件）
# ---------------------------------------------------------------------------


def apply_edits(words, edits) -> list[DisplayUnit]:
    """把（已过校验门的）edits 应用到词流，返回显示单元列表。

    - 未编辑词 -> 单词单元（text 为对齐器原文，atomic=False）；
    - replace span -> 原子单元（text=edit.text，
      时间 = 首词 global_start_time ~ 末词 global_end_time，atomic=True）；
    - delete span -> 不产生单元；
    - 零时长词保留文本，时间原样继承，不丢弃；
    - 单元顺序与词序一致。

    words / edits 均接受 dataclass 或 dict（dict 走 schema 校验）。
    纯函数：不写任何文件。
    """
    word_list = _as_words(words)
    n = len(word_list)

    edit_list = []
    for item in edits:
        edit_list.append(item if isinstance(item, Edit) else Edit.from_dict(item))

    # span -> edit 覆盖表；重叠是调用方绕过 validate_edits 的错误，直接报错
    coverage: dict[int, Edit] = {}
    for edit in sorted(edit_list, key=lambda e: (e.span[0], e.span[1])):
        i, j = edit.span
        if edit.op not in ("replace", "delete"):
            raise ValueError(f"apply_edits: 不支持的 op={edit.op!r}（v1 仅 replace|delete）")
        if not (0 <= i <= j < n):
            raise ValueError(
                f"apply_edits: span [{i}, {j}] 越界，词数 N={n}（须先过 validate_edits）")
        for k in range(i, j + 1):
            if k in coverage:
                other = coverage[k]
                raise ValueError(
                    f"apply_edits: span [{i}, {j}] 与 [{other.span[0]}, {other.span[1]}] "
                    f"在词 {k} 重叠（须先过 validate_edits）")
            coverage[k] = edit

    units: list[DisplayUnit] = []
    emitted: set[tuple[int, int]] = set()

    for k in range(n):
        edit = coverage.get(k)
        if edit is None:
            word = word_list[k]
            unit = DisplayUnit(
                text=word.text,
                start=float(word.global_start_time),
                end=float(word.global_end_time),
                word_span=(k, k),
                atomic=False,
            )
            unit.validate()
            units.append(unit)
            continue

        i, j = edit.span
        if i != k or (i, j) in emitted:
            continue  # span 中间词 / 已产出（delete 也不产出）
        emitted.add((i, j))

        if edit.op == "replace":
            unit = DisplayUnit(
                text=edit.text,
                start=float(word_list[i].global_start_time),
                end=float(word_list[j].global_end_time),
                word_span=(i, j),
                atomic=True,
            )
            unit.validate()
            units.append(unit)
        # delete: 不产生单元

    return units


# ---------------------------------------------------------------------------
# rejected.json（R6）
# ---------------------------------------------------------------------------


def write_rejected(rejected, path) -> None:
    """把被拒补丁列表写入 rejected.json（utf-8, ensure_ascii=False）。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    with path.open("w", encoding="utf-8") as f:
        json.dump(rejected, f, ensure_ascii=False, indent=4)

    print(f"被拒补丁已记录: {len(rejected)} 条 -> {path}")
