"""write_bilingual_srt（M12）离线测试：双语结构、英文层逐字一致（§10/R3）。

纯标准库离线（§12）：不依赖 cues.json 真实数据与 Ollama。
"""

from pathlib import Path

from pipeline.schema import Cue
from pipeline.srt import write_bilingual_srt, write_en_srt


def _cues() -> list[Cue]:
    return [
        Cue(0, 0, (0, 3), 0.0, 3.0, ["we studied data"], []),
        Cue(1, 0, (3, 7), 3.0, 7.0, ["the router forwards", "each packet"], []),
    ]


def _entries(path: Path) -> list[list[str]]:
    text = Path(path).read_text(encoding="utf-8")
    return [block.split("\n") for block in text.rstrip("\n").split("\n\n")]


def test_en_then_zh_structure(tmp_path):
    """每条先 en_lines 后 zh_lines；索引从 1 起；时间轴来自 cue。"""
    path = tmp_path / "bilingual.srt"
    write_bilingual_srt(
        _cues(), {0: "我们学习了数据", 1: "路由器转发每个包"}, path)
    blocks = _entries(path)
    assert blocks[0] == [
        "1", "00:00:00,000 --> 00:00:03,000", "we studied data", "我们学习了数据"]
    assert blocks[1] == [
        "2", "00:00:03,000 --> 00:00:07,000",
        "the router forwards", "each packet", "路由器转发每个包"]


def test_timestamps_and_index_identical_to_en_srt(tmp_path):
    """双语 SRT 的索引与时间轴与 en.srt 逐字一致（英文层一字不动，R3）。"""
    cues = _cues()
    en_path = tmp_path / "a.en.srt"
    bi_path = tmp_path / "a.srt"
    write_en_srt(cues, en_path)
    write_bilingual_srt(cues, {0: "甲", 1: "乙"}, bi_path)
    for en_block, bi_block in zip(_entries(en_path), _entries(bi_path)):
        assert en_block[:2] == bi_block[:2]  # 序号行 + 时间轴行逐字相同
        assert bi_block[2:len(en_block)] == en_block[2:]  # 英文行原文在前


def test_en2_zh2_merged_without_truncation(tmp_path, capsys):
    """en 2 行 + zh 2 行 -> 合并为 1 行，中文内容完整无损，不截显。"""
    path = tmp_path / "bilingual.srt"
    stats = write_bilingual_srt(
        _cues(),
        {0: "甲", 1: "第一行中文内容必须完整保留\n第二行中文内容也不能丢失"},
        path,
    )
    blocks = _entries(path)
    assert blocks[1] == [
        "2", "00:00:03,000 --> 00:00:07,000",
        "the router forwards", "each packet",
        "第一行中文内容必须完整保留第二行中文内容也不能丢失"]
    assert len(blocks[1][2:]) == 3  # 2 行英文 + 1 行合并中文（不含序号/时间轴）
    out = capsys.readouterr().out
    assert "仅显示前" not in out
    assert "合并" in out and "内容完整优先" in out
    assert stats["zh_merged_over_budget"] == 1


def test_missing_zh_warns_and_keeps_index(tmp_path, capsys):
    """zh 缺失：记漏译警告（不得静默），仍写出英文行保证索引连续。"""
    path = tmp_path / "bilingual.srt"
    write_bilingual_srt(_cues(), {}, path)
    blocks = _entries(path)
    assert blocks[0] == [
        "1", "00:00:00,000 --> 00:00:03,000", "we studied data"]
    assert blocks[1][-1] == "each packet"  # 仅英文
    out = capsys.readouterr().out
    assert "漏译" in out
    assert "cue 数: 2" in out  # 索引连续：cue 总数不变


def test_blank_zh_lines_dropped(tmp_path):
    """zh 内空行剔除（显示层修饰，不影响校验口径）。"""
    path = tmp_path / "bilingual.srt"
    write_bilingual_srt(_cues(), {0: "我们\n\n学习了数据", 1: "乙"}, path)
    assert _entries(path)[0] == [
        "1", "00:00:00,000 --> 00:00:03,000", "we studied data", "我们", "学习了数据"]


def test_utf8_chinese_roundtrip(tmp_path):
    """中文按 UTF-8 写出并可读回（Windows 纪律）。"""
    path = tmp_path / "bilingual.srt"
    write_bilingual_srt(_cues(), {0: "数据中心是大量机器的集合", 1: "乙"}, path)
    text = path.read_text(encoding="utf-8")
    assert "数据中心是大量机器的集合" in text


def test_write_en_srt_untouched_by_bilingual(tmp_path):
    """双语写出不得触碰 en.srt（R3：英文层一字不动）。"""
    cues = _cues()
    en_path = tmp_path / "a.en.srt"
    write_en_srt(cues, en_path)
    before = en_path.read_bytes()
    write_bilingual_srt(cues, {0: "甲", 1: "乙"}, tmp_path / "a.srt")
    assert en_path.read_bytes() == before
