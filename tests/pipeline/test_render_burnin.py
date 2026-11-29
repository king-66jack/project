"""T-011: direct bilingual burn-in, mux-only command and encoding contract."""
import json

import pytest

from loader import load_production
r = load_production("stage4_render")


def test_burnin_srt_preserves_timecodes_and_normalizes_english_above_chinese(tmp_path):
    source = tmp_path / "bilingual.srt"
    source.write_text(
        "1\n00:00:00,000 --> 00:00:01,500\n这是中文\nEnglish text\n\n",
        encoding="utf-8")
    entries = r.parse_srt(source)
    out = tmp_path / "burnin.srt"
    stats = r.write_bilingual_srt(out, entries)
    assert stats == {"entries": 1, "reordered": 1, "missing_en": 0, "missing_zh": 0}
    lines = out.read_text(encoding="utf-8").splitlines()
    assert lines[1:4] == ["00:00:00,000 --> 00:00:01,500", "English text", "这是中文"]
    assert r.srt_entries_equivalent(r.parse_srt(out), entries)["ok"]
