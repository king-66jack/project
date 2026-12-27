"""回映射提示锚可靠性与英中长度失衡兜底（真实作业 unit_0418/unit_0342 形态）。"""
from __future__ import annotations

from pipeline.config import load_config
from pipeline.schema import Cue
from pipeline.semantic_units import (
    _severe_english_chinese_imbalance,
    build_semantic_units,
    map_unit_to_cues,
)


def _visible(text: str) -> int:
    return sum(1 for char in text if not char.isspace())


def _cues(lines: list[list[str]]) -> list[Cue]:
    out: list[Cue] = []
    cursor = 0
    for index, line in enumerate(lines):
        width = sum(len(part.split()) for part in line)
        out.append(Cue(cue_id=index, sentence_id=1,
                       word_span=(cursor, cursor + width - 1),
                       start=index * 2.0, end=index * 2.0 + 2.0,
                       en_lines=line, zh_lines=[]))
        cursor += width
    return out


def _starved(unit, mapping) -> list[int]:
    out = []
    for cue, fragment in zip(unit.cues, mapping["fragments"]):
        en_len = sum(_visible(line) for line in cue.en_lines)
        if en_len >= 24 and _visible(fragment["zh_text"]) <= 2:
            out.append(cue.cue_id)
    return out


def test_number_hint_position_mismatch_is_demoted_and_balanced():
    """once→「下一个」的「一」相对位置 25% vs 89%，不得锁死切点。"""
    cfg = load_config()
    lines = [
        ["So we send packet one, two,"],
        ["and three, but then once they're received,"],
        ["we have to wait because we have to wait"],
        ["for that acknowledgement to come back before we can send the next packet."],
    ]
    zh = ("所以我们发送数据包一、二、三，但一旦接收到，就必须等待，"
          "直到收到确认信息后才能发送下一个数据包")
    unit = build_semantic_units(_cues(lines), {}, cfg)[0]
    mapping = map_unit_to_cues(unit, zh, cfg=cfg)
    assert any(item.get("reason") == "position_mismatch"
               for item in mapping["demoted_anchors"])
    assert _starved(unit, mapping) == []
    assert min(_visible(f["zh_text"]) for f in mapping["fragments"]) >= 5
    assert "".join(f["raw_text"] for f in mapping["fragments"]) == mapping["target_text"]


def test_imbalance_falls_back_from_hard_hint_anchor():
    """「first」误配到「一个」时位置差不大，也要被失衡兜底推翻。"""
    cfg = load_config()
    lines = [
        ["Suppose we have a different topology."],
        ["So we no longer have that line. We have this triangle,"],
        ["and so now the tables have reached steady state."],
        ["In this case,"],
        ["oh no, the link to A goes down."],
        ["So first, R3 will go. I notice that the link to A went down."],
    ]
    zh = ("我们来分析这种情况。假设我们有一个不同的拓扑结构。"
          "现在这条线路已不存在，我们有一个三角形，此时路由表已达到稳定状态。"
          "但此时，连接A的链路断了。首先，R3会发现连接A的链路已断。")
    unit = build_semantic_units(_cues(lines), {}, cfg)[0]
    mapping = map_unit_to_cues(unit, zh, cfg=cfg)
    assert _starved(unit, mapping) == []
    assert any(item.get("reason") == "position_mismatch"
               for item in mapping["demoted_anchors"])
    assert "".join(f["raw_text"] for f in mapping["fragments"]) == mapping["target_text"]


def test_severe_imbalance_detector():
    cfg = load_config()
    lines = [
        ["Suppose we have a different topology."],
        ["So we no longer have that line. We have this triangle,"],
        ["oh no, the link to A goes down."],
    ]
    unit = build_semantic_units(_cues(lines), {}, cfg)[0]
    text = "现在这" + "条线路" + "已" + "不在，我们有一个三角形此时链路断了"
    # 第 3 句英文 26 个可见字符却只分到 1 个汉字。
    assert _severe_english_chinese_imbalance(unit, text, [0, 3, 6, 7])
    assert not _severe_english_chinese_imbalance(unit, text, [0, 8, 16, len(text)])
