"""T-008: stable unit IDs and overlap-based English aggregation from source SRT."""
import json


def test_english_is_collected_by_positive_source_overlap(tts, tmp_path):
    srt = tmp_path / "source.srt"
    srt.write_text(
        "1\n00:00:00,500 --> 00:00:01,500\nBefore\n之前\n\n"
        "2\n00:00:01,500 --> 00:00:02,500\nInside one\n单元一\n\n"
        "3\n00:00:02,500 --> 00:00:03,500\nShared boundary\n边界\n\n"
        "4\n00:00:04,000 --> 00:00:05,000\nSecond unit\n第二\n", encoding="utf-8")
    units = tts.assign_unit_ids([
        {"source_start": 2.0, "source_end": 5.0, "text_zh": "保留中文"},
        {"source_start": 0.5, "source_end": 1.5, "text_zh": "不改写"},
    ])
    # load_units performs the production stable source-order sort.
    units.sort(key=lambda u: u["source_start"])
    units = tts.assign_unit_ids(units)
    assert [u["unit_id"] for u in units] == ["unit_0001", "unit_0002"]
    assert tts.collect_english(units, tts.parse_srt_cues(srt)) == [
        "Before", "Inside one Shared boundary Second unit"]
    cues = tts.parse_srt_cues(srt)
    # Touching-only boundaries do not count as positive overlap.
    assert tts.collect_english(
        [{"source_start": 3.5, "source_end": 4.0}], cues) == [""]


def test_manifest_fields_and_audit_are_persisted(tts, monkeypatch, tmp_path):
    units = tmp_path / "units.json"
    source = tmp_path / "source.srt"
    vad = tmp_path / "source_vad.json"
    units.write_text(json.dumps({"units": [
        {"start": 0, "end": 2, "text": "中文一"},
        {"start": 3, "end": 5, "text": "中文二"},
    ]}, ensure_ascii=False), encoding="utf-8")
    source.write_text(
        "1\n00:00:00,000 --> 00:00:02,000\nEnglish one\n中文一\n\n"
        "2\n00:00:03,000 --> 00:00:05,000\nEnglish two\n中文二\n", encoding="utf-8")
    vad.write_text(json.dumps({"speech": [{"start": 0, "end": 5}],
                               "duration_seconds": 5}), encoding="utf-8")
    monkeypatch.setattr(tts, "_load_model", lambda _: types_model())
    monkeypatch.setattr(tts, "_resolve_voice", lambda args: ("unused.wav", None))
    monkeypatch.setattr(tts, "_synth_clip", lambda *a, **k: torch_ones())
    out = tmp_path / "natural.wav"
    assert tts.main([
        "--units", str(units), "--source-srt", str(source),
        "--vad-intervals", str(vad), "--output", str(out),
        "--voice", "default",
    ]) == 0
    manifest = json.loads((tmp_path / "natural.unit_manifest.json").read_text(encoding="utf-8"))
    required = {"unit_id", "source_start", "source_end", "natural_start",
                "natural_end", "natural_duration", "text_zh", "text_en"}
    assert manifest["schema_version"] == 1
    assert manifest["unit_count"] == 2
    assert all(required <= set(u) for u in manifest["units"])
    assert [u["unit_id"] for u in manifest["units"]] == ["unit_0001", "unit_0002"]
    assert [u["text_en"] for u in manifest["units"]] == ["English one", "English two"]
    assert [u["text_zh"] for u in manifest["units"]] == ["中文一", "中文二"]
    decisions = json.loads((tmp_path / "natural.tts_decisions.json").read_text(encoding="utf-8"))
    assert decisions["peaks"]["after_normalize"] == 0.7
    assert decisions["mode"] == "units"


def types_model():
    import types
    return types.SimpleNamespace(sample_rate=24000)


def torch_ones():
    import torch
    return torch.full((2400,), 0.4)
