"""切分质量指标（M5）：计算 / 打印 / 落盘。

纯标准库；只依赖 schema / config，不 import split（split 单向 import 本模块，
避免循环依赖）。英文词数口径与 inference.generate_srt_files 一致
（本地实现，禁止 import inference）。

指标口径（M5 卡片"指标"清单）：
- 超长条数：字符 > max_chars / 词数 > max_words / 时长 > max_duration /
  行数 > en_max_lines（A2 终点收敛后正常必须为 0）。
- A3 原始事实：over_duration_units = 原始显示单元时长 > max_duration 的数量；
  max_unit_duration = 最大原始单元时长。不可拆原子单元超时长时不抛异常，
  由 A1/A4 兜底并以该指标暴露。
- CPS 单列分布（max/mean）与 cps_over_cues 计数：原始词时间紧凑（实测 48/70 句
  整句原始 CPS > 15），CPS 达标依赖 §9.4 静音延展（R8 唯一允许），部分密集
  语音片段无可延展空间时保留并计数，不中断（R12）。
"""

import json
import re
from pathlib import Path

from pipeline.config import load_config
from pipeline.schema import Cue, DisplayUnit

_WORD_RE = re.compile(r"[a-z0-9]+(?:'[a-z0-9]+)*")


def count_words(text: str) -> int:
    """英文词数（regex 口径，缩写算一个词）。"""
    return len(_WORD_RE.findall(text.lower()))


def _split_value(cfg: dict, key: str):
    try:
        return cfg["split"][key]
    except (KeyError, TypeError) as exc:
        raise ValueError(f"config 缺少 split.{key}（R9：数值参数必须进 config.yaml）") from exc


def compute_metrics(
    cues: list[Cue],
    units: list[DisplayUnit],
    *,
    word_sentences: list[int | None],
    sentence_total: int,
    counters: dict | None = None,
    config: dict | None = None,
) -> dict:
    """从最终 cue 序列计算指标 dict。

    counters 由 split 传入过程计数：fallback_cut_ratio / short_duration_cues /
    wrap_overflow_count / zero_duration_merged / zero_duration_forced_merge /
    cps_over_cues。
    跨句 / 原子 / 覆盖 / 超长 / 孤儿 / 行数 / 时长 / CPS 在本模块独立复核。
    """
    cfg = config if config is not None else load_config()
    counters = dict(counters or {})
    max_chars = int(_split_value(cfg, "max_chars"))
    max_words = int(_split_value(cfg, "max_words"))
    min_words = int(_split_value(cfg, "min_words"))
    min_words_last = int(_split_value(cfg, "min_words_last"))
    max_duration = float(_split_value(cfg, "max_duration"))
    en_max_lines = int(_split_value(cfg, "en_max_lines"))
    max_fallback_cut_ratio = float(_split_value(cfg, "max_fallback_cut_ratio"))

    one_line = 0
    two_line = 0
    orphans = 0
    overlong = 0
    durations: list[float] = []
    cps_values: list[float] = []

    for index, cue in enumerate(cues):
        text = " ".join(cue.en_lines)
        words = count_words(text)
        chars = len(text)
        duration = cue.end - cue.start
        durations.append(duration)
        line_count = len(cue.en_lines)
        if line_count == 1:
            one_line += 1
        elif line_count == 2:
            two_line += 1
        is_last_of_sentence = (
            index + 1 >= len(cues) or cues[index + 1].sentence_id != cue.sentence_id
        )
        word_floor = min_words_last if is_last_of_sentence else min_words
        if words < word_floor:
            orphans += 1
        if duration > 0:
            cps_values.append(chars / duration)
        if (
            chars > max_chars
            or words > max_words
            or duration > max_duration + 1e-9
            or line_count > en_max_lines
        ):
            overlong += 1

    # 跨句复核：cue 的 word_span 覆盖的所有非空 sentence_id 必须唯一（R7）
    cross_sentence = 0
    for cue in cues:
        sids = {
            word_sentences[k]
            for k in range(cue.word_span[0], cue.word_span[1] + 1)
            if word_sentences[k] is not None
        }
        if len(sids) > 1:
            cross_sentence += 1

    # 单元覆盖 + 原子不被拆（R7）
    covered = 0
    atomic_split = 0
    for unit in units:
        lo, hi = unit.word_span
        holder = next(
            (cue for cue in cues if cue.word_span[0] <= lo and hi <= cue.word_span[1]),
            None,
        )
        if holder is not None:
            covered += 1
        elif unit.atomic:
            atomic_split += 1

    fallback_ratio = float(counters.get("fallback_cut_ratio", 0.0))
    duration_min = min(durations) if durations else 0.0
    duration_max = max(durations) if durations else 0.0
    duration_mean = sum(durations) / len(durations) if durations else 0.0
    cps_max = max(cps_values) if cps_values else 0.0
    cps_mean = sum(cps_values) / len(cps_values) if cps_values else 0.0
    # A3：超时长事实按“原始显示单元”统计，不受 A2 cue 终点收敛影响。
    unit_durations = [
        max(0.0, float(unit.end) - float(unit.start)) for unit in units
    ]
    over_duration_units = sum(1 for duration in unit_durations if duration > max_duration)
    max_unit_duration = max(unit_durations) if unit_durations else 0.0

    return {
        "cue_total": len(cues),
        "sentence_total": sentence_total,
        "fallback_cut_ratio": round(fallback_ratio, 4),
        "fallback_cut_ratio_ok": fallback_ratio < max_fallback_cut_ratio,
        "overlong_cues": overlong,
        "over_duration_units": over_duration_units,
        "max_unit_duration": round(max_unit_duration, 3),
        "cross_sentence_cues": cross_sentence,
        "atomic_split_count": atomic_split,
        "one_line_cues": one_line,
        "two_line_cues": two_line,
        "orphan_word_cues": orphans,
        "duration_mean": round(duration_mean, 3),
        "duration_min": round(duration_min, 3),
        "duration_max": round(duration_max, 3),
        "cps_max": round(cps_max, 2),
        "cps_mean": round(cps_mean, 2),
        "cps_over_cues": int(counters.get("cps_over_cues", 0)),
        "unit_coverage": covered,
        "unit_total": len(units),
        "coverage_ok": covered == len(units),
        "short_duration_cues": int(counters.get("short_duration_cues", 0)),
        "duration_clamped_cues": int(counters.get("duration_clamped_cues", 0)),
        "duration_relaxed_sentences": int(
            counters.get("duration_relaxed_sentences", 0)
        ),
        "emergency_sentences": int(counters.get("emergency_sentences", 0)),
        "emergency_cues": int(counters.get("emergency_cues", 0)),
        "wrap_overflow_count": int(counters.get("wrap_overflow_count", 0)),
        "zero_duration_merged": int(counters.get("zero_duration_merged", 0)),
        "zero_duration_forced_merge": int(
            counters.get("zero_duration_forced_merge", 0)),
    }


def print_metrics(metrics: dict) -> None:
    """打印指标摘要；硬指标不达标时打印醒目提示（R12：只警告不中断）。"""
    print("\n========== 切分指标 ==========")
    checks = [
        (
            metrics["fallback_cut_ratio_ok"],
            f"兜底切分占比 {metrics['fallback_cut_ratio']:.2%}（须低于上限）",
        ),
        (metrics["overlong_cues"] == 0, f"超长条数 = {metrics['overlong_cues']}（须为 0）"),
        (
            metrics["cross_sentence_cues"] == 0,
            f"跨句 cue 数 = {metrics['cross_sentence_cues']}（须为 0）",
        ),
        (
            metrics["atomic_split_count"] == 0,
            f"原子被拆数 = {metrics['atomic_split_count']}（须为 0）",
        ),
        (
            metrics["coverage_ok"],
            f"显示单元覆盖 = {metrics['unit_coverage']}/{metrics['unit_total']}（须全覆盖）",
        ),
    ]
    for ok, label in checks:
        print(f"  {'[达标]' if ok else '[不达标]'} {label}")
    print(
        f"  cue 总数 = {metrics['cue_total']}，句子总数 = {metrics['sentence_total']}，"
        f"单行 = {metrics['one_line_cues']}，双行 = {metrics['two_line_cues']}，"
        f"孤儿词 cue = {metrics['orphan_word_cues']}"
    )
    print(
        f"  时长 mean={metrics['duration_mean']:.3f}s "
        f"min={metrics['duration_min']:.3f}s max={metrics['duration_max']:.3f}s"
    )
    print(
        f"  原始单元超时长 = {metrics['over_duration_units']}，"
        f"最大单元时长 = {metrics['max_unit_duration']:.3f}s"
        f"（原始事实，不影响 cue 硬指标）"
    )
    print(f"  英文 CPS max={metrics['cps_max']} mean={metrics['cps_mean']} "
          f"超限条数={metrics['cps_over_cues']}")
    print(
        f"  短时长未达标 = {metrics['short_duration_cues']}，"
        f"时长上限收敛 = {metrics['duration_clamped_cues']}，"
        f"折行溢出 = {metrics['wrap_overflow_count']}，"
        f"全零时长并入 = {metrics['zero_duration_merged']}"
        f"（跨句强制 = {metrics['zero_duration_forced_merge']}）"
    )
    print(
        f"  时长放宽句 = {metrics['duration_relaxed_sentences']}，"
        f"紧急句 = {metrics['emergency_sentences']}，"
        f"紧急 cue = {metrics['emergency_cues']}"
    )
    failed = [label for ok, label in checks if not ok]
    if failed:
        print("警告: 硬指标不达标 -> " + "；".join(failed))


def write_metrics(metrics: dict, path: Path) -> None:
    """metrics.json 落盘（UTF-8，JSON 友好）。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(metrics, f, ensure_ascii=False, indent=2)
    print(f"metrics.json 保存完成: {path}")
