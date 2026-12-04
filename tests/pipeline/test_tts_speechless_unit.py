"""TTS 仅标点单元最小修复：无语音字符 → 静音，不 raise。"""
import torch


def _units(tts, *rows):
    return tts.assign_unit_ids([dict(row) for row in rows])


def test_punctuation_only_unit_becomes_silence(tts, monkeypatch):
    units = _units(tts,
                   {"source_start": 0.0, "source_end": 1.0, "text_zh": "第一句"},
                   {"source_start": 1.0, "source_end": 1.24, "text_zh": "。"},
                   {"source_start": 1.24, "source_end": 2.24, "text_zh": "第二句"})
    called = []

    def synth(model, text, sr, **kwargs):
        called.append(text)
        return torch.full((100,), 0.5)

    monkeypatch.setattr(tts, "_synth_clip", synth)
    result = tts.run_natural_units(
        object(), units, 24000, synth_kwargs={},
        peak_fix_threshold=0.995, peak_fix_retries=1, pause_seconds=0)
    assert called == ["第一句", "第二句"]          # 「。」从不进 TTS
    rows = result["units"]
    assert [row["text_zh"] for row in rows] == ["第一句", "。", "第二句"]
    mid = rows[1]
    assert mid["peak_fix_attempts"] == 0
    assert mid["peak_trace"] == [0.0]
    # 静音至少 0.2s：0.24s 源时长（source_dur > min）。sr=24000 → ≥0.24s。
    assert mid["natural_samples"] >= int(0.24 * 24000)
    # 该段为静音：远低于正常单元 0.5 的峰值（归一化后整体含极低电平噪声）。
    assert tts.peak_of(result["output"][
        int(mid["natural_start"] * 24000):int(mid["natural_end"] * 24000)]) < 0.05


def test_has_speech_text(tts):
    assert tts._has_speech_text("第一句") is True
    assert tts._has_speech_text("S2") is True
    assert tts._has_speech_text("2") is True
    assert tts._has_speech_text("。") is False
    assert tts._has_speech_text("。！？… ") is False
    assert tts._has_speech_text("") is False


def test_zero_span_speechless_unit_dropped_from_timeline(tts, monkeypatch):
    """0 时长源区间 + 无语音字符 → 整个剔除，不合成不进 manifest（lecture19 #99）。"""
    units = _units(tts,
                   {"source_start": 0.0, "source_end": 1.0, "text_zh": "第一句"},
                   {"source_start": 1.0, "source_end": 1.0, "text_zh": "。"},
                   {"source_start": 1.0, "source_end": 2.0, "text_zh": "第二句"})
    called = []

    def synth(model, text, sr, **kwargs):
        called.append(text)
        return torch.full((100,), 0.5)

    monkeypatch.setattr(tts, "_synth_clip", synth)
    result = tts.run_natural_units(
        object(), units, 24000, synth_kwargs={},
        peak_fix_threshold=0.995, peak_fix_retries=1, pause_seconds=0)
    rows = result["units"]
    assert called == ["第一句", "第二句"]
    assert [row["text_zh"] for row in rows] == ["第一句", "第二句"]  # 「。」不在
    for row in rows:
        assert float(row["source_end"]) > float(row["source_start"])
