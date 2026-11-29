"""T-008: source Silero VAD and natural unit-placement intervals persist."""
import json

import inference


def test_asr_vad_payload_and_atomic_write(tmp_path):
    payload = inference.build_vad_intervals(
        [{"start": 1600, "end": 8000}, {"start": 8000, "end": 12000}],
        24000, 16000, tmp_path / "source.wav")
    assert payload["method"] == "silero_vad"
    assert payload["speech"] == [{"start": 0.1, "end": 0.75}]
    assert payload["silence"] == [{"start": 0.0, "end": 0.1},
                                    {"start": 0.75, "end": 1.5}]
    path = tmp_path / "nested" / "vad_intervals.json"
    inference.write_vad_intervals(path, payload)
    assert json.loads(path.read_text(encoding="utf-8")) == payload
    assert not path.with_suffix(".json.tmp").exists()


def test_natural_vad_contains_both_sides_and_complements(tts, tmp_path):
    source = {
        "method": "silero_vad", "audio": "source.wav", "sample_rate": 16000,
        "duration_seconds": 10.0,
        "speech": [{"start": 1.0, "end": 3.0}],
        "silence": [{"start": 0.0, "end": 1.0}, {"start": 3.0, "end": 10.0}],
    }
    source_path = tmp_path / "source.json"
    source_path.write_text(json.dumps(source), encoding="utf-8")
    loaded = tts.load_source_vad(source_path)
    payload = tts.build_vad_intervals(
        [{"start": 0.0, "end": 1.2}, {"start": 1.5, "end": 2.0}],
        2.0, 24000, tmp_path / "natural.wav", source_vad=loaded)
    assert payload["schema_version"] == 1
    assert payload["source"]["method"] == "silero_vad"
    assert payload["source"]["speech"] == [{"start": 1.0, "end": 3.0}]
    assert payload["natural"]["method"] == "unit_placement"
    assert payload["natural"]["speech"][-1] == {"start": 1.5, "end": 2.0}
    assert payload["natural"]["silence"] == [
        {"start": 1.2, "end": 1.5}]
