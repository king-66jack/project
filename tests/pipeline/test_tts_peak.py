"""T-008: abnormal peak re-synthesis, 0.7 normalization and controlled empty input."""
import json
import pytest
import torch


def test_clipping_peak_triggers_real_resynthesis_branch(tts, monkeypatch):
    outputs = [torch.full((1000,), 1.4), torch.full((1000,), 0.95),
               torch.full((1000,), 0.55)]
    calls = []

    def synth(model, text, sr, **kwargs):
        calls.append(text)
        return outputs[len(calls) - 1].clone()

    monkeypatch.setattr(tts, "_synth_clip", synth)
    clip, attempts, trace = tts._peak_fix(
        object(), "unchanged", 24000, {}, peak_fix_threshold=0.6,
        peak_fix_retries=2)
    assert len(calls) == 3
    assert attempts == 2
    assert trace == [1.4, 0.95, 0.55]
    assert torch.allclose(clip, outputs[-1])
    normalized, gain = tts.normalize_peak(clip, 0.7)
    assert tts.peak_of(normalized) == pytest.approx(0.7)
    assert gain > 1


def test_normal_peak_does_not_resynthesize(tts, monkeypatch):
    calls = []
    monkeypatch.setattr(tts, "_synth_clip", lambda *a, **k: calls.append(1) or torch.full((10,), 0.4))
    clip, attempts, trace = tts._peak_fix(
        object(), "x", 24000, {}, peak_fix_threshold=0.85, peak_fix_retries=2)
    assert len(calls) == 1 and attempts == 0 and trace == [0.4]
    assert clip.numel() == 10


def test_resynthesis_decision_is_recorded_per_natural_unit(tts, monkeypatch):
    outputs = [torch.full((100,), 1.2), torch.full((100,), 0.5)]
    calls = []
    monkeypatch.setattr(tts, "_synth_clip", lambda *a, **k: (
        calls.append(1) or outputs[len(calls) - 1].clone()))
    units = tts.assign_unit_ids([{"source_start": 0, "source_end": 1, "text_zh": "x"}])
    result = tts.run_natural_units(
        object(), units, 24000, synth_kwargs={}, peak_fix_threshold=0.6,
        peak_fix_retries=1)
    row = result["units"][0]
    assert row["peak_fix_attempts"] == 1
    assert row["peak_trace"] == [1.2, 0.5]
    assert row["peak_natural"] == 0.5


def test_empty_units_returns_2_without_loading_model(tts, tmp_path, monkeypatch):
    units = tmp_path / "units.json"
    units.write_text('{"units": []}', encoding="utf-8")
    called = []
    monkeypatch.setattr(tts, "_load_model", lambda _: called.append(1))
    out = tmp_path / "natural.wav"
    assert tts.main(["--units", str(units), "--output", str(out)]) == 2
    assert not called and not out.exists()
    decision = json.loads((tmp_path / "natural.tts_decisions.json").read_text(encoding="utf-8"))
    assert decision["status"] == "empty_input" and decision["lines"] == 0


def test_empty_srt_returns_2_without_bare_max(tts, tmp_path):
    srt = tmp_path / "empty.srt"
    srt.write_text("", encoding="utf-8")
    assert tts.main(["--srt", str(srt), "--output", str(tmp_path / "out.wav")]) == 2
