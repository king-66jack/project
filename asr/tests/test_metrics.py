"""M5 指标计算 / 打印 / 落盘测试（pipeline/metrics.py）。

全部离线；数值口径读 config.yaml（R9）。
"""

import json

import pytest

from pipeline.metrics import compute_metrics, count_words, print_metrics, write_metrics
from pipeline.schema import Cue, DisplayUnit
from pipeline.config import load_config

CFG = load_config()


def make_units(n, atomic_idx=None):
    return [
        DisplayUnit(
            text=f"w{k:02d}",
            start=k * 1.0,
            end=k * 1.0 + 0.5,
            word_span=(k, k),
            atomic=(atomic_idx == k),
        )
        for k in range(n)
    ]


def make_cue(cid, sid, lo, hi, start, end, lines):
    return Cue(
        cue_id=cid, sentence_id=sid, word_span=(lo, hi),
        start=start, end=end, en_lines=lines, zh_lines=[],
    )


def test_count_words():
    assert count_words("Hello there") == 2
    assert count_words("don't stop") == 2  # 缩写算一个词
    assert count_words("U.S. economy") == 3  # 口径同 inference 正则：U/S/economy
    assert count_words("3.14 and 42") == 4
    assert count_words("") == 0


def test_compute_metrics_counts():
    units = make_units(6)
    cues = [
        make_cue(0, 0, 0, 2, 0.0, 2.5, ["aa bb cc"]),  # 1 行，3 词
        make_cue(1, 0, 3, 3, 3.0, 4.0, ["dd", "ee"]),  # 2 行，句 0 中段 2 词 -> 孤儿
        make_cue(2, 0, 4, 4, 4.0, 5.0, ["ff gg"]),  # 句 0 末条 2 词 -> 豁免
        make_cue(3, 1, 5, 5, 5.0, 6.0, ["hh"]),  # 句 1 末条 1 词 -> 孤儿
    ]
    metrics = compute_metrics(
        cues, units, word_sentences=[0, 0, 0, 0, 0, 1],
        sentence_total=2, config=CFG,
    )
    assert metrics["cue_total"] == 4
    assert metrics["sentence_total"] == 2
    assert metrics["one_line_cues"] == 3
    assert metrics["two_line_cues"] == 1
    assert metrics["orphan_word_cues"] == 2
    assert metrics["duration_min"] == pytest.approx(1.0)
    assert metrics["duration_max"] == pytest.approx(2.5)
    assert metrics["duration_mean"] == pytest.approx(5.5 / 4.0)
    assert metrics["cps_max"] == pytest.approx(5.0)  # "dd ee" 5 字符 / 1.0s
    assert metrics["cross_sentence_cues"] == 0
    assert metrics["atomic_split_count"] == 0
    assert metrics["unit_coverage"] == 6
    assert metrics["unit_total"] == 6
    assert metrics["coverage_ok"] is True
    assert metrics["overlong_cues"] == 0


def test_compute_metrics_overlong():
    units = make_units(3)
    cues = [make_cue(0, 0, 0, 2, 0.0, 7.0, ["aa bb cc"])]  # 时长 7 > max_duration 6
    metrics = compute_metrics(
        cues, units, word_sentences=[0, 0, 0], sentence_total=1, config=CFG
    )
    assert metrics["overlong_cues"] == 1
    assert metrics["cps_over_cues"] == 0  # CPS 不属于超长口径（见 metrics 模块 docstring）

    cues2 = [make_cue(0, 0, 0, 2, 0.0, 1.0, ["x" * 100])]  # 字符 100 > max_chars 84
    metrics2 = compute_metrics(
        cues2, units, word_sentences=[0, 0, 0], sentence_total=1, config=CFG
    )
    assert metrics2["overlong_cues"] == 1


def test_compute_metrics_cross_sentence_and_atomic():
    units = make_units(4, atomic_idx=2)
    word_sentences = [0, 0, 1, 1]
    cues = [make_cue(0, 0, 0, 3, 0.0, 3.5, ["aa bb cc dd"])]  # word_span 跨句 0/1
    metrics = compute_metrics(
        cues, units, word_sentences=word_sentences, sentence_total=2, config=CFG
    )
    assert metrics["cross_sentence_cues"] == 1
    assert metrics["atomic_split_count"] == 0  # 原子单元被 cue 完整覆盖
    assert metrics["unit_coverage"] == 4

    cues2 = [make_cue(0, 0, 0, 1, 0.0, 1.5, ["aa bb"])]  # 原子单元（词 2）未被覆盖
    metrics2 = compute_metrics(
        cues2, units, word_sentences=word_sentences, sentence_total=2, config=CFG
    )
    assert metrics2["atomic_split_count"] == 1
    assert metrics2["unit_coverage"] == 2
    assert metrics2["coverage_ok"] is False


def test_compute_metrics_fallback_flag():
    units = make_units(2)
    cues = [make_cue(0, 0, 0, 1, 0.0, 1.5, ["aa bb"])]
    metrics = compute_metrics(
        cues, units, word_sentences=[0, 0], sentence_total=1,
        counters={"fallback_cut_ratio": 0.05}, config=CFG,
    )
    assert metrics["fallback_cut_ratio"] == 0.05
    assert metrics["fallback_cut_ratio_ok"] is True
    metrics2 = compute_metrics(
        cues, units, word_sentences=[0, 0], sentence_total=1,
        counters={"fallback_cut_ratio": 0.10}, config=CFG,
    )
    assert metrics2["fallback_cut_ratio_ok"] is False  # 严格小于上限


def test_compute_metrics_counters_passthrough_and_cps():
    units = make_units(2)
    cues = [make_cue(0, 0, 0, 1, 0.0, 1.0, ["aa bb cc dd ee ff gg hh"])]  # 23 字符 / 1.0s
    counters = {
        "cps_over_cues": 5,
        "short_duration_cues": 2,
        "wrap_overflow_count": 3,
        "zero_duration_merged": 4,
        "fallback_cut_ratio": 0.0,
    }
    metrics = compute_metrics(
        cues, units, word_sentences=[0, 0], sentence_total=1,
        counters=counters, config=CFG,
    )
    assert metrics["cps_over_cues"] == 5
    assert metrics["short_duration_cues"] == 2
    assert metrics["wrap_overflow_count"] == 3
    assert metrics["zero_duration_merged"] == 4
    assert metrics["cps_max"] == pytest.approx(23.0)
    assert metrics["cps_mean"] == pytest.approx(23.0)


def test_print_metrics_reports(capsys):
    units = make_units(2)
    cues = [make_cue(0, 0, 0, 1, 0.0, 1.5, ["aa bb"])]
    metrics = compute_metrics(
        cues, units, word_sentences=[0, 0], sentence_total=1, config=CFG
    )
    print_metrics(metrics)
    out = capsys.readouterr().out
    assert "[达标]" in out
    assert "cue 总数 = 1" in out
    assert "英文 CPS" in out


def test_print_metrics_flags_violations(capsys):
    units = make_units(2)
    cues = [make_cue(0, 0, 0, 1, 0.0, 9.0, ["aa bb"])]  # 时长 9 > max_duration -> 超长
    metrics = compute_metrics(
        cues, units, word_sentences=[0, 0], sentence_total=1, config=CFG
    )
    print_metrics(metrics)
    out = capsys.readouterr().out
    assert "[不达标]" in out
    assert "警告: 硬指标不达标" in out


def test_write_metrics(tmp_path):
    metrics = {"cue_total": 3}
    path = tmp_path / "m" / "metrics.json"
    write_metrics(metrics, path)
    assert json.loads(path.read_text(encoding="utf-8")) == {"cue_total": 3}
