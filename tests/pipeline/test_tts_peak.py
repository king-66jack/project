"""T-026: conservative peak retry policy, validation and whole-program gain."""
import json
from pathlib import Path

import pytest
import torch
import yaml


ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "pipeline" / "config.yaml"


def _repo_config(tts):
    return tts.load_dub_config(str(CONFIG))


def _units(tts, *texts):
    return tts.assign_unit_ids([
        {"source_start": float(index), "source_end": float(index + 1), "text_zh": text}
        for index, text in enumerate(texts)
    ])


def _write_config(tmp_path, tts):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"stage2_dub": dict(_repo_config(tts))}),
                    encoding="utf-8")
    return path


def _assert_config_fails_before_model_load(tts, monkeypatch, tmp_path, config_path):
    units = tmp_path / "units.json"
    units.write_text(json.dumps([{"start": 0, "end": 1, "text": "不改写"}]),
                     encoding="utf-8")
    output = tmp_path / "natural.wav"
    loads = []
    monkeypatch.setattr(tts, "_load_model", lambda _: loads.append(1))
    with pytest.raises(ValueError):
        tts.main(["--units", str(units), "--config", str(config_path),
                  "--output", str(output)])
    assert loads == []
    assert not output.exists()


def test_repository_config_freezes_t026_peak_policy(tts):
    cfg = _repo_config(tts)
    # T-053：模型自然峰值≈0.990，阈值收紧到 0.995，旧 0.95 等于每次都重试
    assert cfg["peak_fix_threshold"] == 0.995
    assert cfg["peak_fix_retries"] == 1
    assert cfg["peak_target"] == 0.7


@pytest.mark.parametrize("initial,expected_calls,expected_attempts,expected_trace", [
    (0.9, 1, 0, [0.9]),       # peak_target=0.7 is not the retry threshold
    (0.95, 1, 0, [0.95]),     # equality does not retry
    (0.9501, 2, 1, [0.9501, 0.4]),  # just above the threshold retries once
])
def test_peak_threshold_boundary(tts, monkeypatch, initial, expected_calls,
                                 expected_attempts, expected_trace):
    outputs = [torch.full((1000,), initial, dtype=torch.float64),
               torch.full((1000,), 0.4, dtype=torch.float64)]
    calls = []

    def synth(model, text, sr, **kwargs):
        calls.append((model, text, sr, kwargs))
        return outputs[len(calls) - 1].clone()

    monkeypatch.setattr(tts, "_synth_clip", synth)
    clip, attempts, trace = tts._peak_fix(
        object(), "unchanged", 24000, {"instruct": "same"},
        peak_fix_threshold=0.95, peak_fix_retries=1)
    assert len(calls) == expected_calls
    assert attempts == expected_attempts
    assert trace == expected_trace
    assert len(trace) == expected_calls
    assert torch.equal(clip, outputs[expected_calls - 1])
    assert all(call[1] == "unchanged" and call[3] == {"instruct": "same"}
               for call in calls)


@pytest.mark.parametrize("initial_peak,retry_peak,selected_index", [
    (1.2, 0.8, 1),   # lower retry replaces the initial take
    (0.96, 0.99, 0),  # higher retry keeps the initial take and still stops
    (1.2, 1.2, 0),   # exact tie keeps the first take
])
def test_lowest_take_wins_and_one_retry_is_final(tts, monkeypatch,
                                                 initial_peak, retry_peak, selected_index):
    outputs = [torch.full((11,), initial_peak), torch.full((13,), retry_peak),
               torch.full((17,), 0.1)]
    calls = []

    def synth(*args, **kwargs):
        calls.append((args, kwargs))
        return outputs[len(calls) - 1]

    monkeypatch.setattr(tts, "_synth_clip", synth)
    clip, attempts, trace = tts._peak_fix(
        object(), "x", 24000, {}, peak_fix_threshold=0.95, peak_fix_retries=1)
    assert len(calls) == 2  # the third, lower output must never be requested
    assert attempts == 1
    assert trace == [initial_peak, retry_peak]
    assert torch.equal(clip, outputs[selected_index])


def test_each_unit_has_an_independent_retry_budget(tts, monkeypatch):
    sequences = {
        "第一句": [1.2, 0.6],
        "第二句": [0.96, 0.91],  # still over threshold after its own retry
        "第三句": [0.95],
    }
    calls = []

    def synth(model, text, sr, **kwargs):
        calls.append(text)
        return torch.full((100,), sequences[text][calls.count(text) - 1])

    monkeypatch.setattr(tts, "_synth_clip", synth)
    result = tts.run_natural_units(
        object(), _units(tts, *sequences), 24000, synth_kwargs={},
        peak_fix_threshold=0.95, peak_fix_retries=1, pause_seconds=0)
    rows = result["units"]
    assert {text: calls.count(text) for text in sequences} == {
        "第一句": 2, "第二句": 2, "第三句": 1}
    assert [row["peak_fix_attempts"] for row in rows] == [1, 1, 0]
    assert [row["peak_trace"] for row in rows] == [
        [1.2, 0.6], [0.96, 0.91], [0.95]]
    assert [row["peak_natural"] for row in rows] == [0.6, 0.91, 0.95]
    assert result["output"].numel() == 300


@pytest.mark.parametrize("case", [
    "missing_file", "missing_section", "non_mapping_section",
    "missing_peak_fix_threshold", "missing_peak_target", "missing_peak_fix_retries",
])
def test_invalid_config_structure_fails_before_model_load(tts, monkeypatch, tmp_path, case):
    if case == "missing_file":
        config_path = tmp_path / "does-not-exist.yaml"
    else:
        config_path = _write_config(tmp_path, tts)
        data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        if case == "missing_section":
            data.pop("stage2_dub")
        elif case == "non_mapping_section":
            data["stage2_dub"] = []
        else:
            data["stage2_dub"].pop(case.removeprefix("missing_"))
        config_path.write_text(yaml.safe_dump(data), encoding="utf-8")
    _assert_config_fails_before_model_load(tts, monkeypatch, tmp_path, config_path)


@pytest.mark.parametrize("key,value", [
    *[(key, value) for key in ("peak_fix_threshold", "peak_target")
      for value in (True, False, "0.95", None, float("nan"), float("inf"),
                    float("-inf"), 0, -0.1, 1.01)],
    ("peak_fix_retries", True),
    ("peak_fix_retries", False),
    ("peak_fix_retries", 1.0),
    ("peak_fix_retries", "1"),
    ("peak_fix_retries", None),
    ("peak_fix_retries", -1),
])
def test_invalid_config_values_fail_before_model_load(tts, monkeypatch, tmp_path,
                                                      key, value):
    config_path = _write_config(tmp_path, tts)
    data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    data["stage2_dub"][key] = value
    config_path.write_text(yaml.safe_dump(data), encoding="utf-8")
    _assert_config_fails_before_model_load(tts, monkeypatch, tmp_path, config_path)


def test_config_rejects_target_above_threshold_before_model_load(tts, monkeypatch, tmp_path):
    config_path = _write_config(tmp_path, tts)
    data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    data["stage2_dub"]["peak_target"] = 0.96
    config_path.write_text(yaml.safe_dump(data), encoding="utf-8")
    _assert_config_fails_before_model_load(tts, monkeypatch, tmp_path, config_path)


@pytest.mark.parametrize("threshold,target,retries", [(1, 1, 0), (0.95, 0.7, 1)])
def test_config_accepts_inclusive_valid_boundaries(tts, tmp_path, threshold, target, retries):
    config_path = _write_config(tmp_path, tts)
    data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    data["stage2_dub"].update(peak_fix_threshold=threshold, peak_target=target,
                              peak_fix_retries=retries)
    config_path.write_text(yaml.safe_dump(data), encoding="utf-8")
    cfg = tts.load_dub_config(str(config_path))
    assert (cfg["peak_fix_threshold"], cfg["peak_target"], cfg["peak_fix_retries"]) == (
        threshold, target, retries)


def test_normalize_once_with_shared_gain_preserves_samples_and_true_decisions(
        tts, monkeypatch, tmp_path):
    units = tmp_path / "units.json"
    units.write_text(json.dumps([
        {"start": 0, "end": 1, "text": "第一句"},
        {"start": 1, "end": 2, "text": "第二句"},
    ], ensure_ascii=False), encoding="utf-8")
    outputs = [torch.full((2400,), 1.2), torch.full((3600,), 0.8),
               torch.full((1200,), 0.5)]
    calls = []

    def synth(model, text, sr, **kwargs):
        calls.append(text)
        return outputs[len(calls) - 1].clone()

    monkeypatch.setattr(tts, "_load_model", lambda _: type("M", (), {"sample_rate": 24000})())
    monkeypatch.setattr(tts, "_resolve_voice", lambda args: ("unused.wav", None))
    monkeypatch.setattr(tts, "_synth_clip", synth)
    normalize_calls = []
    real_normalize = tts.normalize_peak

    def normalize_spy(audio, target):
        normalized, gain = real_normalize(audio, target)
        normalize_calls.append((audio.clone(), normalized.clone(), target, gain))
        return normalized, gain

    monkeypatch.setattr(tts, "normalize_peak", normalize_spy)
    output = tmp_path / "natural.wav"
    clips = tmp_path / "clips"
    assert tts.main(["--units", str(units), "--output", str(output), "--pause", "0",
                     "--clips-dir", str(clips)]) == 0

    assert calls == ["第一句", "第一句", "第二句"]
    assert len(normalize_calls) == 1
    before, normalized, target, gain = normalize_calls[0]
    assert target == 0.7
    assert before.numel() == normalized.numel() == 38400
    assert tts.peak_of(before) == pytest.approx(0.8)
    assert gain == pytest.approx(0.7 / 0.8)
    assert torch.allclose(normalized, before * gain)
    saved = tts.torchaudio.load(str(output))[0].squeeze(0)
    assert saved.numel() == 38400
    assert torch.allclose(saved, normalized)
    assert tts.peak_of(saved) == pytest.approx(0.7, abs=1e-6)

    # Per-unit clips remain raw: no per-unit/per-take normalization to 0.7.
    clip_peaks = [tts.peak_of(tts.torchaudio.load(str(path))[0])
                  for path in sorted(clips.glob("*.wav"))]
    assert clip_peaks == pytest.approx([0.8, 0.5])

    manifest = json.loads((tmp_path / "natural.unit_manifest.json").read_text(encoding="utf-8"))
    assert manifest["sample_rate"] == 24000
    assert manifest["natural_duration"] == 1.6
    assert manifest["unit_min_duration_seconds"] == 0.8
    assert [row["natural_samples"] for row in manifest["units"]] == [19200, 19200]
    assert [row["natural_duration"] for row in manifest["units"]] == [0.8, 0.8]
    assert [row["padded_tail_seconds"] for row in manifest["units"]] == [0.65, 0.75]
    assert [row["text_zh"] for row in manifest["units"]] == ["第一句", "第二句"]

    decisions = json.loads((tmp_path / "natural.tts_decisions.json").read_text(encoding="utf-8"))
    # T-053：decisions 记录实际生效配置，生产值已回填 0.995
    assert decisions["config"] == {
        "peak_fix_threshold": 0.995, "peak_target": 0.7, "peak_fix_retries": 1}
    assert decisions["unit_min_duration"] == {
        "source": "stage3_compress.subtitle_gate.min_duration_seconds",
        "seconds": 0.8, "padded_units": 2, "padded_seconds": 1.4}
    assert decisions["peak_trace"] == {"unit_0001": [1.2, 0.8], "unit_0002": [0.5]}
    assert [row["peak_fix_attempts"] for row in decisions["units"]] == [1, 0]
    assert decisions["summary"]["peak_fix_attempts"] == 1
    assert decisions["summary"]["natural_duration"] == 1.6
    assert decisions["peaks"]["before_normalize"] == pytest.approx(0.8)
    assert decisions["peaks"]["after_normalize"] == pytest.approx(0.7)
    assert decisions["peaks"]["gain"] == pytest.approx(gain, abs=5e-5)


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
