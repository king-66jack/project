"""句内 DP 切分 + 英文折行 + 时长规整（M5，ARCHITECTURE §9、R7/R8/R9/R11/R12）。

输入（只读）：render_units(video) 的显示单元流（M4a，显示文本唯一来源）+
REFINE_DIR/<video>/annotations.json 的 sentence_id。
输出：REFINE_DIR/<video>/cues.json（zh_lines 空列表）、
SUBTITLE_DIR/<video>.en.srt、REFINE_DIR/<video>/metrics.json + 摘要打印。

算法规格（M5 卡片 A–G）：
A. 单元按 annotations.sentence_id 顺序分组，DP 逐句独立求解，cue 绝不跨句（R7）。
B. 切点分级（§9.2，惩罚 boundary_penalties）：
   1 左单元文本以句内标点（, ; : —）结尾；2 右单元首词 ∈ 连词集；
   3 右单元首词 ∈ 介词集；4 其余（兜底）。
C. 禁止切点（硬排除，不得仅靠惩罚）：切点只存在于单元之间（原子单元天然不拆）；
   左单元末词 ∈ 冠词/助动词/介词/连词/否定词集合；右单元首词或左单元末词 == not。
D. 硬约束（不可行 cue 直接排除，禁止惩罚软化）：字符/词数/原始时长/行数上限 +
   词数下限（句内末条允许 min_words_last）。
   与卡片的偏差（实测披露）：CPS 不在 DP 硬约束内——对齐器词时间紧凑，实测
   48/70 句整句原始 CPS > 15（连续词区 chars/duration 是语音固定属性，切分无法
   改变），DP 硬约束无解；CPS 改由 G 阶段静音延展达标（R8 允许的唯一手段），
   残余计入 metrics.cps_over_cues。上限类硬约束仍然从不放宽。
   不可满足兜底（A1）：若全部硬约束下无解，仅放宽 max_duration 重解一次
   （字符/词数/行数/原子/不跨句全部保持），取总时长最小的可行解并记
   duration_relaxed_sentences；仍无解时按单元强制切分并计入 emergency 指标，
   禁止抛异常终止（A4）。
E. DP 最小代价（禁止贪心）：Σ 切点等级惩罚 × dp_weights.boundary
   + 两行惩罚 × dp_weights.two_line + 两行长度差/行宽 × dp_weights.imbalance；
   代价相同取先到的 i（倾向更长末段/更少 cue）。
   兜底：整句词数低于下限（tiny_sentence 已标记）时按 ≥1 词重解，仅在严格
   约束无可行解时触发并警告；上限类硬约束在兜底中同样不放宽。
F. 折行（cue 内）：1 行优先；超行宽按 B/C 同套分级选折点（C 禁止折点排除），
   两行各 ≤ en_max_chars_per_line 且同等级内尽量均衡；单个超宽单元所在行
   允许溢出 + 计数（wrap_overflow_count）。
G. 时长规整（§9.4，DP 之后统一执行，数值全读 config）：
   1. cue 边界 = 首末单元时间（R8 继承）。
   2. 全零时长 cue 先并入相邻同句 cue（不可行则保留 + 警告，交给 3 处理）。
   3. 时长 < min_duration → 向后延展，上限 = min(下一 cue start − min_gap,
      start + max_duration)；仍不足与右邻同句 cue 循环合并重新折行；
      合并不可行则保留 + 警告 + short_duration_cues 计数。
   4. 时长 > max_duration → 终点收敛至 min(start + max_duration,
      下一 cue start − min_gap)，且不早于 start + min_duration；
      计入 duration_clamped_cues（A2）。收敛在 CPS 延展前执行，使超长 cue
      仍会被 CPS 复核并正确累计 cps_over_cues。
   5. CPS > en_cps_max → 终点向后延展至 chars/en_cps_max（同样的两个上限）；
      空间不足保留 + cps_over_cues 计数（静音延展是 R8 允许的唯一手段）。
   6. 时长 > max_duration 复核：A2 收敛后应不再出现；一旦出现打印警告并由
      overlong_cues 指标暴露（禁止软化）。
   7. 尾部静音延展 tail_pad，且最终时长 ≤ max_duration、不越过下一 cue start − min_gap。

断点续跑（卡片 I）：cues.json 已存在且未 --force 时跳过。
"""

import argparse
import json
import time

from pipeline.config import REFINE_DIR, SUBTITLE_DIR, load_config
from pipeline.metrics import (
    compute_metrics,
    count_words,
    print_metrics,
    write_metrics,
)
from pipeline.render import render_units
from pipeline.schema import Annotation, Cue, DisplayUnit
from pipeline.srt import write_en_srt

# ---------------------------------------------------------------------------
# 切点分级的语义词集（M5 卡片 B/C；语义常量，非数值参数，不入 config）
# ---------------------------------------------------------------------------

_SENTENCE_INNER_PUNCT = (",", ";", ":", "—")  # 等级 1：左单元句内标点结尾
_CONJ_WORDS = frozenset({"because", "so", "and", "but", "which", "that", "when", "if"})
_PREP_WORDS = frozenset({"in", "on", "at", "with", "for", "from", "to"})
_FORBIDDEN_LEFT_WORDS = frozenset(
    {
        "a", "an", "the", "is", "are", "was", "were", "be", "been", "being", "am",
        "do", "does", "did", "have", "has", "had", "will", "would", "can", "could",
        "should", "may", "might", "must", "of", "in", "on", "at", "to", "for",
        "with", "from", "by", "as", "and", "but", "or", "not",
    }
)
_NOT_WORD = "not"
_TOKEN_STRIP_CHARS = ",.!?;:\"'()[]{}…—–“”‘’"


def _first_word(text: str) -> str:
    """单元文本首词（小写、去首尾标点）。"""
    for token in text.split():
        word = token.strip(_TOKEN_STRIP_CHARS).lower()
        if word:
            return word
    return ""


def _last_word(text: str) -> str:
    """单元文本末词（小写、去首尾标点）。"""
    for token in reversed(text.split()):
        word = token.strip(_TOKEN_STRIP_CHARS).lower()
        if word:
            return word
    return ""


# ---------------------------------------------------------------------------
# config 读取（R9）
# ---------------------------------------------------------------------------


def _split_value(cfg: dict, key: str):
    try:
        return cfg["split"][key]
    except (KeyError, TypeError) as exc:
        raise ValueError(f"config 缺少 split.{key}（R9：数值参数必须进 config.yaml）") from exc


def _dp_weight(cfg: dict, key: str) -> float:
    try:
        return float(cfg["split"]["dp_weights"][key])
    except (KeyError, TypeError) as exc:
        raise ValueError(
            f"config 缺少 split.dp_weights.{key}（R9：数值参数必须进 config.yaml）"
        ) from exc


# ---------------------------------------------------------------------------
# 切点分级（卡片 B/C）
# ---------------------------------------------------------------------------


def is_forbidden_cut(left_text: str, right_text: str) -> bool:
    """禁止切点判定（§9.2，共享谓词）：cue 界（M5 切分/折行）与句界
    （M10 边界仲裁候选位）共用同一套规则，禁止两处各写一份。

    左侧末词 ∈ 冠词/助动词/介词/连词/否定词集合（功能词悬挂），或任一
    侧出现孤立 not，均为禁止切点。输入为单元/单词文本；首末词经去标点
    小写提取，句内标点不隐藏违规（"can," 仍判悬挂）。
    """
    left_last = _last_word(left_text)
    right_first = _first_word(right_text)
    if left_last == _NOT_WORD or right_first == _NOT_WORD:
        return True  # 否定词孤立
    return left_last in _FORBIDDEN_LEFT_WORDS


def word_cut_grade(left_punct_after: str, right_text: str) -> int:
    """§9.2 切点等级（词级输入）：1 左词句内标点后 / 2 右词为连接词 /
    3 右词为介词 / 4 兜底。

    与 _cut_level 同一语义（M10b：句界候选位分级枚举与 payload 等级
    标注共用，禁止两处各写一份）；禁止切点判定不在此函数（先经
    is_forbidden_cut 过滤，None 语义保留在 _cut_level）。
    """
    if left_punct_after in _SENTENCE_INNER_PUNCT:
        return 1
    right_first = _first_word(right_text)
    if right_first in _CONJ_WORDS:
        return 2
    if right_first in _PREP_WORDS:
        return 3
    return 4


def _cut_level(units: list[DisplayUnit], k: int) -> int | None:
    """切在 units[k] 之前的切点等级；None = 禁止切点（卡片 C，硬排除）。"""
    left_text = units[k - 1].text
    right_text = units[k].text
    if is_forbidden_cut(left_text, right_text):
        return None  # 禁止切点（共享谓词，句界与 cue 界同一套规则）
    return word_cut_grade(left_text[-1] if left_text else "", right_text)


# ---------------------------------------------------------------------------
# 折行（卡片 F）
# ---------------------------------------------------------------------------


def wrap_units(units: list[DisplayUnit], cfg: dict) -> tuple[list[str], int] | None:
    """cue 内英文折行。返回 (lines, overflow_count)；折不成 ≤ en_max_lines 行返回 None。

    1 行优先；超行宽在单元边界找折点，按切点分级（C 禁止折点排除）为主、
    两行长度均衡为辅（同等级内取 |len1 - len2| 最小，再按更小 k 破平）。
    两行各 ≤ en_max_chars_per_line；单个超宽单元所在行允许溢出并计数。
    """
    line_width = int(_split_value(cfg, "en_max_chars_per_line"))
    max_lines = int(_split_value(cfg, "en_max_lines"))
    texts = [unit.text for unit in units]
    total = " ".join(texts)
    if len(total) <= line_width:
        return [total], 0
    if max_lines < 2:
        return None

    best = None  # ((level, imbalance), k, lines, overflow)
    for k in range(1, len(units)):
        level = _cut_level(units, k)
        if level is None:
            continue  # 禁止切点（卡片 C）
        line1 = " ".join(texts[:k])
        line2 = " ".join(texts[k:])
        # 溢出仅允许"该行恰好是单个超宽单元"（卡片 F）
        ok1 = len(line1) <= line_width or (k == 1 and len(texts[0]) > line_width)
        ok2 = len(line2) <= line_width or (
            k == len(units) - 1 and len(texts[-1]) > line_width
        )
        if not (ok1 and ok2):
            continue
        overflow = (1 if len(line1) > line_width else 0) + (
            1 if len(line2) > line_width else 0
        )
        key = (level, abs(len(line1) - len(line2)))
        if best is None or key < best[0]:
            best = (key, k, [line1, line2], overflow)
    if best is None:
        return None
    return best[2], best[3]


# ---------------------------------------------------------------------------
# cue 可行性（卡片 D；CPS 见模块 docstring 的偏差说明，由 G 阶段处理）
# ---------------------------------------------------------------------------


def _evaluate_cue(
    units: list[DisplayUnit],
    *,
    is_last: bool,
    cfg: dict,
    min_words_override: int | None = None,
    max_duration_override: float | None = None,
) -> dict | None:
    """评估一个候选 cue；违反硬约束返回 None。

    min_words_override 用于 tiny_sentence 兜底（整句短于词数下限时按 ≥1 词重解），
    max_duration_override 仅由 A1 不可满足兜底用于放宽时长上限；字符/词数/
    行数等上限类硬约束在任何情况下不放宽。
    """
    max_chars = int(_split_value(cfg, "max_chars"))
    max_words = int(_split_value(cfg, "max_words"))
    min_words = int(_split_value(cfg, "min_words"))
    min_words_last = int(_split_value(cfg, "min_words_last"))
    max_duration = float(_split_value(cfg, "max_duration"))
    if max_duration_override is not None:
        max_duration = max(max_duration, float(max_duration_override))

    text = " ".join(unit.text for unit in units)
    chars = len(text)
    if chars > max_chars:
        return None
    words = count_words(text)
    if words > max_words:
        return None
    if min_words_override is not None:
        word_floor = min_words_override
    else:
        word_floor = min_words_last if is_last else min_words
    if words < word_floor:
        return None
    start = float(units[0].start)
    end = float(units[-1].end)
    duration = end - start
    if duration > max_duration:
        return None
    wrapped = wrap_units(units, cfg)
    if wrapped is None:
        return None
    lines, overflow = wrapped
    return {
        "text": text,
        "lines": lines,
        "overflow": overflow,
        "words": words,
        "chars": chars,
        "start": start,
        "end": end,
        "duration": duration,
    }


# ---------------------------------------------------------------------------
# 句内 DP（卡片 E，禁止贪心）
# ---------------------------------------------------------------------------


def _relaxed_max_duration(units: list[DisplayUnit], cfg: dict) -> float:
    """A1 放宽上限：至少覆盖任一原子单元及整句所有单元时长之和。

    仅用于彻底无解时的第二次 DP；字符/词数/行数/原子/不跨句约束不变。
    """
    base = float(_split_value(cfg, "max_duration"))
    unit_durations = [max(0.0, float(unit.end) - float(unit.start)) for unit in units]
    # 整句一条 cue 的原始时长上限；sum 对非单调时间戳也安全。
    span = max(0.0, float(units[-1].end) - float(units[0].start))
    return max(base, span, sum(unit_durations))


def segment_sentence(
    units: list[DisplayUnit],
    cfg: dict,
    *,
    diagnostics: dict | None = None,
) -> tuple[list[tuple[int, int]], bool]:
    """句内 DP 最小代价切分。返回 (ranges, relaxed)。

    ranges 为 cue 的单元索引区间 [(i, j_exclusive), ...]，j==n 的 cue 是句内末条；
    relaxed=True 表示整句词数低于下限（tiny_sentence 已标记），按 ≥1 词兜底重解。

    A1/A4：全部硬约束无解时，仅放宽 max_duration 重解一次（取总时长最小
    可行解）；仍无解时按单元强制切分并标记 emergency，绝不抛异常终止。
    diagnostics 可传入 dict 接收 duration_relaxed / emergency /
    max_duration_override 等过程信息（兼容既有两返回值调用）。
    """
    n = len(units)
    if n == 0:
        raise ValueError("segment_sentence: 空句子")
    if diagnostics is not None:
        diagnostics.update(
            duration_relaxed=False,
            emergency=False,
            max_duration_override=None,
        )
    line_width = int(_split_value(cfg, "en_max_chars_per_line"))
    penalties = [float(p) for p in _split_value(cfg, "boundary_penalties")]
    w_boundary = _dp_weight(cfg, "boundary")
    w_two_line = _dp_weight(cfg, "two_line")
    w_imbalance = _dp_weight(cfg, "imbalance")
    # levels[k] = 切在 units[k] 之前的等级；None = 禁止切点（卡片 C）
    levels: list[int | None] = [None] + [_cut_level(units, k) for k in range(1, n)]

    def solve(
        min_words_override: int | None,
        max_duration_override: float | None,
        *,
        prefer_duration: bool,
    ) -> list[tuple[int, int]] | None:
        inf = float("inf")
        dp_cost = [inf] * (n + 1)
        dp_duration = [inf] * (n + 1)
        parent = [-1] * (n + 1)
        dp_cost[0] = 0.0
        dp_duration[0] = 0.0
        for j in range(1, n + 1):
            # 升序扫描 + 严格小于：代价相同取更小 i（倾向更长末段/更少 cue）
            for i in range(j):
                if dp_cost[i] == inf:
                    continue
                if i > 0 and levels[i] is None:
                    continue  # 禁止切点：硬排除（卡片 C）
                res = _evaluate_cue(
                    units[i:j],
                    is_last=(j == n),
                    cfg=cfg,
                    min_words_override=min_words_override,
                    max_duration_override=max_duration_override,
                )
                if res is None:
                    continue  # 硬约束不可行：直接排除（卡片 D）
                boundary = 0.0 if i == 0 else penalties[levels[i] - 1] * w_boundary
                lines = res["lines"]
                if len(lines) == 1:
                    two_line_cost = 0.0
                else:
                    two_line_cost = (
                        w_two_line
                        + abs(len(lines[0]) - len(lines[1])) / line_width * w_imbalance
                    )
                cost = dp_cost[i] + boundary + two_line_cost
                total_duration = dp_duration[i] + res["duration"]
                if prefer_duration:
                    # A1：先最小化总时长，再以常规 DP 代价破平。
                    better = (
                        total_duration < dp_duration[j] - 1e-9
                        or (
                            abs(total_duration - dp_duration[j]) <= 1e-9
                            and cost < dp_cost[j] - 1e-9
                        )
                    )
                else:
                    # 保持既有行为：常规模式仍以卡片 E 代价为唯一目标，
                    # 仅维护累计时长供 A1 放宽模式使用。
                    better = cost < dp_cost[j] - 1e-9
                if better:
                    dp_cost[j] = cost
                    dp_duration[j] = total_duration
                    parent[j] = i
        if dp_cost[n] == inf:
            return None
        starts: list[int] = []
        j = n
        while j > 0:
            starts.append(parent[j])
            j = parent[j]
        starts.reverse()
        return list(zip(starts, starts[1:] + [n]))

    ranges = solve(None, None, prefer_duration=False)
    if ranges is not None:
        return ranges, False
    # 兜底：整句词数低于下限（tiny_sentence 已标记）→ 按 ≥1 词重解；
    # 上限类硬约束（字符/词数/原始时长/行数）仍然不放宽。
    ranges = solve(1, None, prefer_duration=False)
    if ranges is not None:
        return ranges, True

    # A1：仅放宽 max_duration 再解一次；取总时长最小的可行解。
    relaxed_limit = _relaxed_max_duration(units, cfg)
    ranges = solve(None, relaxed_limit, prefer_duration=True)
    relaxed_words = False
    if ranges is None:
        ranges = solve(1, relaxed_limit, prefer_duration=True)
        relaxed_words = True
    if ranges is not None:
        if diagnostics is not None:
            diagnostics["duration_relaxed"] = True
            diagnostics["max_duration_override"] = relaxed_limit
        print(
            f"警告: 句内 DP 原上限不可满足，仅放宽 max_duration 至 "
            f"{relaxed_limit:.3f}s 重解（字符/词数/行数/原子约束未放宽）"
        )
        return ranges, relaxed_words

    # A4：仍无解（例如单单元超 max_chars 或无法折行）→ 按单元强制切分，
    # 由 _make_working 紧急物化并以 metrics 暴露；绝不终止整条管线。
    if diagnostics is not None:
        diagnostics["emergency"] = True
    print(
        "警告: 句内 DP 放宽 max_duration 后仍无可行解，按单元强制切分"
        "（emergency，计入 metrics 并交给后续阶段）"
    )
    return [(i, i + 1) for i in range(n)], False


# ---------------------------------------------------------------------------
# 分组（卡片 A）
# ---------------------------------------------------------------------------


def group_by_sentence(
    units: list[DisplayUnit], annotations: list[Annotation]
) -> list[tuple[int, list[DisplayUnit]]]:
    """按 annotations 的 sentence_id 顺序分组（句 id 沿单元流非递减，M4 保证）。"""
    groups: list[tuple[int, list[DisplayUnit]]] = []
    for unit in units:
        lo, hi = unit.word_span
        if hi >= len(annotations):
            raise ValueError(
                f"DisplayUnit word_span {unit.word_span} 超出 annotations 长度 "
                f"{len(annotations)}（M4a 产物不完整）"
            )
        sid = annotations[lo].sentence_id
        if sid is None:
            raise ValueError(
                f"词 {lo} 的 sentence_id 为空（M4a 产物不完整，先跑 nlp_b）"
            )
        if groups and groups[-1][0] == sid:
            groups[-1][1].append(unit)
        else:
            groups.append((sid, [unit]))
    return groups


# ---------------------------------------------------------------------------
# 时长规整（卡片 G / §9.4）
# ---------------------------------------------------------------------------


def _merge_pair(a: dict, b: dict, is_last: bool, cfg: dict) -> dict | None:
    """合并两个同句相邻 cue 并重新折行；硬约束不可行返回 None。"""
    units = a["units"] + b["units"]
    res = _evaluate_cue(units, is_last=is_last, cfg=cfg)
    if res is None:
        return None
    return {
        "sentence_id": a["sentence_id"],
        "units": units,
        "start": a["start"],  # 单元时间单调，a.start 即 min
        "end": b["end"],  # 单元时间单调，b.end 即 max
        "word_span": (a["word_span"][0], b["word_span"][1]),
        "en_lines": res["lines"],
        "overflow": res["overflow"],
    }


def _try_merge_degenerate(
    cues: list[dict], i: int, cfg: dict, counters: dict
) -> int | None:
    """把 cues[i]（全零时长）并入相邻 cue（同句优先，先右后左）。

    同句不可行时按 R7 退化例外并入时间相邻的异句 cue，并计入
    ``zero_duration_forced_merge``；成功返回合并结果的新位置。
    最终仍不可行返回 None（调用方保留并警告）。
    """
    cue = cues[i]
    sid = cue["sentence_id"]
    if i + 1 < len(cues) and cues[i + 1]["sentence_id"] == sid:
        is_last = i + 2 >= len(cues) or cues[i + 2]["sentence_id"] != sid
        merged = _merge_pair(cue, cues[i + 1], is_last, cfg)
        if merged is not None:
            cues[i:i + 2] = [merged]
            counters["zero_duration_merged"] += 1
            return i
    if i > 0 and cues[i - 1]["sentence_id"] == sid:
        is_last = i + 1 >= len(cues) or cues[i + 1]["sentence_id"] != sid
        merged = _merge_pair(cues[i - 1], cue, is_last, cfg)
        if merged is not None:
            cues[i - 1:i + 1] = [merged]
            counters["zero_duration_merged"] += 1
            return i - 1

    # A5 强制兜底：同句无可行邻居时，跨句并入时间相邻 cue。该 cue 会
    # 产生跨句 word_span，由 metrics.cross_sentence_cues 作为 R7 退化
    # 例外暴露；禁止留下 0 秒字幕。
    if i + 1 < len(cues) and cues[i + 1]["sentence_id"] != sid:
        merged = _merge_pair(cue, cues[i + 1], False, cfg)
        if merged is not None:
            cues[i:i + 2] = [merged]
            counters["zero_duration_merged"] += 1
            counters["zero_duration_forced_merge"] += 1
            print(
                "警告: 全零时长 cue 无同句可行邻居，跨句并入右侧 cue"
                f"（R7 退化例外）: 句{sid} {cue['en_lines']!r}"
            )
            return i
    if i > 0 and cues[i - 1]["sentence_id"] != sid:
        merged = _merge_pair(cues[i - 1], cue, False, cfg)
        if merged is not None:
            cues[i - 1:i + 1] = [merged]
            counters["zero_duration_merged"] += 1
            counters["zero_duration_forced_merge"] += 1
            print(
                "警告: 全零时长 cue 无同句可行邻居，跨句并入左侧 cue"
                f"（R7 退化例外）: 句{sid} {cue['en_lines']!r}"
            )
            return i - 1
    return None


def regularize(cues: list[dict], cfg: dict) -> tuple[list[dict], dict]:
    """时长规整（卡片 G / §9.4）。输入/输出为工作 cue dict 列表（见 _make_working）。

    返回 (规整后的 cues, 过程计数 counters)。
    """
    min_duration = float(_split_value(cfg, "min_duration"))
    max_duration = float(_split_value(cfg, "max_duration"))
    min_gap = float(_split_value(cfg, "min_gap"))
    tail_pad = float(_split_value(cfg, "tail_pad"))
    en_cps_max = float(_split_value(cfg, "en_cps_max"))
    counters = {
        "zero_duration_merged": 0,
        "zero_duration_forced_merge": 0,
        "short_duration_cues": 0,
        "duration_clamped_cues": 0,
        "cps_over_cues": 0,
    }

    cues = [dict(cue) for cue in cues]  # 浅拷贝；units 列表只读共享

    # ---- (2) 全零时长 cue：并入相邻同句 cue（先右后左）；不可行保留 + 警告 ----
    i = 0
    while i < len(cues):
        cue = cues[i]
        if cue["end"] > cue["start"]:
            i += 1
            continue
        new_pos = _try_merge_degenerate(cues, i, cfg, counters)
        if new_pos is not None:
            i = new_pos  # 合并结果在新位置，重新检查（可能仍短，交给 (3)）
            continue
        print(
            f"警告: 全零时长 cue 无法同句合并，保留待时长规整处理: "
            f"句{cue['sentence_id']} {cue['en_lines']!r}"
        )
        i += 1

    # ---- (3) 时长 < min_duration：向后延展；仍不足与右邻同句 cue 循环合并 ----
    i = 0
    while i < len(cues):
        cue = cues[i]
        if cue["end"] - cue["start"] >= min_duration:
            i += 1
            continue
        cap = (
            cues[i + 1]["start"] - min_gap if i + 1 < len(cues) else float("inf")
        )
        limit = min(cap, cue["start"] + max_duration)
        cue["end"] = max(cue["end"], min(cue["start"] + min_duration, limit))
        if cue["end"] - cue["start"] >= min_duration:
            i += 1
            continue
        merged = False
        while (
            i + 1 < len(cues) and cues[i + 1]["sentence_id"] == cue["sentence_id"]
        ):
            sid = cue["sentence_id"]
            is_last = i + 2 >= len(cues) or cues[i + 2]["sentence_id"] != sid
            merged_cue = _merge_pair(cue, cues[i + 1], is_last, cfg)
            if merged_cue is None:
                break
            cues[i:i + 2] = [merged_cue]
            cue = merged_cue
            if cue["end"] - cue["start"] >= min_duration:
                merged = True
                break
        if merged:
            i += 1
        else:
            counters["short_duration_cues"] += 1
            print(
                f"警告: cue 时长 {cue['end'] - cue['start']:.3f}s < min_duration "
                f"且无法同句合并，保留: 句{cue['sentence_id']} {cue['en_lines']!r}"
            )
            i += 1

    # ---- (4) 时长 > max_duration：终点上限收敛（A2；保持单调不重叠）----
    # 先收敛再做 CPS 复核，使被收敛的超长 cue 仍能被 CPS 阶段检出。
    for i, cue in enumerate(cues):
        duration = cue["end"] - cue["start"]
        if duration <= max_duration + 1e-9:
            continue
        cap = (
            cues[i + 1]["start"] - min_gap if i + 1 < len(cues) else float("inf")
        )
        target = min(cue["start"] + max_duration, cap)
        if target < cue["start"] + min_duration:
            # 下一 cue 过近时优先保持不重叠；不足 min_duration 由短时长指标暴露。
            target = max(cue["start"], cap)
        cue["end"] = target
        counters["duration_clamped_cues"] += 1
        print(
            f"警告: cue 时长 {duration:.3f}s > max_duration，终点收敛至 "
            f"{cue['end'] - cue['start']:.3f}s: 句{cue['sentence_id']} {cue['en_lines']!r}"
        )

    # ---- (5) CPS > en_cps_max：终点向后延展至 chars/en_cps_max（静音延展，R8）----
    # 浮点容差：chars / (chars / en_cps_max) 可能得到 15.000000000000002
    cps_epsilon = 1e-9
    for i, cue in enumerate(cues):
        text = " ".join(cue["en_lines"])
        chars = len(text)
        duration = cue["end"] - cue["start"]
        if duration <= 0 or chars / duration <= en_cps_max + cps_epsilon:
            continue
        needed_end = cue["start"] + chars / en_cps_max
        cap = (
            cues[i + 1]["start"] - min_gap if i + 1 < len(cues) else float("inf")
        )
        limit = min(cap, cue["start"] + max_duration)
        cue["end"] = max(cue["end"], min(needed_end, limit))
        new_duration = cue["end"] - cue["start"]
        if new_duration > 0 and chars / new_duration > en_cps_max + cps_epsilon:
            counters["cps_over_cues"] += 1
            print(
                f"警告: cue CPS {chars / (cue['end'] - cue['start']):.2f} > "
                f"en_cps_max 且无可延展空间，保留: 句{cue['sentence_id']} {cue['en_lines']!r}"
            )

    # ---- (7) 尾部静音延展 tail_pad：不越过下一 cue start − min_gap，仍 ≤ max_duration ----
    # 先做尾部延展，再做 (6) 上限复核：延展封顶值为二进制的
    # start + max_duration，可能比 max_duration 多 1 ULP；若复核放在延展前
    # 会漏掉这一状态（lecture21 cue 2 即此路径）。
    for i, cue in enumerate(cues):
        cap = (
            cues[i + 1]["start"] - min_gap if i + 1 < len(cues) else float("inf")
        )
        limit = min(cap, cue["start"] + max_duration)
        cue["end"] = max(cue["end"], min(cue["end"] + tail_pad, limit))

    # ---- (6) 时长 > max_duration 复核：放在 tail_pad 之后；ULP 容差与
    # 上限收敛/指标复核同式（1e-9），避免 6.000000000000001 被当超长 ----
    for cue in cues:
        if cue["end"] - cue["start"] > max_duration + 1e-9:
            print(
                f"警告: cue 时长 {cue['end'] - cue['start']:.3f}s > max_duration"
                f"（异常数据，计入超长指标）: 句{cue['sentence_id']} {cue['en_lines']!r}"
            )

    counters["wrap_overflow_count"] = sum(cue["overflow"] for cue in cues)
    return cues, counters


def _make_working(
    sid: int,
    slice_units: list[DisplayUnit],
    *,
    is_last: bool,
    relaxed: bool,
    cfg: dict,
    max_duration_override: float | None = None,
) -> dict:
    """把 DP 的一个 cue 区间物化为工作 dict（regularize 的输入/输出表示）。

    A4：DP 正常产出的 cue 应满足全部硬约束；若仍不可行（例如单个超宽
    原子单元），降级为单行紧急 cue 并标记 emergency，禁止抛异常终止。
    """
    res = _evaluate_cue(
        slice_units,
        is_last=is_last,
        cfg=cfg,
        min_words_override=1 if relaxed else None,
        max_duration_override=max_duration_override,
    )
    if res is None:
        text = " ".join(unit.text for unit in slice_units)
        wrapped = wrap_units(slice_units, cfg)
        if wrapped is None:
            line_width = int(_split_value(cfg, "en_max_chars_per_line"))
            lines = [text]
            overflow = 1 if len(text) > line_width else 0
        else:
            lines, overflow = wrapped
        print(
            f"警告: cue 无法满足硬约束，紧急物化为单行 cue（计入 emergency）: "
            f"句{sid} {lines!r}"
        )
        return {
            "sentence_id": sid,
            "units": list(slice_units),
            "start": float(slice_units[0].start),
            "end": float(slice_units[-1].end),
            "word_span": (slice_units[0].word_span[0], slice_units[-1].word_span[1]),
            "en_lines": lines,
            "overflow": overflow,
            "emergency": True,
        }
    return {
        "sentence_id": sid,
        "units": list(slice_units),
        "start": res["start"],
        "end": res["end"],
        "word_span": (slice_units[0].word_span[0], slice_units[-1].word_span[1]),
        "en_lines": res["lines"],
        "overflow": res["overflow"],
        "emergency": False,
    }


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def process_video(
    video: str,
    force: bool = False,
    *,
    alignment_dir=None,
    refine_dir=None,
    subtitle_dir=None,
) -> dict:
    """处理一个视频：分组 -> 句内 DP -> 折行 -> 时长规整 -> cues/en.srt/metrics。

    alignment_dir / refine_dir / subtitle_dir 缺省用模块常量（测试注入临时目录用）。
    断点续跑（卡片 I）：cues.json 已存在且未 --force 时跳过，返回 {}。
    """
    base_refine = refine_dir if refine_dir is not None else REFINE_DIR
    base_subtitle = subtitle_dir if subtitle_dir is not None else SUBTITLE_DIR
    video_refine_dir = base_refine / video
    cues_path = video_refine_dir / "cues.json"
    metrics_path = video_refine_dir / "metrics.json"
    srt_path = base_subtitle / f"{video}.en.srt"

    if not force and cues_path.exists():
        print(f"跳过（cues.json 已存在，--force 可强制重算）: {cues_path}")
        return {}

    started = time.perf_counter()
    cfg = load_config()
    units = render_units(video, alignment_dir=alignment_dir, refine_dir=refine_dir)

    annotations_path = video_refine_dir / "annotations.json"
    with annotations_path.open("r", encoding="utf-8") as f:
        annotations = [Annotation.from_dict(item) for item in json.load(f)]

    groups = group_by_sentence(units, annotations)

    fallback_total = 0
    fallback_level4 = 0
    duration_relaxed_sentences = 0
    emergency_sentences = 0
    emergency_cues = 0
    working: list[dict] = []
    for sid, sent_units in groups:
        diagnostics: dict = {}
        ranges, relaxed = segment_sentence(sent_units, cfg, diagnostics=diagnostics)
        if diagnostics.get("duration_relaxed"):
            duration_relaxed_sentences += 1
        if diagnostics.get("emergency"):
            emergency_sentences += 1
        if relaxed:
            print(
                f"警告: 句 {sid} 词数低于 split.min_words_last，"
                f"按 ≥1 词兜底切分（tiny_sentence 交 LLM 仲裁）"
            )
        for pos, (i, j) in enumerate(ranges):
            if pos > 0:
                fallback_total += 1
                if _cut_level(sent_units, i) == 4:
                    fallback_level4 += 1
            made = _make_working(
                sid,
                sent_units[i:j],
                is_last=(j == len(sent_units)),
                relaxed=relaxed,
                cfg=cfg,
                max_duration_override=diagnostics.get("max_duration_override"),
            )
            if diagnostics.get("emergency") or made.get("emergency"):
                emergency_cues += 1
            working.append(made)

    cues, counters = regularize(working, cfg)
    counters["duration_relaxed_sentences"] = duration_relaxed_sentences
    counters["emergency_sentences"] = emergency_sentences
    counters["emergency_cues"] = emergency_cues
    counters["fallback_cut_ratio"] = (
        fallback_level4 / fallback_total if fallback_total else 0.0
    )

    cue_objects: list[Cue] = []
    for cue_id, cue in enumerate(cues):
        obj = Cue(
            cue_id=cue_id,
            sentence_id=cue["sentence_id"],
            word_span=cue["word_span"],
            start=cue["start"],
            end=cue["end"],
            en_lines=list(cue["en_lines"]),
            zh_lines=[],
        )
        obj.validate()
        cue_objects.append(obj)

    metrics = compute_metrics(
        cue_objects,
        units,
        word_sentences=[a.sentence_id for a in annotations],
        sentence_total=len(groups),
        counters=counters,
        config=cfg,
    )

    metrics["run_id"] = time.strftime("%Y%m%dT%H%M%S", time.localtime())
    metrics["elapsed_seconds"] = round(time.perf_counter() - started, 3)

    video_refine_dir.mkdir(parents=True, exist_ok=True)
    with cues_path.open("w", encoding="utf-8") as f:
        json.dump([obj.to_dict() for obj in cue_objects], f, ensure_ascii=False, indent=2)
    write_en_srt(cue_objects, srt_path)
    write_metrics(metrics, metrics_path)
    print_metrics(metrics)

    return {
        "cue_total": metrics["cue_total"],
        "sentence_total": metrics["sentence_total"],
        "cues_path": cues_path,
        "srt_path": srt_path,
        "metrics_path": metrics_path,
        "metrics": metrics,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="M5: 句内 DP 切分 + 英文折行 + 时长规整 -> en.srt"
    )
    parser.add_argument("--video", required=True, help="视频名（refine/<video>/ 目录名）")
    parser.add_argument("--force", action="store_true", help="忽略断点续跑，强制重建")
    args = parser.parse_args()
    summary = process_video(args.video, force=args.force)
    if summary:
        print(
            f"完成: cue 总数 {summary['cue_total']}"
            f"（句子总数 {summary['sentence_total']}）"
        )


if __name__ == "__main__":
    main()
