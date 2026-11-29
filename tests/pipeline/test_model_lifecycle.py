"""T-008: explicit TTS/VAD release and cache clearing on normal/error paths."""
import json
import weakref

import numpy as np
import soundfile as sf
import torch

import inference


class FakeVad:
    def to(self, **kwargs):
        return self

    def eval(self):
        return self


def _prepare_vad(monkeypatch, tmp_path, fail=False):
    monkeypatch.setattr(inference, "SPLIT_DIR", tmp_path / "split")
    monkeypatch.setattr(inference, "_vad_params", lambda: {
        "sample_rate": 16000, "device": "cpu", "dtype": "float32",
        "threshold": 0.5, "min_speech_duration_ms": 250,
        "min_silence_duration_ms": 500, "speech_pad_ms": 200,
        "chunk_target_seconds": 60, "chunk_max_seconds": 100,
    })
    refs = []

    def load(**kwargs):
        model = FakeVad()
        refs.append(weakref.ref(model))
        return model

    monkeypatch.setattr(inference, "load_silero_vad", load)
    monkeypatch.setattr(inference, "detect_speech_intervals", lambda *a: [
        {"start": 0, "end": 8000}])
    monkeypatch.setattr(inference, "get_chunk_boundaries", lambda audio, *a, **k: (
        (_ for _ in ()).throw(RuntimeError("forced VAD failure")) if fail else [len(audio)]))
    releases = []
    monkeypatch.setattr(inference, "release_vad_cache", lambda: releases.append(1))
    return refs, releases


def test_vad_normal_path_releases_model_and_cache(monkeypatch, tmp_path):
    wav = tmp_path / "source.wav"
    sf.write(wav, np.ones(16000, dtype=np.float32), 16000)
    refs, releases = _prepare_vad(monkeypatch, tmp_path)
    chunks = inference.split_wav([wav])
    assert len(chunks) == 1
    assert releases == [1]
    assert refs[0]() is None
    saved = json.loads((tmp_path / "split" / "source" / "vad_intervals.json").read_text())
    assert saved["speech"] == [{"start": 0.0, "end": 0.5}]


def test_vad_exception_path_releases_model_and_cache(monkeypatch, tmp_path):
    wav = tmp_path / "source.wav"
    sf.write(wav, np.ones(16000, dtype=np.float32), 16000)
    refs, releases = _prepare_vad(monkeypatch, tmp_path, fail=True)
    try:
        inference.split_wav([wav])
        assert False, "forced exception must propagate"
    except RuntimeError as exc:
        assert "forced VAD failure" in str(exc)
    assert releases == [1]
    assert refs[0]() is None


def test_release_tts_model_removes_holder_and_clears_cuda(tts, monkeypatch):
    holder = {"model": object()}
    calls = []
    monkeypatch.setattr(tts.torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(tts.torch.cuda, "memory_allocated", lambda: 0)
    monkeypatch.setattr(tts.torch.cuda, "memory_reserved", lambda: 0)
    monkeypatch.setattr(tts.torch.cuda, "empty_cache", lambda: calls.append(1))
    tts.release_tts_model(holder)
    assert holder == {} and calls == [1]


def test_tts_main_releases_on_success_and_exception(tts, monkeypatch, tmp_path):
    units = tmp_path / "units.json"
    units.write_text(json.dumps([{"start": 0, "end": 1, "text": "x"}]), encoding="utf-8")
    monkeypatch.setattr(tts, "_load_model", lambda _: type("M", (), {"sample_rate": 24000})())
    monkeypatch.setattr(tts, "_resolve_voice", lambda args: ("unused", None))
    releases = []
    real_release = tts.release_tts_model
    monkeypatch.setattr(tts, "release_tts_model", lambda h: releases.append(1) or real_release(h))
    monkeypatch.setattr(tts, "_synth_clip", lambda *a, **k: torch.ones(100))
    assert tts.main(["--units", str(units), "--output", str(tmp_path / "ok.wav")]) == 0
    monkeypatch.setattr(tts, "_synth_clip", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    try:
        tts.main(["--units", str(units), "--output", str(tmp_path / "bad.wav")])
        assert False, "synthesis failure must propagate"
    except RuntimeError as exc:
        assert "boom" in str(exc)
    assert releases == [1, 1]
