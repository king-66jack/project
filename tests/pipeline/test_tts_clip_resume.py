"""T-054: unit-level clip resume via `<clips_dir>/manifest.json` fingerprints.

All model/synthesis calls are monkeypatched; the timeline, padding, peak retry,
normalization and manifest logic under test is the real production code.
"""
import json

import pytest
import torch


def _write_units(path, texts):
    rows = [
        {"start": float(index), "end": float(index + 1), "text": text}
        for index, text in enumerate(texts)
    ]
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    return path


def _install_fake(tts, monkeypatch, prompt_wav="unused.wav"):
    """Deterministic fake synth; returns the list of synthesized texts."""
    calls = []

    def synth(model, text, sr, **kwargs):
        calls.append(text)
        amplitude = 0.1 * (len(text) % 5 + 1)
        return torch.full((1200 + 100 * len(text),), amplitude, dtype=torch.float32)

    monkeypatch.setattr(tts, "_load_model",
                        lambda _: type("M", (), {"sample_rate": 24000})())
    monkeypatch.setattr(tts, "_resolve_voice", lambda args: (prompt_wav, None))
    monkeypatch.setattr(tts, "_synth_clip", synth)
    return calls


def _run(tts, tmp_path, units_path, output, clips_dir=None, extra=()):
    argv = ["--units", str(units_path), "--output", str(output)]
    if clips_dir is not None:
        argv += ["--clips-dir", str(clips_dir)]
    argv += list(extra)
    assert tts.main(argv) == 0
    return output


def _manifest(clips_dir):
    return json.loads((clips_dir / "manifest.json").read_text(encoding="utf-8"))


def _load(tts, path):
    return tts.torchaudio.load(str(path))[0].squeeze(0)


def test_first_run_writes_manifest_and_clips(tts, monkeypatch, tmp_path):
    calls = _install_fake(tts, monkeypatch)
    units = _write_units(tmp_path / "units.json", ["第一句", "第二句"])
    clips = tmp_path / "clips"
    _run(tts, tmp_path, units, tmp_path / "natural.wav", clips)

    assert calls == ["第一句", "第二句"]
    payload = _manifest(clips)
    assert payload["schema_version"] == 1
    assert payload["fingerprint_version"] == 1
    assert payload["sr"] == 24000
    assert sorted(payload["units"]) == ["unit_0001", "unit_0002"]
    assert [payload["units"][key]["clip"] for key in sorted(payload["units"])] == [
        "000001.wav", "000002.wav"]
    assert sorted(path.name for path in clips.glob("*.wav")) == [
        "000001.wav", "000002.wav"]
    # 原子写：临时文件不得残留
    assert not (clips / "manifest.json.tmp").exists()
    entry = payload["units"]["unit_0001"]
    assert len(entry["fingerprint"]) == 64
    assert entry["record"]["text_zh"] == "第一句"
    # natural_* 时间派生字段不入清单，续跑时按 cursor 重算
    assert not ({"natural_start", "natural_end", "natural_samples",
                 "natural_duration"} & set(entry["record"]))


def test_rerun_skips_every_unit_and_is_sample_identical(
        tts, monkeypatch, tmp_path, capsys):
    calls = _install_fake(tts, monkeypatch)
    units = _write_units(tmp_path / "units.json", ["第一句", "第二句"])
    clips = tmp_path / "clips"
    first = _run(tts, tmp_path, units, tmp_path / "first.wav", clips)
    first_manifest = json.loads(
        (tmp_path / "first.unit_manifest.json").read_text(encoding="utf-8"))
    first_decisions = json.loads(
        (tmp_path / "first.tts_decisions.json").read_text(encoding="utf-8"))
    assert len(calls) == 2

    capsys.readouterr()
    second = _run(tts, tmp_path, units, tmp_path / "second.wav", clips)
    stdout = capsys.readouterr().out
    assert calls == ["第一句", "第二句"]  # 零次新合成
    assert "skipped (clip 000001.wav)" in stdout
    assert "skipped (clip 000002.wav)" in stdout

    assert torch.equal(_load(tts, first), _load(tts, second))
    second_manifest = json.loads(
        (tmp_path / "second.unit_manifest.json").read_text(encoding="utf-8"))
    second_decisions = json.loads(
        (tmp_path / "second.tts_decisions.json").read_text(encoding="utf-8"))
    # 除输出绝对路径外字段级一致
    first_manifest.pop("audio")
    first_manifest.pop("srt")
    second_manifest.pop("audio")
    second_manifest.pop("srt")
    assert first_manifest == second_manifest
    assert first_decisions["units"] == second_decisions["units"]
    assert first_decisions["peak_trace"] == second_decisions["peak_trace"]
    assert first_decisions["peaks"] == second_decisions["peaks"]


def test_fingerprint_mismatch_resynths_only_that_unit(
        tts, monkeypatch, tmp_path, capsys):
    calls = _install_fake(tts, monkeypatch)
    clips = tmp_path / "clips"
    units = _write_units(tmp_path / "units.json", ["第一句", "第二句"])
    _run(tts, tmp_path, units, tmp_path / "first.wav", clips)
    before = _manifest(clips)["units"]

    calls.clear()
    capsys.readouterr()
    _write_units(units, ["第一句", "第二句改了"])
    _run(tts, tmp_path, units, tmp_path / "second.wav", clips)
    stdout = capsys.readouterr().out
    after = _manifest(clips)["units"]

    assert calls == ["第二句改了"]
    assert "resynth (fingerprint mismatch)" in stdout
    assert after["unit_0001"]["fingerprint"] == before["unit_0001"]["fingerprint"]
    assert after["unit_0002"]["fingerprint"] != before["unit_0002"]["fingerprint"]


@pytest.mark.parametrize("payload", [
    "{not json",
    json.dumps({"schema_version": 2, "fingerprint_version": 1, "units": {}}),
    json.dumps({"schema_version": 1, "fingerprint_version": 99, "units": {}}),
])
def test_corrupt_manifest_falls_back_to_full_resynth(
        tts, monkeypatch, tmp_path, capsys, payload):
    calls = _install_fake(tts, monkeypatch)
    units = _write_units(tmp_path / "units.json", ["第一句", "第二句"])
    clips = tmp_path / "clips"
    clips.mkdir()
    (clips / "manifest.json").write_text(payload, encoding="utf-8")

    out = _run(tts, tmp_path, units, tmp_path / "natural.wav", clips)
    stdout = capsys.readouterr().out
    assert calls == ["第一句", "第二句"]
    assert "clips manifest 不可用" in stdout
    assert out.exists()
    # 坏清单被一次完整运行治愈为合法清单
    assert _manifest(clips)["schema_version"] == 1


def test_fresh_clips_flag_forces_full_resynth(tts, monkeypatch, tmp_path):
    calls = _install_fake(tts, monkeypatch)
    units = _write_units(tmp_path / "units.json", ["第一句", "第二句"])
    clips = tmp_path / "clips"
    _run(tts, tmp_path, units, tmp_path / "first.wav", clips)

    calls.clear()
    _run(tts, tmp_path, units, tmp_path / "second.wav", clips,
         extra=["--fresh-clips"])
    assert calls == ["第一句", "第二句"]
    assert sorted(_manifest(clips)["units"]) == ["unit_0001", "unit_0002"]


def test_missing_clip_wav_resynths_only_that_unit(tts, monkeypatch, tmp_path):
    calls = _install_fake(tts, monkeypatch)
    units = _write_units(tmp_path / "units.json", ["第一句", "第二句"])
    clips = tmp_path / "clips"
    _run(tts, tmp_path, units, tmp_path / "first.wav", clips)

    (clips / "000002.wav").unlink()
    calls.clear()
    _run(tts, tmp_path, units, tmp_path / "second.wav", clips)
    assert calls == ["第二句"]
    assert (clips / "000002.wav").exists()


def test_without_clips_dir_writes_no_manifest_and_same_audio(
        tts, monkeypatch, tmp_path):
    calls = _install_fake(tts, monkeypatch)
    units = _write_units(tmp_path / "units.json", ["第一句", "第二句"])
    clips = tmp_path / "clips"
    with_clips = _run(tts, tmp_path, units, tmp_path / "with.wav", clips)
    planned = len(calls)
    bare = tmp_path / "bare"
    bare.mkdir()
    without_clips = _run(tts, bare, units, bare / "without.wav")

    assert len(calls) == planned * 2  # 无清单可复用
    assert not (bare / "clips").exists()
    assert not (bare / "manifest.json").exists()
    assert torch.equal(_load(tts, with_clips), _load(tts, without_clips))


def test_pause_change_does_not_invalidate_fingerprint(tts, monkeypatch, tmp_path):
    calls = _install_fake(tts, monkeypatch)
    units = _write_units(tmp_path / "units.json", ["第一句", "第二句"])
    clips = tmp_path / "clips"
    _run(tts, tmp_path, units, tmp_path / "first.wav", clips,
         extra=["--pause", "0.5"])
    before = _manifest(clips)["units"]

    calls.clear()
    _run(tts, tmp_path, units, tmp_path / "second.wav", clips,
         extra=["--pause", "0.1"])
    assert calls == []
    assert _manifest(clips)["units"] == before


def test_voice_content_change_resynths_all_units(tts, monkeypatch, tmp_path):
    prompt = tmp_path / "prompt.wav"
    prompt.write_bytes(b"reference-voice-AAAA")
    calls = _install_fake(tts, monkeypatch, prompt_wav=str(prompt))
    units = _write_units(tmp_path / "units.json", ["第一句", "第二句"])
    clips = tmp_path / "clips"
    _run(tts, tmp_path, units, tmp_path / "first.wav", clips)
    before = _manifest(clips)["units"]

    prompt.write_bytes(b"reference-voice-BBBB")  # size 相同、内容不同
    calls.clear()
    _run(tts, tmp_path, units, tmp_path / "second.wav", clips)
    after = _manifest(clips)["units"]
    assert calls == ["第一句", "第二句"]
    assert all(after[key]["fingerprint"] != before[key]["fingerprint"]
               for key in before)


def test_skipped_units_keep_peak_attempts_trace_and_raw_clip_peak(
        tts, monkeypatch, tmp_path):
    """跳过路径必须回填首次的 peak_fix_attempts/peak_trace；clip 峰值 ≠ 0.7。"""
    takes = [torch.full((4800,), 2.0), torch.full((4800,), 0.5),
             torch.full((4800,), 0.3)]
    calls = []

    def synth(model, text, sr, **kwargs):
        calls.append(text)
        return takes[len(calls) - 1].clone()

    monkeypatch.setattr(tts, "_load_model",
                        lambda _: type("M", (), {"sample_rate": 24000})())
    monkeypatch.setattr(tts, "_resolve_voice", lambda args: ("unused.wav", None))
    monkeypatch.setattr(tts, "_synth_clip", synth)

    units = _write_units(tmp_path / "units.json", ["第一句", "第二句"])
    clips = tmp_path / "clips"
    _run(tts, tmp_path, units, tmp_path / "first.wav", clips)
    first_decisions = json.loads(
        (tmp_path / "first.tts_decisions.json").read_text(encoding="utf-8"))
    assert first_decisions["peak_trace"] == {"unit_0001": [2.0, 0.5],
                                            "unit_0002": [0.3]}

    calls.clear()
    _run(tts, tmp_path, units, tmp_path / "second.wav", clips)
    assert calls == []
    second_decisions = json.loads(
        (tmp_path / "second.tts_decisions.json").read_text(encoding="utf-8"))
    assert second_decisions["peak_trace"] == first_decisions["peak_trace"]
    assert [row["peak_fix_attempts"] for row in second_decisions["units"]] == [1, 0]
    # 归一仍只在拼接后的全片做一次：逐单元 clip 峰值不是 0.7
    peaks = [tts.peak_of(tts.torchaudio.load(str(path))[0])
             for path in sorted(clips.glob("*.wav"))]
    assert peaks == pytest.approx([0.5, 0.3])


def test_manifest_drops_entries_missing_from_current_units(
        tts, monkeypatch, tmp_path):
    calls = _install_fake(tts, monkeypatch)
    units = _write_units(tmp_path / "units.json", ["第一句", "第二句"])
    clips = tmp_path / "clips"
    _run(tts, tmp_path, units, tmp_path / "first.wav", clips)
    assert sorted(_manifest(clips)["units"]) == ["unit_0001", "unit_0002"]

    calls.clear()
    _write_units(units, ["第一句改了"])  # 只剩一个单元
    _run(tts, tmp_path, units, tmp_path / "second.wav", clips)
    assert calls == ["第一句改了"]
    assert sorted(_manifest(clips)["units"]) == ["unit_0001"]


def test_no_clip_resume_without_clips_dir_keeps_legacy_argv_shape(tts):
    """Runner argv 未变：解析器仍只要求 --units/--srt，--fresh-clips 默认关闭。"""
    args = tts.build_parser().parse_args(["--units", "u.json"])
    assert args.clips_dir is None
    assert args.fresh_clips is False


def test_fingerprint_tracks_effective_precision(tts, monkeypatch, tmp_path, capsys):
    """精度标志进指纹：实际生效精度变化（fp16 -> fp32 降级）→ 全部不命中。"""
    calls = _install_fake(tts, monkeypatch)
    monkeypatch.setattr(tts, "_effective_fp16", lambda requested: True)
    units = _write_units(tmp_path / "units.json", ["第一句", "第二句"])
    clips = tmp_path / "clips"
    _run(tts, tmp_path, units, tmp_path / "first.wav", clips)
    before = _manifest(clips)["units"]

    calls.clear()
    capsys.readouterr()
    monkeypatch.setattr(tts, "_effective_fp16", lambda requested: False)
    _run(tts, tmp_path, units, tmp_path / "second.wav", clips)
    stdout = capsys.readouterr().out
    after = _manifest(clips)["units"]

    assert calls == ["第一句", "第二句"]
    assert "resynth (fingerprint mismatch)" in stdout
    assert all(after[key]["fingerprint"] != before[key]["fingerprint"]
               for key in before)

    calls.clear()
    _run(tts, tmp_path, units, tmp_path / "third.wav", clips)
    assert calls == []  # 精度未再变化 → 仍可零合成续跑


def test_reordered_units_rename_clips_and_sync_manifest(
        tts, monkeypatch, tmp_path, capsys):
    """单元重排：旧条目 clip 名与新序号不符 → 改名 + 清单同步 + 逐采样一致。"""
    calls = _install_fake(tts, monkeypatch)
    units = _write_units(tmp_path / "units.json", ["第一句", "第二句"])
    clips = tmp_path / "clips"
    first = _run(tts, tmp_path, units, tmp_path / "first.wav", clips)
    payload = _manifest(clips)

    # 模拟上一轮顺序相反：两个单元的 clip 文件与序号已错位
    staged = tmp_path / "staged.wav"
    (clips / "000001.wav").rename(staged)
    (clips / "000002.wav").rename(clips / "000001.wav")
    staged.rename(clips / "000002.wav")
    payload["units"]["unit_0001"]["clip"] = "000002.wav"
    payload["units"]["unit_0002"]["clip"] = "000001.wav"
    payload["units"]["unit_0001"]["unit_index"] = 2
    payload["units"]["unit_0002"]["unit_index"] = 1
    (clips / "manifest.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    calls.clear()
    capsys.readouterr()
    second = _run(tts, tmp_path, units, tmp_path / "second.wav", clips)
    stdout = capsys.readouterr().out
    after = _manifest(clips)["units"]

    assert calls == []  # 指纹仍匹配 → 零次新合成
    assert "clips 重排" in stdout
    assert [after[key]["clip"] for key in sorted(after)] == [
        "000001.wav", "000002.wav"]
    assert [after[key]["unit_index"] for key in sorted(after)] == [1, 2]
    assert sorted(path.name for path in clips.glob("*.wav")) == [
        "000001.wav", "000002.wav"]  # 无临时文件残留
    assert torch.equal(_load(tts, first), _load(tts, second))
