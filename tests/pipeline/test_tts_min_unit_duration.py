"""T-031: TTS unit minimum duration reuses the subtitle-gate key.

Short clips are padded at the tail with low-level noise crossfaded onto the
speech; the padding is counted in natural_samples/natural_duration and the WAV.
No source directories are written; fixtures live under tests/pipeline/.tmp/.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
import torch
import yaml

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "pipeline" / "config.yaml"
SR = 24000
MIN_SAMPLES = int(0.8 * SR)


def _config_with_gate(tmp_path, tts, *, gate=None, drop_gate=False,
                      drop_key=False, extra_stage2=None):
    data = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    stage2 = dict(data.get("stage2_dub") or {})
    if extra_stage2:
        stage2.update(extra_stage2)
    data["stage2_dub"] = stage2
    if drop_gate:
        data.pop("stage3_compress", None)
    elif gate is not None:
        data["stage3_compress"]["subtitle_gate"] = gate
    elif drop_key:
        data["stage3_compress"]["subtitle_gate"].pop("min_duration_seconds")
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def _synth_factory(tts, monkeypatch, samples, value=0.5):
    """Patch the low-level synth so _peak_fix stays real but needs no model."""
    calls = []

    def synth(model, text, sr, **kwargs):
        calls.append(text)
        return torch.full((samples,), value)

    monkeypatch.setattr(tts, "_synth_clip", synth)
    return calls


def _single_unit(tts):
    return tts.assign_unit_ids([
        {"source_start": 0.0, "source_end": 1.0, "text_zh": "短句"}])


def test_load_unit_min_duration_reads_only_subtitle_gate_key(tts):
    """下限唯一来源：stage3_compress.subtitle_gate.min_duration_seconds（=0.8）。"""
    text = (ROOT / "pipeline" / "subtitle_to_audio.py").read_text(encoding="utf-8")
    assert "stage2_dub.min_unit_duration_seconds" not in text
    cfg = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    assert "min_unit_duration_seconds" not in cfg["stage2_dub"]
    assert cfg["stage3_compress"]["subtitle_gate"]["min_duration_seconds"] == 0.8
    assert tts.load_unit_min_duration() == 0.8


@pytest.mark.parametrize("case", [
    "missing_file", "missing_stage3", "missing_gate", "missing_key",
    "string", "bool", "none", "nan", "inf", "negative", "zero",
])
def test_config_missing_or_invalid_min_duration_fails_before_model_load(
        tts, monkeypatch, tmp_path, case):
    """配置缺失/非法 → ValueError，不回退硬编码，也不加载模型。"""
    if case == "missing_file":
        path = tmp_path / "does-not-exist.yaml"
    elif case == "missing_stage3":
        path = _config_with_gate(tmp_path, tts, drop_gate=True)
    elif case == "missing_gate":
        path = _config_with_gate(tmp_path, tts, gate=[])
    elif case == "missing_key":
        path = _config_with_gate(tmp_path, tts, drop_key=True)
    else:
        values = {"string": "0.8", "bool": True, "none": None,
                  "nan": float("nan"), "inf": float("inf"),
                  "negative": -0.1, "zero": 0}
        path = _config_with_gate(tmp_path, tts, gate={"min_duration_seconds": values[case]})
    units = tmp_path / "units.json"
    units.write_text(json.dumps([{"start": 0, "end": 1, "text": "不改写"}]), encoding="utf-8")
    loads = []
    monkeypatch.setattr(tts, "_load_model", lambda _: loads.append(1))
    with pytest.raises(ValueError):
        tts.main(["--units", str(units), "--config", str(path),
                  "--output", str(tmp_path / "natural.wav")])
    assert loads == [] and not (tmp_path / "natural.wav").exists()


def test_no_second_min_duration_key_in_stage2(tts, tmp_path):
    """即使 stage2_dub 出现第二份下限键，load_unit_min_duration 也只读字幕门键。"""
    path = _config_with_gate(tmp_path, tts, extra_stage2={
        "min_unit_duration_seconds": 99})
    assert tts.load_unit_min_duration(str(path)) == 0.8


def _zero_runs(arr):
    lengths, run = [], 0
    for value in arr:
        if value == 0:
            run += 1
        elif run:
            lengths.append(run)
            run = 0
    if run:
        lengths.append(run)
    return lengths


def test_short_unit_is_padded_at_tail_without_hard_zero(tts, monkeypatch, tmp_path):
    """短单元补到 >=0.8s；尾部低电平底噪、无硬零 run、读音头逐样本不变。"""
    value = 0.5
    synth_calls = _synth_factory(tts, monkeypatch, 4800, value)
    clips_dir = tmp_path / "clips"
    result = tts.run_natural_units(
        object(), _single_unit(tts), SR, synth_kwargs={},
        peak_fix_threshold=1.0, peak_fix_retries=0, pause_seconds=0,
        min_unit_seconds=0.8, clips_dir=clips_dir)

    row = result["units"][0]
    assert result["output"].numel() == MIN_SAMPLES
    assert row["natural_samples"] == MIN_SAMPLES
    assert row["natural_duration"] == 0.8
    assert row["padded_tail_seconds"] == pytest.approx(0.6)
    assert row["min_duration_seconds"] == 0.8
    assert synth_calls == ["短句"]

    clip = tts.torchaudio.load(str(clips_dir / "000001.wav"))[0].squeeze(0)
    assert clip.numel() == row["natural_samples"]
    samples = clip.numpy()
    assert all(run < 2 for run in _zero_runs(samples)), "出现连续硬零"
    noise_floor = tts._splice_settings(None)["noise_floor"]
    tail = samples[4800:]
    assert tail.size == 14400 and float(np.abs(tail).max()) <= 2 * noise_floor
    fade = int(round(SR * 8 / 1000))
    assert np.array_equal(samples[:4800 - fade], np.full(4800 - fade, value, np.float32))


def test_unit_at_or_above_min_duration_is_returned_unchanged(tts):
    """≥0.8s 单元原对象原样返回，不补、不裁剪、不重采样。"""
    clip = torch.full((MIN_SAMPLES + 1,), 0.3)
    padded, added = tts.pad_unit_to_min_duration(
        clip, SR, 0.8, tts._splice_settings(None))
    assert padded is clip and added == 0
    assert padded.numel() == MIN_SAMPLES + 1


def test_padding_is_counted_in_natural_start_end_with_pause(tts, monkeypatch):
    """补足量进入自然起止时间轴，后续单元起点随之顺延。"""
    _synth_factory(tts, monkeypatch, 4800)
    units = tts.assign_unit_ids([
        {"source_start": 0.0, "source_end": 1.0, "text_zh": "第一句"},
        {"source_start": 2.0, "source_end": 3.0, "text_zh": "第二句"}])
    result = tts.run_natural_units(
        object(), units, SR, synth_kwargs={},
        peak_fix_threshold=1.0, peak_fix_retries=0, pause_seconds=0.1,
        min_unit_seconds=0.8)
    first, second = result["units"]
    assert first["natural_end"] - first["natural_start"] == pytest.approx(0.8)
    assert second["natural_start"] == pytest.approx(0.9)
    assert result["output"].numel() == MIN_SAMPLES * 2 + 2400
