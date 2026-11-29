"""T-011: new duration invariant against compress_map, never source duration."""
import hashlib
import json
import wave

import pytest

from loader import load_production
r = load_production("stage4_render")


def _probe(v=2.0, a=2.0, f=2.0):
    return {"format_duration": f, "video": {"duration": v, "width": 640,
            "height": 360, "fps": 25, "codec": "h264"},
            "audio": {"duration": a, "codec": "aac", "sample_rate": 48000,
                      "channels": 1}}


def test_duration_check_uses_map_end_and_all_ten_pairs():
    cfg = r.load_render_config()
    info = {"map_end": 2.0, "output_frame_seconds": 0.04, "fps": 25}
    wav_probe = _probe(a=2.0)
    wav_probe["audio"]["sample_rate"] = 24000
    result = r.check_duration_contract(
        wav_probe, _probe(), _probe(v=2.0), info, cfg)
    assert len(result["checks"]) == 10
    assert result["ok"]
    assert result["source_duration_compared"] is False
    assert result["audio_upsampled"] is True
    # The compressed input/container metadata may claim any duration; it is not
    # compared. Only the produced output container participates in the invariant.
    result2 = r.check_duration_contract(
        _probe(a=2.0), _probe(), _probe(v=2.0, f=100), info, cfg)
    assert result2["ok"]
    assert not r.check_duration_contract(
        _probe(a=2.0), _probe(f=100), _probe(v=2.0), info, cfg)["ok"]


def test_one_output_frame_tolerance_boundary():
    cfg = r.load_render_config()
    info = {"map_end": 2.0, "output_frame_seconds": 0.04, "fps": 25}
    assert r.check_duration_contract(
        _probe(a=2.04), _probe(v=2.04, f=2.0), _probe(v=2.0), info, cfg)["ok"]
    assert not r.check_duration_contract(
        _probe(a=2.05), _probe(v=2.05, f=2.0), _probe(v=2.0), info, cfg)["ok"]


def test_input_precheck_rejects_broken_upstream_timeline():
    cfg = r.load_render_config()
    info = {"map_end": 2.0, "output_frame_seconds": 0.04, "fps": 25}
    pre = r.check_input_timelines(_probe(v=2.2), _probe(a=2.0), info, 1)
    assert not pre["ok"]
    assert pre["source_duration_compared"] is False


def test_input_mismatch_is_controlled_discards_output_and_keeps_inputs(tmp_path):
    from loader import load_production
    c = load_production("stage3_compress")
    from media_fixtures import make_inputs

    inputs = make_inputs(tmp_path / "in", c.FFMPEG)
    c.compress(*inputs, tmp_path / "compress")
    video, audio, srt, cmap = [
        tmp_path / "compress" / name for name in
        ("compressed_silent.mp4", "final.wav", "bilingual.srt", "compress_map.json")]
    # Corrupt only a copy of final WAV: extend to 2.2s, outside one 25fps frame.
    with wave.open(str(audio)) as src:
        params = src.getparams()
        frames = src.readframes(src.getnframes())
    broken = tmp_path / "broken.wav"
    with wave.open(str(broken), "wb") as dst:
        dst.setparams(params)
        dst.writeframes(frames + b"\x00\x00" * 4800)
    retained = [video, broken, srt, cmap]
    before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in retained}
    out = tmp_path / "out" / "final.mp4"
    with pytest.raises(r.RenderError, match="输入时间轴"):
        r.render_video(str(video), str(broken), str(srt), str(out), compress_map=str(cmap),
                       work_dir=str(tmp_path / "work"))
    assert not out.exists()
    assert {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in retained} == before
    audit = json.loads((tmp_path / "work" / "render.audit.json").read_text(encoding="utf-8"))
    assert audit["status"] == "input_duration_mismatch"


def test_post_encode_duration_failure_discards_output_and_keeps_audit_inputs(
        monkeypatch, tmp_path):
    # Real sample does not reach this branch; force the post-encode validator to
    # report a bad output after real ffmpeg has produced the temporary MP4.
    from loader import load_production
    c = load_production("stage3_compress")
    from media_fixtures import make_inputs

    inputs = make_inputs(tmp_path / "in", c.FFMPEG)
    c.compress(*inputs, tmp_path / "compress")
    video, audio, srt, cmap = [
        tmp_path / "compress" / name for name in
        ("compressed_silent.mp4", "final.wav", "bilingual.srt", "compress_map.json")]
    retained = [video, audio, srt, cmap]
    before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in retained}
    real_check = r.check_duration_contract

    def failed_check(*args, **kwargs):
        result = real_check(*args, **kwargs)
        result["ok"] = False
        result["checks"].append({"check": "constructed_output_overrun", "ok": False})
        return result

    monkeypatch.setattr(r, "check_duration_contract", failed_check)
    out = tmp_path / "out" / "final.mp4"
    with pytest.raises(r.RenderError, match="成片已丢弃"):
        r.render_video(str(video), str(audio), str(srt), str(out), compress_map=str(cmap),
                       work_dir=str(tmp_path / "work"))
    assert not out.exists() and not (tmp_path / "out" / "final.mp4.tmp.mp4").exists()
    assert {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in retained} == before
    audit = json.loads((tmp_path / "work" / "render.audit.json").read_text(encoding="utf-8"))
    assert audit["status"] == "duration_check_failed"
    assert audit["inputs"]["final_wav"] == str(audio.resolve())
