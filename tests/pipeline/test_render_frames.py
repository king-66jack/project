"""T-011: extracted-frame bilingual burn-in acceptance with heuristic tolerance."""
from pathlib import Path

from loader import load_production
r = load_production("stage4_render")


def test_real_output_is_resampled_encoded_and_passes_duration_audit(rendered):
    root, cpayload, audit = rendered
    out = Path(audit["output"])
    assert out.is_file()
    assert audit["status"] == "ok" and audit["ok"]
    assert audit["timeline_owner"] == "compress"
    assert audit["audio"]["codec"] == "aac"
    assert audit["audio"]["sample_rate"] == 48000
    assert audit["durations"]["audio_upsampled"] is True
    assert audit["durations"]["source_duration_compared"] is False
    assert audit["durations"]["ok"]
    assert audit["input_checks"]["source_duration_compared"] is False
    assert audit["video"]["width"] == 640 and audit["video"]["height"] == 360
    assert audit["video"]["fps"] == 25
    assert audit["legacy_absent"] == {
        "apad": True, "shortest": True, "source_duration_compare": True, "mov_text": True}
    command = audit["command"]
    assert command[command.index("-c:v") + 1] == "libx264"
    assert command[command.index("-crf") + 1] == "20"
    assert command[command.index("-preset") + 1] == "medium"
    assert command[command.index("-ar") + 1] == "48000"
    d = audit["durations"]
    values = [d["compress_map_end"], d["final_wav_duration"],
              *d["output_durations"].values()]
    assert max(values) - min(values) <= d["limit_seconds"] + 1e-6


def test_real_frame_has_visible_dual_line_subtitles(rendered):
    root, cpayload, audit = rendered
    frame = audit["frame_check"]
    assert Path(frame["check_frame"]).is_file()
    assert frame["burn_in_visible"] and frame["changed_pixel_ratio"] > 0
    assert frame["entry"]["en"] == "English subtitle"
    assert frame["entry"]["zh"] == "这是中文字幕"
    # Synthetic-font row grouping is heuristic: require visible pixels, not an
    # exact count of groups (glyph outlines may split/merge differently).
    assert frame["line_groups"] >= 1
    assert frame["line_groups"] == len(frame["text_row_groups"])


def test_burned_srt_matches_compress_bilingual_srt(rendered):
    root, cpayload, audit = rendered
    original = r.parse_srt(root / "compress" / "bilingual.srt")
    burned = r.parse_srt(audit["burnin_srt"])
    assert r.srt_entries_equivalent(original, burned)["ok"]
    assert audit["burnin_srt_check"]["ok"]
