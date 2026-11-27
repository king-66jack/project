"""M5 切分/折行/时长规整行为测试（卡片"单测覆盖"清单）。

全部离线：DisplayUnit 直接构造（无 GPU/Ollama/网络/真实视频依赖）；
数值参数一律来自 config.yaml（R9），config 驱动用例通过覆盖 split.* 键验证。
"""

import json
from pathlib import Path

import pytest

from pipeline import split
from pipeline.config import load_config
from pipeline.metrics import compute_metrics, count_words
from pipeline.schema import Annotation, Cue, DisplayUnit
from pipeline.srt import format_timestamp, write_en_srt

CFG = load_config()


# ---------------------------------------------------------------------------
# 构造辅助
# ---------------------------------------------------------------------------


def make_units(texts, times=None, word_spans=None, atomic_flags=None):
    """构造 DisplayUnit 列表；times 缺省 (k*0.5, k*0.5+0.4)（句内 DP 可行的时间轴）。"""
    units = []
    for k, text in enumerate(texts):
        start, end = times[k] if times is not None else (k * 0.5, k * 0.5 + 0.4)
        word_span = word_spans[k] if word_spans is not None else (k, k)
        atomic = atomic_flags[k] if atomic_flags is not None else False
        units.append(
            DisplayUnit(
                text=text,
                start=float(start),
                end=float(end),
                word_span=word_span,
                atomic=atomic,
            )
        )
    return units


def cue_dict(sid, texts, times, lines=None):
    """构造 regularize 的工作 cue dict（与 _make_working 输出同构）。"""
    units = make_units(texts, times=times)
    return {
        "sentence_id": sid,
        "units": units,
        "start": units[0].start,
        "end": units[-1].end,
        "word_span": (units[0].word_span[0], units[-1].word_span[1]),
        "en_lines": lines if lines is not None else [" ".join(texts)],
        "overflow": 0,
    }


def cfg_with(**overrides):
    """基于真实 config 覆盖 split.* 键（R9：断言行为由 config 驱动）。"""
    cfg = load_config()
    section = dict(cfg["split"])
    weights = dict(section.get("dp_weights") or {})
    for key, value in overrides.items():
        if key.startswith("dp_"):
            weights[key[3:]] = value
        else:
            section[key] = value
    section["dp_weights"] = weights
    return {"split": section}


def greedy_ranges(units, cfg):
    """测试参照贪心：一到达词数下限就在最靠前的允许切点立即切（卡片 E 禁止）。"""
    n = len(units)
    min_words = cfg["split"]["min_words"]
    min_words_last = cfg["split"]["min_words_last"]
    cuts = []
    start = 0
    for k in range(1, n):
        if split._cut_level(units, k) is None:
            continue
        cur = count_words(" ".join(u.text for u in units[start:k]))
        rest = count_words(" ".join(u.text for u in units[k:]))
        if cur >= min_words and rest >= min_words_last:
            cuts.append(k)
            start = k
    ranges = []
    prev = 0
    for k in cuts + [n]:
        ranges.append((prev, k))
        prev = k
    return ranges


def total_cost(ranges, units, cfg):
    """按卡片 E 公式重算切分总代价（比较 DP 与贪心）。"""
    line_width = cfg["split"]["en_max_chars_per_line"]
    penalties = cfg["split"]["boundary_penalties"]
    weights = cfg["split"]["dp_weights"]
    total = 0.0
    for pos, (i, j) in enumerate(ranges):
        if pos > 0:
            level = split._cut_level(units, i)
            total += penalties[level - 1] * weights["boundary"]
        lines, _overflow = split.wrap_units(units[i:j], cfg)
        if len(lines) == 2:
            total += weights["two_line"]
            total += (
                abs(len(lines[0]) - len(lines[1])) / line_width * weights["imbalance"]
            )
    return total


# ---------------------------------------------------------------------------
# srt.py
# ---------------------------------------------------------------------------


def test_format_timestamp():
    assert format_timestamp(0) == "00:00:00,000"
    assert format_timestamp(59.999) == "00:00:59,999"
    assert format_timestamp(60.0) == "00:01:00,000"
    assert format_timestamp(3661.5) == "01:01:01,500"
    assert format_timestamp(-1.0) == "00:00:00,000"


def test_write_en_srt(tmp_path):
    cue = Cue(
        cue_id=0, sentence_id=0, word_span=(0, 2), start=0.0, end=1.5,
        en_lines=["Hello there", "friends"], zh_lines=[],
    )
    path = tmp_path / "sub" / "out.en.srt"
    write_en_srt([cue], path)
    content = path.read_text(encoding="utf-8")
    assert content == "1\n00:00:00,000 --> 00:00:01,500\nHello there\nfriends\n\n"


# ---------------------------------------------------------------------------
# 切点分级（卡片 B/C）
# ---------------------------------------------------------------------------


def test_cut_levels_and_forbidden():
    units = make_units(
        ["He", "saw", "the", "result,", "and", "in", "the", "end,", "not", "the", "cause."]
    )
    # k = 切在 units[k] 之前
    assert split._cut_level(units, 1) == 4  # He|saw：无特征 -> 兜底
    assert split._cut_level(units, 2) == 4  # saw|the
    assert split._cut_level(units, 3) is None  # the|result：左 the 功能词禁止
    assert split._cut_level(units, 4) == 1  # result,|and：左单元句内标点结尾
    assert split._cut_level(units, 5) is None  # and|in：左 and 功能词禁止
    assert split._cut_level(units, 6) is None  # in|the：左 in 功能词禁止
    assert split._cut_level(units, 7) is None  # the|end：左 the 禁止

    units4 = make_units(["Come", "in", "the", "morning."])
    assert split._cut_level(units4, 1) == 3  # Come|in：右 in 介词
    assert split._cut_level(units4, 2) is None  # in|the：左 in 禁止
    assert split._cut_level(units, 8) is None  # end,|not：右 not 否定词孤立（优先于 1 级）
    assert split._cut_level(units, 9) is None  # not|the：左 not
    assert split._cut_level(units, 10) is None  # the|cause：左 the

    units2 = make_units(["Go", "back", "because", "it", "failed."])
    assert split._cut_level(units2, 2) == 2  # back|because：右 because 连词
    assert split._cut_level(units2, 1) == 4  # Go|back

    units3 = make_units(["it", "is,", "gone."])
    assert split._cut_level(units3, 1) == 4  # it|is,
    assert split._cut_level(units3, 2) is None  # is,|gone：左末词 is 功能词（标点不豁免）


def test_is_forbidden_cut_shared_predicate():
    """M10 修正 B1：禁止切点共享谓词（cue 界与句界同一套规则）。

    覆盖 M10 抽检实证的两种违规形态：助动词后（"can can | take"）与
    介词/功能词后（"as high as | fifteen"）；以及冠词/否定词孤立与
    标点不豁免。谓词输入为切点两侧单元/单词文本。
    """
    assert split.is_forbidden_cut("can", "take")           # 助动词悬挂
    assert split.is_forbidden_cut("can,", "take")          # 标点不隐藏违规
    assert split.is_forbidden_cut("as high as", "fifteen packets")
    assert split.is_forbidden_cut("the", "network")        # 冠词悬挂
    assert split.is_forbidden_cut("of", "packets")         # 介词悬挂
    assert split.is_forbidden_cut("and", "it")             # 连词悬挂
    assert split.is_forbidden_cut("not", "the cause")      # 左孤立 not
    assert split.is_forbidden_cut("end", "not")            # 右孤立 not
    assert split.is_forbidden_cut("end, not", "the cause")  # 左末词 not
    assert not split.is_forbidden_cut("packets", "drop")   # 实词边界合法
    assert not split.is_forbidden_cut("network.", "Next we")  # 标点剥净
    assert not split.is_forbidden_cut("", "")              # 空文本不误判


def test_segmentation_avoids_forbidden_cuts():
    units = make_units(["the", "network", "is", "down", "again,", "so", "we", "wait."])
    cfg = cfg_with(max_words=4)  # 迫使切分
    ranges, relaxed = split.segment_sentence(units, cfg)
    assert relaxed is False
    assert ranges == [(0, 4), (4, 8)]  # 4+4 词；切点 3 为禁止切点且 (3,5) 词数超限
    for i, _j in ranges[1:]:
        assert split._cut_level(units, i) is not None  # 绝不落在禁止切点上


def test_segmentation_prefers_lowest_level_cut():
    units = make_units(["the", "network", "is", "down", "again,", "so", "we", "wait."])
    cfg = cfg_with(max_words=5)  # 迫使切分，且 (5,3) 可行
    ranges, _relaxed = split.segment_sentence(units, cfg)
    assert ranges == [(0, 5), (5, 8)]  # 1 级切点（again,|so）代价 0，优于 4 级


# ---------------------------------------------------------------------------
# 句内 DP（卡片 E，禁止贪心）
# ---------------------------------------------------------------------------


def test_dp_beats_greedy():
    texts = [f"w{k:02d}" for k in range(20)]
    texts[10] = "w10,"  # 制造唯一 1 级切点（左单元逗号结尾）
    units = make_units(texts)
    ranges, relaxed = split.segment_sentence(units, CFG)
    assert relaxed is False
    assert ranges == [(0, 11), (11, 20)]  # DP 抓住唯一 1 级切点
    dp_cost = total_cost(ranges, units, CFG)
    greedy = greedy_ranges(units, CFG)
    greedy_cost = total_cost(greedy, units, CFG)
    assert dp_cost < greedy_cost  # 贪心在最早允许处连切 6 刀（全 4 级）


def test_atomic_unit_not_split():
    units = make_units(
        ["Send", "one", "MTU", "packet", "now,"],
        word_spans=[(0, 0), (1, 1), (2, 3), (4, 4), (5, 5)],
        atomic_flags=[False, False, True, False, False],
    )
    cfg = cfg_with(max_words=3)  # 迫使切分
    ranges, relaxed = split.segment_sentence(units, cfg)
    assert relaxed is False
    holders = [(i, j) for (i, j) in ranges if i <= 2 < j]  # 原子单元索引 2
    assert len(holders) == 1  # 完整落在单个 cue 内（R7）


def test_word_floor_and_last_cue_exemption():
    units = make_units(["aa", "bb", "cc", "dd", "ee"])
    cfg = cfg_with(max_words=3)
    ranges, relaxed = split.segment_sentence(units, cfg)
    assert ranges == [(0, 3), (3, 5)]  # 句内末条 2 词 >= min_words_last
    assert relaxed is False


def test_tiny_sentence_relaxed():
    units = make_units(["Okay."])
    ranges, relaxed = split.segment_sentence(units, CFG)
    assert ranges == [(0, 1)]
    assert relaxed is True  # 整句 1 词 < min_words_last，按 >=1 词兜底


def test_infeasible_sentence_emergency_fallback():
    """A4：上限类硬约束彻底无解也不抛异常，按单元强制切分并标记 emergency。"""
    units = make_units(["ok", "x" * 90, "tail"])  # 90 字符单元超 max_chars
    diagnostics: dict = {}
    ranges, relaxed = split.segment_sentence(
        units, CFG, diagnostics=diagnostics)
    assert ranges == [(0, 1), (1, 2), (2, 3)]
    assert relaxed is False
    assert diagnostics["emergency"] is True
    assert diagnostics["duration_relaxed"] is False


def test_duration_relaxed_single_unit_10s():
    """A1/A5：单单元 10s 句仅放宽 max_duration 重解，不抛异常。"""
    units = make_units(
        ["This is a long single unit."],
        times=[(0.0, 10.0)],
    )
    diagnostics: dict = {}
    ranges, relaxed = split.segment_sentence(
        units, CFG, diagnostics=diagnostics)
    assert ranges == [(0, 1)]
    assert relaxed is False
    assert diagnostics["duration_relaxed"] is True
    assert diagnostics["emergency"] is False
    assert diagnostics["max_duration_override"] == pytest.approx(10.0)


def test_duration_relaxed_20_units_with_13s_atomic():
    """A5：20 单元句含 13.28s 原子单元时仅放宽 max_duration 重解，
    不抛异常且原子单元仍只属于一个 cue。"""
    texts = [f"w{k:02d}" for k in range(20)]
    texts[10] = "atom,"
    times = []
    cursor = 0.0
    for k in range(20):
        duration = 13.28 if k == 10 else 0.4
        times.append((cursor, cursor + duration))
        cursor += duration + 0.05
    atomic_flags = [False] * 20
    atomic_flags[10] = True
    units = make_units(texts, times=times, atomic_flags=atomic_flags)
    diagnostics: dict = {}
    ranges, relaxed = split.segment_sentence(
        units, CFG, diagnostics=diagnostics)
    assert relaxed is False
    assert diagnostics["duration_relaxed"] is True
    assert diagnostics["emergency"] is False
    assert diagnostics["max_duration_override"] == pytest.approx(cursor - 0.05)
    assert ranges[0][0] == 0 and ranges[-1][1] == 20
    holders = [(i, j) for (i, j) in ranges if i <= 10 < j]
    assert len(holders) == 1  # 原子单元未被拆分
    assert [j for (_i, j) in ranges[:-1]] == [i for (i, _j) in ranges[1:]]


def test_over_duration_units_metrics():
    """A3/A5：超时长事实按原始单元统计；cue 终点收敛不回写事实层。"""
    times = [(0.0, 10.0), (20.0, 33.28)]
    units = make_units(
        ["aa bb", "cc dd ee ff gg hh"],
        times=times,
        atomic_flags=[False, True],
    )
    cues = [
        Cue(
            cue_id=k, sentence_id=0, word_span=unit.word_span,
            start=unit.start, end=unit.end,
            en_lines=[unit.text], zh_lines=[],
        )
        for k, unit in enumerate(units)
    ]
    metrics = compute_metrics(
        cues, units, word_sentences=[0, 0], sentence_total=1, config=CFG)
    assert metrics["over_duration_units"] == 2
    assert metrics["max_unit_duration"] == pytest.approx(13.28)


def test_regularize_clamps_duration_above_max():
    """A2：时长 > max_duration 的 cue 终点收敛至 start + max_duration。"""
    cue = cue_dict(0, ["aa bb cc"], [(10.0, 17.28)])
    cues, counters = split.regularize([cue], CFG)
    assert cues[0]["end"] == pytest.approx(16.0)
    assert counters["duration_clamped_cues"] == 1
    assert cues[0]["end"] - cues[0]["start"] <= CFG["split"]["max_duration"]


# ---------------------------------------------------------------------------
# 折行（卡片 F）
# ---------------------------------------------------------------------------


def test_wrap_single_line():
    units = make_units(["Hello", "world"])
    lines, overflow = split.wrap_units(units, CFG)
    assert lines == ["Hello world"]
    assert overflow == 0


def test_wrap_prefers_lowest_level_break():
    units = make_units(["aaaaaaaaaaaa", "bbbbbbbbbbbb,", "cccccccccccc", "dddddddddddd"])
    lines, overflow = split.wrap_units(units, CFG)
    assert lines == ["aaaaaaaaaaaa bbbbbbbbbbbb,", "cccccccccccc dddddddddddd"]
    assert overflow == 0  # 1 级折点（左单元逗号结尾）优先于更均衡的 4 级折点


def test_wrap_balances_within_same_level():
    units = make_units(["aaaaaaaaaaaa", "bbbbbbbbbbbb", "cccccccccccc", "dddddddddddd"])
    lines, overflow = split.wrap_units(units, CFG)
    assert lines == ["aaaaaaaaaaaa bbbbbbbbbbbb", "cccccccccccc dddddddddddd"]
    assert overflow == 0  # 同为 4 级时取两行最均衡（25/26）


def test_wrap_overflow_for_overwide_unit():
    units = make_units(["x" * 50, "tail word"])
    lines, overflow = split.wrap_units(units, CFG)
    assert lines == ["x" * 50, "tail word"]  # 单个超宽单元所在行允许溢出
    assert overflow == 1


def test_wrap_impossible_returns_none():
    units = make_units(["x" * 50, "y" * 50, "z" * 50])  # 任两单元同行都超行宽
    assert split.wrap_units(units, CFG) is None


# ---------------------------------------------------------------------------
# 分组（卡片 A）
# ---------------------------------------------------------------------------


def test_group_by_sentence():
    units = make_units(["a", "b", "c", "d", "e"])
    sids = [0, 0, 0, 1, 1]
    annotations = [
        Annotation(idx=k, text=t, asr_span=(0, 1), sentence_id=sid)
        for k, (t, sid) in enumerate(zip(["a", "b", "c", "d", "e"], sids))
    ]
    groups = split.group_by_sentence(units, annotations)
    assert [sid for sid, _ in groups] == [0, 1]
    assert [len(us) for _, us in groups] == [3, 2]


def test_group_by_sentence_rejects_missing_ids():
    units = make_units(["a", "b"])
    annotations = [
        Annotation(idx=0, text="a", asr_span=(0, 1), sentence_id=0),
        Annotation(idx=1, text="b", asr_span=(0, 1), sentence_id=None),
    ]
    with pytest.raises(ValueError):
        split.group_by_sentence(units, annotations)


# ---------------------------------------------------------------------------
# 时长规整（卡片 G / §9.4）
# ---------------------------------------------------------------------------


def test_regularize_extends_to_min_duration_capped():
    a = cue_dict(0, ["aa bb"], [(10.0, 10.5)])
    b = cue_dict(1, ["cc dd ee"], [(12.0, 13.5)])
    cues, _counters = split.regularize([a, b], CFG)
    # 延展目标 start + min_duration = 11.0；封顶 min(12.0 - 0.1, 10.0 + 6.0) = 11.9；
    # 之后尾部延展 +0.3 -> 11.3（仍低于封顶）
    assert cues[0]["end"] == pytest.approx(11.3)


def test_regularize_extension_blocked_by_next_start():
    a = cue_dict(0, ["aa bb"], [(10.0, 10.5)])
    b = cue_dict(1, ["cc dd ee"], [(10.9, 12.0)])
    cues, _counters = split.regularize([a, b], CFG)
    # 封顶 10.9 - 0.1 = 10.8，既不越界也不回缩
    assert cues[0]["end"] == pytest.approx(10.8)


def test_regularize_merges_same_sentence_when_still_short():
    a = cue_dict(0, ["aa", "bb"], [(10.0, 10.3), (10.35, 10.6)])
    b = cue_dict(0, ["cc", "dd"], [(10.7, 11.0), (11.05, 11.5)])
    cues, counters = split.regularize([a, b], CFG)
    assert len(cues) == 1  # 仍不足 min_duration -> 同句合并重新折行
    assert cues[0]["en_lines"] == ["aa bb cc dd"]
    assert cues[0]["start"] == pytest.approx(10.0)
    assert cues[0]["end"] == pytest.approx(11.8)  # 合并后 11.5 + 尾部延展 0.3
    assert counters["short_duration_cues"] == 0


def test_regularize_keeps_short_cue_when_next_is_other_sentence(capsys):
    a = cue_dict(0, ["a", "b"], [(10.0, 10.3), (10.35, 10.6)])
    b = cue_dict(1, ["c", "d", "e"], [(10.7, 11.0), (11.05, 11.3), (11.35, 11.5)])
    cues, counters = split.regularize([a, b], CFG)
    assert len(cues) == 2  # 跨句不可合并（R7），保留 + 计数
    assert counters["short_duration_cues"] == 1
    assert cues[0]["end"] == pytest.approx(10.6)  # 封顶 10.7 - 0.1，无回缩
    assert "无法同句合并" in capsys.readouterr().out


def test_regularize_merges_zero_duration_cue_into_neighbor():
    a = cue_dict(0, ["aa bb"], [(10.0, 10.0)])  # 全零时长
    b = cue_dict(0, ["cc dd ee"], [(10.2, 11.5)])
    cues, counters = split.regularize([a, b], CFG)
    assert counters["zero_duration_merged"] == 1
    assert len(cues) == 1
    assert cues[0]["start"] == pytest.approx(10.0)
    assert cues[0]["end"] == pytest.approx(11.8)  # 合并后 11.5 + 尾部延展 0.3


def test_regularize_merges_zero_duration_cue_into_prev():
    prev = cue_dict(0, ["aa", "bb"], [(9.0, 9.3), (9.35, 9.8)])
    zero = cue_dict(0, ["cc dd"], [(10.0, 10.0)])
    nxt = cue_dict(1, ["ee", "ff"], [(10.05, 10.4), (10.45, 10.8)])
    cues, counters = split.regularize([prev, zero, nxt], CFG)
    assert counters["zero_duration_merged"] == 1
    assert len(cues) == 2
    assert cues[0]["en_lines"] == ["aa bb cc dd"]  # 右邻不同句 -> 并入左邻同句


def test_regularize_forced_cross_sentence_zero_duration_merge(capsys):
    """A5：无同句邻居时跨句并入时间相邻 cue，记 R7 退化例外。"""
    a = cue_dict(0, ["aa"], [(10.0, 10.0)])  # 全零时长，前后不同句
    b = cue_dict(1, ["bb", "cc"], [(10.5, 10.8), (10.85, 11.2)])
    cues, counters = split.regularize([a, b], CFG)
    assert counters["zero_duration_merged"] == 1
    assert counters["zero_duration_forced_merge"] == 1
    assert len(cues) == 1
    assert cues[0]["start"] == pytest.approx(10.0)
    assert cues[0]["end"] > cues[0]["start"]
    assert all(c["end"] > c["start"] for c in cues)
    assert "R7 退化例外" in capsys.readouterr().out


def test_regularize_same_sentence_zero_duration_merge_not_forced():
    """同句可归并时优先同句，不触发 R7 退化例外计数。"""
    a = cue_dict(0, ["aa"], [(10.0, 10.0)])
    b = cue_dict(0, ["bb", "cc"], [(10.5, 10.8), (10.85, 11.2)])
    cues, counters = split.regularize([a, b], CFG)
    assert counters["zero_duration_merged"] == 1
    assert counters["zero_duration_forced_merge"] == 0
    assert len(cues) == 1
    assert all(c["end"] > c["start"] for c in cues)


def test_regularize_tail_pad_bounds():
    a = cue_dict(0, ["aa bb"], [(10.0, 11.0)])
    b = cue_dict(1, ["cc dd ee"], [(11.15, 12.3)])
    cues, _counters = split.regularize([a, b], CFG)
    assert cues[0]["end"] == pytest.approx(11.05)  # 不越过 11.15 - 0.1
    assert cues[1]["end"] == pytest.approx(12.6)  # 末条 12.3 + 0.3


def test_regularize_tail_pad_capped_by_max_duration():
    a = cue_dict(0, ["aa bb"], [(10.0, 15.8)])
    cues, _counters = split.regularize([a], CFG)
    assert cues[0]["end"] == pytest.approx(16.0)  # start + max_duration 封顶


def test_regularize_tail_pad_at_max_not_overlong(capsys):
    """D：tail_pad 在启动上限处产生 1 ULP 时不得计 overlong。"""
    text = "a" * 84
    a = cue_dict(2, [text], [(5.44, 11.28)])
    cues, _counters = split.regularize([a], CFG)
    duration = cues[0]["end"] - cues[0]["start"]
    assert duration <= 6.0 + 1e-9
    assert duration > 6.0  # 复现二进制 6.000000000000001
    assert "异常数据" not in capsys.readouterr().out
    unit = DisplayUnit(text=text, start=5.44, end=cues[0]["end"],
                       word_span=(0, 0), atomic=False)
    cue = Cue(cue_id=0, sentence_id=2, word_span=(0, 0),
              start=5.44, end=cues[0]["end"], en_lines=[text], zh_lines=[])
    metrics = compute_metrics(
        [cue], [unit], word_sentences=[2], sentence_total=1, config=CFG)
    assert metrics["overlong_cues"] == 0


def test_regularize_tail_pad_no_shrink_when_gap_tight():
    a = cue_dict(0, ["aa bb"], [(10.0, 11.0)])
    b = cue_dict(1, ["cc dd ee"], [(11.05, 12.3)])
    cues, _counters = split.regularize([a, b], CFG)
    assert cues[0]["end"] == pytest.approx(11.0)  # 封顶低于当前终点时不回缩


def test_regularize_extends_end_for_cps():
    long_text = "a" * 10 + " " + "b" * 10 + " " + "c" * 10  # 32 字符 / 1.0s -> CPS 32
    a = cue_dict(0, [long_text], [(10.0, 11.0)])
    b = cue_dict(1, ["dd ee"], [(14.0, 15.0)])
    cues, counters = split.regularize([a, b], CFG)
    # needed_end = 10 + 32/15；封顶 13.9 足够；之后尾部延展 +0.3
    assert cues[0]["end"] == pytest.approx(10.0 + 32 / 15 + 0.3)
    assert counters["cps_over_cues"] == 0


def test_regularize_cps_over_when_no_room():
    long_text = "a" * 10 + " " + "b" * 10 + " " + "c" * 10
    a = cue_dict(0, [long_text], [(10.0, 11.0)])
    b = cue_dict(1, ["dd ee"], [(11.5, 12.0)])
    cues, counters = split.regularize([a, b], CFG)
    # 封顶 11.5 - 0.1 = 11.4，CPS 仍超限 -> 保留 + 计数（R12 警告不中断）
    assert cues[0]["end"] == pytest.approx(11.4)
    assert counters["cps_over_cues"] == 1


# ---------------------------------------------------------------------------
# config 驱动（R9）
# ---------------------------------------------------------------------------


def test_config_driven_segmentation():
    units = make_units(["aa", "bb", "cc", "dd", "ee"])
    base, _ = split.segment_sentence(units, CFG)  # max_words=14 -> 整句一条
    assert base == [(0, 5)]
    strict, _ = split.segment_sentence(units, cfg_with(max_words=3))
    assert strict == [(0, 3), (3, 5)]  # 上限收紧 -> DP 重切


# ---------------------------------------------------------------------------
# 端到端（fixture 全离线：alignment + refine 最小事实层）
# ---------------------------------------------------------------------------


def _write_e2e_fixture(alignment_dir: Path, refine_dir: Path) -> str:
    """6 词 / 2 句的单 chunk 最小事实层 fixture（M5 输入链只读消费）。"""
    video = "fixture_video"
    words = [
        {
            "text": text,
            "start_time": k * 2.0,
            "end_time": k * 2.0 + 1.0,
            "global_start_time": k * 2.0,
            "global_end_time": k * 2.0 + 1.0,
        }
        for k, text in enumerate(["Hello", "there", "friends", "this", "works", "today."])
    ]
    transcription = "Hello there friends this works today."
    spans = [(0, 5), (6, 11), (12, 19), (20, 24), (25, 30), (31, 37)]
    annotations = [
        {
            "idx": k,
            "text": text,
            "asr_span": [s, e],
            "punct_after": "",
            "match": "exact",
            "sentence_id": 0 if k < 3 else 1,
        }
        for k, (text, (s, e)) in enumerate(zip([w["text"] for w in words], spans))
    ]
    (alignment_dir / video).mkdir(parents=True)
    (refine_dir / video / "chunks").mkdir(parents=True)
    (alignment_dir / video / "full.json").write_text(
        json.dumps({"words": words}), encoding="utf-8")
    (alignment_dir / video / "chunk_0.json").write_text(
        json.dumps({"transcription": transcription, "words": words}), encoding="utf-8")
    (refine_dir / video / "edits.json").write_text("[]", encoding="utf-8")
    (refine_dir / video / "chunks" / "chunk_0.json").write_text(
        json.dumps({"annotations": annotations}), encoding="utf-8")
    (refine_dir / video / "annotations.json").write_text(
        json.dumps(annotations), encoding="utf-8")
    return video


def test_process_video_writes_products(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    subtitle_dir = tmp_path / "subtitle"
    video = _write_e2e_fixture(alignment_dir, refine_dir)

    summary = split.process_video(
        video,
        alignment_dir=alignment_dir,
        refine_dir=refine_dir,
        subtitle_dir=subtitle_dir,
    )
    assert summary["cue_total"] == 2
    assert summary["sentence_total"] == 2

    raw_cues = json.loads(
        (refine_dir / video / "cues.json").read_text(encoding="utf-8"))
    assert len(raw_cues) == 2
    for raw in raw_cues:
        cue = Cue.from_dict(raw)
        assert cue.zh_lines == []  # 本步不产出中文行

    srt_text = (subtitle_dir / f"{video}.en.srt").read_text(encoding="utf-8")
    assert srt_text.count("-->") == 2
    assert "Hello there friends" in srt_text

    metrics = json.loads(
        (refine_dir / video / "metrics.json").read_text(encoding="utf-8"))
    assert metrics["cue_total"] == 2
    assert metrics["cross_sentence_cues"] == 0
    assert metrics["overlong_cues"] == 0
    assert metrics["unit_coverage"] == 6
    assert metrics["unit_total"] == 6
    assert metrics["coverage_ok"] is True
    assert metrics["fallback_cut_ratio"] == 0.0
    assert metrics["elapsed_seconds"] >= 0
    assert isinstance(metrics["run_id"], str) and metrics["run_id"]
    assert metrics["zero_duration_forced_merge"] == 0


def test_process_video_resume_and_force(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    subtitle_dir = tmp_path / "subtitle"
    video = _write_e2e_fixture(alignment_dir, refine_dir)
    kwargs = dict(
        alignment_dir=alignment_dir, refine_dir=refine_dir, subtitle_dir=subtitle_dir
    )

    split.process_video(video, **kwargs)
    cues_path = refine_dir / video / "cues.json"
    cues_path.write_text("sentinel", encoding="utf-8")

    assert split.process_video(video, **kwargs) == {}  # 断点续跑：跳过
    assert cues_path.read_text(encoding="utf-8") == "sentinel"  # 未重写

    split.process_video(video, force=True, **kwargs)
    rebuilt = json.loads(cues_path.read_text(encoding="utf-8"))
    assert len(rebuilt) == 2  # --force 重建
