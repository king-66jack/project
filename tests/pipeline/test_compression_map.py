"""T-012: frozen compression-map semantics, thresholds and boundary cases."""
import pytest

from loader import load_production
c = load_production("stage3_compress")


@pytest.fixture
def cfg():
    return c.load_compress_config()


def unit(uid, s0, s1, n0, n1):
    return {"unit_id": uid, "unit_index": int(uid[-4:]), "source_start": s0,
            "source_end": s1, "natural_start": n0, "natural_end": n1,
            "natural_duration": n1 - n0, "text_zh": "中", "text_en": "en"}


def test_approved_defaults_and_auditable_static_detection(cfg):
    for key, expected in c.APPROVED_DEFAULTS.items():
        assert cfg[key] == expected
    assert (cfg["frame_sample_fps"], cfg["static_ydif_threshold"],
            cfg["static_min_seconds"]) == (5, 0.05, 3.0)
    samples = ([{"t": i / 5, "ydif": 0.01} for i in range(20)] +
               [{"t": 4.0, "ydif": 0.2}, {"t": 4.2, "ydif": 0.01}])
    assert c.static_intervals_from_samples(samples, 0.05, 3, 5) == [
        {"start": 0.0, "end": 4.0}]
    assert c.static_intervals_from_samples(samples[:15], 0.05, 3, 5) == [
        {"start": 0.0, "end": 3.0}]


def test_motion_map_is_continuous_and_never_exceeds_limit(cfg):
    cmap = c.build_compression_map(
        [unit("unit_0001", 0, 8, 0, 2)], 8, 25,
        [{"start": 0, "end": 8}], [{"start": 0, "end": 8}], cfg)
    cursor = 0.0
    for seg in cmap["segments"]:
        assert seg["out_start"] == pytest.approx(cursor)
        assert seg["speed"] <= 1.2 + 1e-6
        cursor = seg["out_end"]
    assert cursor == pytest.approx(cmap["total_output_duration"])
    rows = c.assign_output_frames(cmap, cfg)
    assert all(r["effective_speed"] <= 1.2 + 1e-6 for r in rows if r["motion"])


def test_non_speech_motion_is_also_limited(cfg):
    cmap = c.build_compression_map(
        [unit("unit_0001", 0, 1, 0, 1), unit("unit_0002", 9, 10, 1.3, 2.3)],
        10, 25, [{"start": 0, "end": 1}, {"start": 9, "end": 10}],
        [{"start": 1, "end": 9}], cfg)
    gap = [s for s in cmap["segments"] if s["kind"] == c.NONSPEECH_MOTION]
    assert gap and all(s["speed"] <= 1.2 + 1e-6 for s in gap)


def test_blank_defaults_to_8x_when_audio_budget_allows(cfg):
    cmap = c.build_compression_map(
        [unit("unit_0001", 0, 1, 0, 1), unit("unit_0002", 9, 10, 1.3, 2.3)],
        10, 25, [{"start": 0, "end": 1}, {"start": 9, "end": 10}], [], cfg)
    blank = [s for s in cmap["segments"] if s["kind"] == c.BLANK]
    # 8 source seconds / 1 output second (0.3 gap + 0.7 dead-time absorption).
    assert blank and all(s["speed"] == pytest.approx(8) for s in blank)
    pieces = c.subdivide_region(1, 9, 25, [], [], 0)
    alloc = c.allocate_region(pieces, 1.0, cfg)
    assert alloc["outputs"]["blank"] == 1.0
    assert alloc["speeds"][c.BLANK] == 8.0


@pytest.mark.parametrize("seconds,cut_count", [(40, 1), (30, 1), (29, 0)])
def test_only_blank_at_least_30_seconds_is_cut(cfg, seconds, cut_count):
    end = 1 + seconds
    cmap = c.build_compression_map(
        [unit("unit_0001", 0, 1, 0, 1), unit("unit_0002", end, end + 1, 1.3, 2.3)],
        end + 1, 25, [{"start": 0, "end": 1}, {"start": end, "end": end + 1}],
        [], cfg)
    cuts = [x for x in cmap["cuts"] if x["kind"] == "long_blank_cut"]
    assert len(cuts) == cut_count
    if cuts:
        assert cuts[0]["kept_seconds"] <= 2.0 + 1e-6
        assert cuts[0]["blank_run_seconds"] >= 30


def test_longer_dubbing_allows_video_slowdown_below_one(cfg):
    cmap = c.build_compression_map(
        [unit("unit_0001", 0, 2, 0, 4)], 2, 25,
        [{"start": 0, "end": 2}], [], cfg)
    assert cmap["segments"][0]["kind"] == c.SPEECH_STATIC
    assert cmap["segments"][0]["speed"] == 0.5
    assert cmap["pauses"] == []


def test_motion_limit_pause_is_only_deficit_not_second_baseline(cfg):
    # 8s motion needs 6.6667s at 1.2x. Audio is 2s: insert only 4.6667s.
    cmap = c.build_compression_map(
        [unit("unit_0001", 0, 8, 0, 2)], 8, 25,
        [{"start": 0, "end": 8}], [{"start": 0, "end": 8}], cfg)
    assert len(cmap["pauses"]) == 1
    assert cmap["pauses"][0]["seconds"] == pytest.approx(8 / 1.2 - 2)
    assert cmap["pauses"][0]["seconds"] != pytest.approx(8 / 1.2 - 2 + 0.3)
    assert cmap["unit_rows"][0]["allocation"]["pause"] == pytest.approx(4.666667)


def test_limit_pause_appends_silence_without_stretching_natural_samples(cfg):
    import numpy as np

    natural = np.ones((48000, 1), dtype=np.float32)  # 2s at 24kHz
    final, pauses, tail = c.assemble_final_audio(natural, 24000, [{
        "natural_start": 0.0, "natural_end": 2.0,
        "pause_samples": round((8 / 1.2 - 2) * 24000),
    }])
    assert pauses == [pytest.approx(4.666667)]
    assert tail == 0
    assert np.array_equal(final[:48000], natural)
    assert np.count_nonzero(final[48000:]) == 0
    assert len(final) == round(8 / 1.2 * 24000)


def test_zero_source_gap_with_natural_gap_freezes_frame(cfg):
    # Lead 裁定：相邻单元首尾相接时，用上一帧承载已落盘的自然音频间隙。
    units = [unit("unit_0001", 0, 2, 0, 1),
             unit("unit_0002", 2, 4, 1.3, 2.3)]
    cmap = c.build_compression_map(
        units, 4, 25, [{"start": 0, "end": 4}], [], cfg)

    freeze_regions = [r for r in cmap["regions"] if r["region_kind"] == "freeze"]
    assert len(freeze_regions) == 1
    region = freeze_regions[0]
    assert region["frozen"] is True
    assert region["src_start"] == region["src_end"] == 2.0
    assert region["natural_start"] == 1.0
    assert region["natural_end"] == 1.3
    assert region["natural_gap_seconds"] == pytest.approx(0.3)
    assert region["budget"] == pytest.approx(0.3)
    assert region["allocation"]["speeds"][c.FROZEN] == 0.0
    assert region["pause_seconds"] == 0.0

    frozen_segments = [s for s in cmap["segments"] if s["kind"] == c.FROZEN]
    assert len(frozen_segments) == 1
    frozen = frozen_segments[0]
    assert frozen["region_kind"] == "freeze"
    assert frozen["frozen"] is True
    assert frozen["src_duration"] == 0.0
    assert frozen["src_start"] == frozen["src_end"] == 2.0
    assert frozen["speed"] == 0.0
    assert frozen["out_duration"] == pytest.approx(0.3)
    assert frozen["out_end"] - frozen["out_start"] == pytest.approx(0.3)
    assert cmap["pauses"] == []  # 间隙由主音频承担，不重复补静音。

    cursor = 0.0
    for seg in cmap["segments"]:
        assert seg["out_start"] == pytest.approx(cursor, abs=1e-6)
        assert seg["out_end"] > seg["out_start"]
        cursor = seg["out_end"]
    assert cursor == pytest.approx(cmap["total_output_duration"], abs=1e-6)
    assert cmap["total_output_duration"] == pytest.approx(
        units[-1]["natural_end"], abs=1e-6)
