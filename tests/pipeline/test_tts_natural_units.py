"""T-008: complete natural units, no slot filling, no truncation."""
import pytest
import torch


def _units(tts):
    return tts.assign_unit_ids([
        {"source_start": 1.0, "source_end": 2.0, "text_zh": "第一句"},
        {"source_start": 4.0, "source_end": 5.0, "text_zh": "第二句"},
    ])


def test_natural_clip_sum_plus_only_unit_boundary_pause(tts, monkeypatch, tmp_path):
    clips = [torch.full((24000,), 0.2), torch.full((12000,), 0.3)]

    def synth(model, text, sr, **kwargs):
        return clips[["第一句", "第二句"].index(text)].clone()

    monkeypatch.setattr(tts, "_synth_clip", synth)
    result = tts.run_natural_units(
        object(), _units(tts), 24000, synth_kwargs={}, peak_fix_threshold=1.0,
        peak_fix_retries=0, pause_seconds=0.3, clips_dir=tmp_path)
    rows = result["units"]
    assert result["output"].numel() == 24000 + 7200 + 12000
    assert sum(r["natural_duration"] for r in rows) == 1.5
    assert rows[0]["natural_duration"] == 1.0
    assert rows[1]["natural_duration"] == 0.5
    assert rows[1]["natural_start"] - rows[0]["natural_end"] == pytest.approx(0.3)
    # Only the single inter-unit baseline pause exists; no leading/trailing padding.
    # T-022 replaces hard-zero pauses with low-level noise/crossfades.
    pause = result["output"][24000:31200]
    assert pause.numel() == 7200
    assert float(pause.abs().max()) < 0.001
    assert [r["text_zh"] for r in rows] == ["第一句", "第二句"]
    assert [r["unit_id"] for r in rows] == ["unit_0001", "unit_0002"]
    assert sorted(p.name for p in tmp_path.glob("*.wav")) == ["000001.wav", "000002.wav"]


def test_no_legacy_slot_or_stretch_functions_are_used(tts, monkeypatch):
    units = _units(tts)
    monkeypatch.setattr(tts, "_synth_clip", lambda *a, **k: torch.ones(100))
    # Production parser exposes exactly the natural-unit mode, not C/A/B alignment.
    assert tts.build_parser().parse_args(["--units", "u.json"]).mode == "units"
    result = tts.run_natural_units(
        object(), units, 24000, synth_kwargs={}, peak_fix_threshold=2,
        peak_fix_retries=0, pause_seconds=0)
    assert len(result["output"]) == 200
    assert all(r["natural_duration"] == round(100 / 24000, 3) for r in result["units"])
