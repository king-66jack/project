"""compress 退化 manifest 条目容错：0 时长源区间跳过不杀作业（lecture19 #99 实证）。"""
import json

import pytest


@pytest.fixture(scope="module")
def compress():
    from loader import load_production
    return load_production("stage3_compress")


def _manifest(tmp_path, units):
    path = tmp_path / "unit_manifest.json"
    path.write_text(json.dumps({
        "sample_rate": 24000, "unit_count": len(units), "units": units,
    }, ensure_ascii=False), encoding="utf-8")
    return path


def _unit(**over):
    row = {"unit_id": "unit_0001", "unit_index": 1,
           "source_start": 0.0, "source_end": 1.0,
           "natural_start": 0.0, "natural_end": 1.0,
           "natural_duration": 1.0, "text_zh": "第一句", "text_en": "one"}
    row.update(over)
    return row


def test_degenerate_span_is_skipped_not_fatal(compress, tmp_path):
    manifest = _manifest(tmp_path, [
        _unit(unit_id="unit_0001", source_start=0.0, source_end=1.0,
             natural_start=0.0, natural_end=1.0),
        # 0.1.5 旧 manifest 遗留：源区间 0 秒（"。"单元）。
        _unit(unit_id="unit_0099", source_start=1391.968, source_end=1391.968,
             natural_start=998.094, natural_end=998.894),
        _unit(unit_id="unit_0100", source_start=1391.968, source_end=1392.968,
             natural_start=998.894, natural_end=999.894),
    ])
    result = compress.load_manifest(str(manifest), source_duration=2000.0)
    assert [row["unit_id"] for row in result["units"]] == [
        "unit_0001", "unit_0100"]          # unit_0099 被跳过，不再 raise


def test_normal_manifest_unchanged(compress, tmp_path):
    manifest = _manifest(tmp_path, [
        _unit(), _unit(unit_id="unit_0002", unit_index=2,
                       source_start=1.0, source_end=2.0,
                       natural_start=1.0, natural_end=2.0),
    ])
    result = compress.load_manifest(str(manifest), source_duration=10.0)
    assert len(result["units"]) == 2
    assert result["units"][0]["source_end"] == 1.0
