"""T-019/T-022 two-layer pause clamps and intra artifact regressions."""
from __future__ import annotations

import inspect

import numpy as np
import pytest
import torch


def policy(**overrides):
    values = {
        "ratio": 0.40, "min_seconds": 0.15, "max_seconds": 1.20,
        "detect_min_ms": 60, "silence_threshold": 0.02,
        "insert_search_seconds": 0.12, "match_tolerance_seconds": 0.20,
        "side_window_ms": 20, "fade_ms": 8, "noise_floor": 0.0001,
    }
    values.update(overrides)
    return values


def unit(start=0.0, end=10.0, unit_id="unit_0001"):
    return {"unit_id": unit_id, "source_start": start, "source_end": end, "text_zh": "测试"}


def cue(index, start, end):
    return {"index": index, "start": start, "end": end, "lines": ["English", "中文"]}


@pytest.mark.parametrize("gap,expected", [(0.5, 0.30), (1.5, 0.60), (4.0, 1.20), (0.75, 0.30), (3.0, 1.20)])
def test_unit_pause_clamp_low_mid_high_and_exact_boundaries(tts, gap, expected):
    assert tts.clamp_unit_pause(gap, 0.40, 0.30, 1.20) == pytest.approx(expected)


@pytest.mark.parametrize("gap,expected", [(0.1, 0.15), (1.5, 0.60), (4.0, 1.20), (0.375, 0.15), (3.0, 1.20)])
def test_intra_pause_clamp_low_mid_high_and_exact_boundaries(tts, gap, expected):
    cues = [cue(1, 0.0, 1.0), cue(2, 1.0 + gap, 2.0 + gap)]
    rows = tts.compute_intra_pauses(unit(), cues, policy())
    assert len(rows) == 1
    assert rows[0]["source_gap_seconds"] == pytest.approx(gap)
    assert rows[0]["pause_seconds"] == pytest.approx(expected)


def test_intra_uses_new_path_not_legacy_collapse(tts, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("legacy collapse_long_silences must not run for intra policy")
    monkeypatch.setattr(tts, "collapse_long_silences", forbidden)
    audio = torch.cat([torch.full((4800,), 0.2), torch.zeros((2400,)), torch.full((4800,), 0.3)])
    out, audit = tts.apply_intra_pauses(audio, 24000, [{
        "source_gap_seconds": 0.5, "pause_seconds": 0.3, "relative_position": 0.5,
    }], policy())
    assert out.numel() == audio.numel() + 4800
    assert audit[0]["action"] == "raise_natural"
    assert "collapse_long_silences" not in inspect.getsource(tts.apply_intra_pauses)


def test_zero_source_gap_never_forces_floor_or_insert(tts):
    audio = torch.cat([torch.full((4800,), 0.2), torch.zeros((2400,)), torch.full((4800,), 0.3)])
    out, audit = tts.apply_intra_pauses(audio, 24000, [{
        "source_gap_seconds": 0.0, "pause_seconds": 0.15, "relative_position": 0.5,
    }], policy())
    assert out.numel() == audio.numel()
    assert audit[0]["action"] == "skipped_zero_source_gap"
    assert audit[0]["applied_pause_seconds"] == 0.0


def test_active_speech_is_not_used_for_insertion(tts):
    time = torch.arange(24000, dtype=torch.float32) / 24000
    audio = 0.2 * torch.sin(2 * torch.pi * 440 * time)
    out, audit = tts.apply_intra_pauses(audio, 24000, [{
        "source_gap_seconds": 0.5, "pause_seconds": 0.3, "relative_position": 0.5,
    }], policy())
    assert out.numel() == audio.numel()
    assert audit[0]["action"] == "skipped_unsafe_insertion"
    assert audit[0]["applied_pause_seconds"] == 0.0
    assert torch.equal(out, audio)


def test_real_silence_requires_bilateral_low_energy_windows(tts):
    audio = torch.cat([torch.full((4800,), 0.2), torch.zeros((2400,)), torch.full((4800,), 0.3)])
    out, audit = tts.apply_intra_pauses(audio, 24000, [{
        "source_gap_seconds": 0.5, "pause_seconds": 0.3, "relative_position": 0.5,
    }], policy())
    row = audit[0]
    assert row["action"] == "raise_natural"
    assert row["left_window"]["safe"] and row["right_window"]["safe"]
    assert row["left_window"]["peak"] <= 0.2 * 0.02
    assert row["right_window"]["peak"] <= 0.3 * 0.02
    assert out.numel() == audio.numel() + int(0.2 * 24000)


def test_silence_and_unit_splices_have_noise_or_crossfade_not_hard_zero(tts, monkeypatch):
    sr = 24000
    units = [
        {**unit(0.0, 1.0, "unit_0001"), "text_zh": "第一句"},
        {**unit(2.0, 3.0, "unit_0002"), "text_zh": "第二句"},
    ]
    clips = {"第一句": torch.full((4800,), 0.2), "第二句": torch.full((7200,), 0.3)}
    monkeypatch.setattr(tts, "_synth_clip", lambda model, text, sr, **kwargs: clips[text].clone())
    result = tts.run_natural_units(
        object(), units, sr,
        synth_kwargs={}, peak_fix_threshold=2.0, peak_fix_retries=0,
        pause_policy={"ratio": 0.40, "min_seconds": 0.30, "max_seconds": 1.20},
        splice_policy={"fade_ms": 8, "noise_floor": 0.0001},
    )
    arr = result["output"].numpy()
    assert result["pauses"][0]["pause_seconds"] == 0.3
    assert result["output"].numel() == 4800 + 7200 + 7200
    for seam in (4800, 12000, 19200):
        window = arr[max(0, seam - 192):min(arr.size, seam + 192)]
        assert np.max(np.abs(window)) > 0.0
    # No 150ms pure-zero window remains anywhere in the concatenated output.
    zero = np.concatenate(([False], arr == 0, [False]))
    changes = np.diff(zero.astype(np.int8))
    starts = np.where(changes == 1)[0]
    ends = np.where(changes == -1)[0]
    assert all(int(end - start) < int(0.150 * sr) for start, end in zip(starts, ends))


def test_final_sample_duration_invariant_with_intra_insertion(tts):
    sr = 24000
    audio = torch.cat([torch.full((4800,), 0.2), torch.zeros((2400,)), torch.full((4800,), 0.3)])
    out, audit = tts.apply_intra_pauses(audio, sr, [{
        "source_gap_seconds": 0.5, "pause_seconds": 0.3, "relative_position": 0.5,
    }], policy())
    added = sum(int(round(row["applied_pause_seconds"] * sr)) for row in audit)
    natural = 2400
    expected = audio.numel() - natural + added
    assert out.numel() == expected
    assert out.numel() / sr == pytest.approx((audio.numel() - natural) / sr + 0.3)
