"""T-025 formal acceptance for the frozen subtitle density/time hard gate."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import pytest

from loader import load_production
from media_fixtures import make_inputs

ROOT = Path(__file__).resolve().parents[2]
c = load_production("stage3_compress")
r = load_production("stage4_render")
RULES = dict(c.SUBTITLE_GATE_DEFAULTS)
ZH_ASCII_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9'’._+\-]*")


@pytest.fixture
def tmp_path():
    root = ROOT / "tests" / "pipeline" / ".tmp" / "t025"
    root.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="case-", dir=root))


def _entry(*, en="Short", zh="短句", start=0.0, end=2.0, unit_id="unit_0001"):
    return {
        "unit_id": unit_id, "start": start, "end": end,
        "out_start": start, "out_end": end,
        "natural_start": start, "natural_end": end,
        "text_en": en, "text_zh": zh,
        "unit": {"text_en": en, "text_zh": zh},
    }


def _row(*, start=0.0, end=4.0, natural_start=0.0, natural_end=4.0,
         en="Short", zh="短句", unit_id="unit_0001"):
    return {
        "unit_id": unit_id, "out_start": start, "out_end": end,
        "natural_start": natural_start, "natural_end": natural_end,
        "unit": {"text_en": en, "text_zh": zh},
    }


def _nonwhite(text):
    text = str(text).replace("\r\n", "\n").replace("\r", "\n")
    return "".join(ch for ch in text if not ch.isspace())


def _words(text, lang):
    text = str(text).replace("\r\n", "\n").replace("\r", "\n")
    return re.findall(r"\S+", text) if lang == "en" else ZH_ASCII_RE.findall(text)


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _assert_gate_metrics(cues, rules=RULES):
    assert cues
    min_ms = int(rules["min_duration_seconds"] * 1000)
    for cue in cues:
        en_lines = cue["text_en"].split("\n")
        zh_lines = cue["text_zh"].split("\n")
        assert en_lines and zh_lines
        assert all(line.strip() for line in en_lines + zh_lines)
        assert len(en_lines) <= rules["max_lines"]
        assert len(zh_lines) <= rules["max_lines"]
        assert all(len(line) <= rules["en_line_chars"] for line in en_lines)
        assert all(len(line) <= rules["zh_line_chars"] for line in zh_lines)
        assert c._timestamp_ms(cue["end"]) - c._timestamp_ms(cue["start"]) >= min_ms


def _parse_srt(path):
    text = Path(path).read_text(encoding="utf-8-sig").strip()
    result = []
    for expected_index, block in enumerate(text.split("\n\n") if text else [], 1):
        lines = block.splitlines()
        assert int(lines[0]) == expected_index
        start, end = lines[1].split(" --> ")
        result.append({"start": start, "end": end, "lines": lines[2:]})
    return result


def test_limits_english_42_passes_and_unsplittable_43_fails():
    cues = c.split_cue_entry(_entry(en="x" * 42, zh="中"), 25)
    assert len(cues) == 1 and len(cues[0]["text_en"]) == 42
    _assert_gate_metrics(cues)
    with pytest.raises(c.CompressError) as caught:
        c.split_cue_entry(_entry(en="x" * 43, zh="中"), 25)
    assert caught.value.code == "subtitle_gate_failed"
    assert any(v["language"] == "en" and v["reason"] == "line_too_long"
               and v["actual"] == 43 and v["limit"] == 42
               for v in caught.value.violations)


def test_limits_chinese_line_20_passes_and_21_fails():
    ok = c.split_cue_entry(_entry(en="OK", zh="中" * 20), 25)
    _assert_gate_metrics(ok)
    assert max(map(len, ok[0]["text_zh"].split("\n"))) == 20
    bad = _entry(en="OK", zh="中" * 21)
    violations = c._cue_violations(bad, 0, RULES)
    assert any(v["language"] == "zh" and v["reason"] == "line_too_long"
               and v["actual"] == 21 and v["limit"] == 20 for v in violations)
    with pytest.raises(c.CompressError) as caught:
        c.split_cue_entry(_entry(en="OK", zh="A" * 21), 25)
    assert any(v["language"] == "zh" and v["actual"] == 21 and v["limit"] == 20
               for v in caught.value.violations)


def test_limits_two_lines_pass_three_lines_fail_at_exact_800ms():
    ok = c.split_cue_entry(_entry(en="a\nb", zh="中\n文", end=0.8), 25)
    _assert_gate_metrics(ok)
    assert len(ok[0]["text_en"].split("\n")) == 2
    assert len(ok[0]["text_zh"].split("\n")) == 2
    with pytest.raises(c.CompressError) as caught:
        c.split_cue_entry(_entry(en="a\nb\nc", zh="中\n文\n字", end=0.8), 25)
    assert any(v["reason"] == "too_many_lines" and v["actual"] == 3 and v["limit"] == 2
               for v in caught.value.violations)


def test_limits_duration_800ms_passes_and_799ms_fails_on_srt_timestamps():
    ok = c.split_cue_entry(_entry(start=1.0, end=1.8), 25)
    assert c.fmt_ts(ok[0]["end"]) == "00:00:01,800"
    assert c._timestamp_ms(ok[0]["end"]) - c._timestamp_ms(ok[0]["start"]) == 800
    with pytest.raises(c.CompressError) as caught:
        c.split_cue_entry(_entry(start=1.0, end=1.799), 25)
    assert any(v["reason"] == "duration_too_short" and v["actual"] == 799
               and v["limit"] == 800 for v in caught.value.violations)


@pytest.mark.parametrize("section", [None, [], "42"])
def test_limits_config_section_must_be_an_object(section):
    with pytest.raises(c.CompressError) as caught:
        c.validate_subtitle_gate_config(section)
    assert caught.value.code == "subtitle_gate_failed"
    assert caught.value.violations[0]["reason"] == "invalid_type"


@pytest.mark.parametrize("key", sorted(RULES))
def test_limits_config_missing_key_is_controlled_failure(key):
    section = dict(RULES)
    del section[key]
    with pytest.raises(c.CompressError) as caught:
        c.validate_subtitle_gate_config(section)
    assert caught.value.code == "subtitle_gate_failed"
    assert any(v.get("key") == key and v["reason"] == "missing_key"
               for v in caught.value.violations)


@pytest.mark.parametrize("key,value", [
    ("en_line_chars", "42"), ("en_line_chars", 42.0), ("en_line_chars", True),
    ("zh_line_chars", None), ("max_lines", False),
    ("min_duration_seconds", "0.8"), ("min_duration_seconds", True),
    ("min_duration_seconds", float("nan")), ("min_duration_seconds", float("inf")),
])
def test_limits_config_rejects_wrong_types_and_nonfinite_values(key, value):
    section = dict(RULES)
    section[key] = value
    with pytest.raises(c.CompressError) as caught:
        c.validate_subtitle_gate_config(section)
    assert any(v.get("key") == key and v["reason"] in ("invalid_type", "relaxed_rule")
               for v in caught.value.violations)


@pytest.mark.parametrize("key,value", [
    ("en_line_chars", 43), ("zh_line_chars", 21), ("max_lines", 3),
    ("min_duration_seconds", 0.799), ("en_line_chars", 0), ("max_lines", -1),
])
def test_limits_config_rejects_relaxed_or_nonsensical_rules(key, value):
    section = dict(RULES)
    section[key] = value
    with pytest.raises(c.CompressError) as caught:
        c.validate_subtitle_gate_config(section)
    assert any(v.get("key") == key and v["reason"] == "relaxed_rule"
               for v in caught.value.violations)


def test_limits_config_accepts_only_stricter_rules():
    section = {"en_line_chars": 41, "zh_line_chars": 19, "max_lines": 1,
               "min_duration_seconds": 0.9}
    assert c.validate_subtitle_gate_config(section) == section
    with pytest.raises(c.CompressError):
        c.split_cue_entry(_entry(end=0.85), 25, rules=section)


@pytest.mark.parametrize("en", [
    "word" + " " * 38, " " * 38 + "word", "a" + " " * 40 + "b",
    "!" * 42, "1" * 42, "Ａ" * 42, "😀" * 42,
])
def test_unicode_spaces_punctuation_fullwidth_and_emoji_count_as_code_points(en):
    assert len(en) == 42
    cues = c.split_cue_entry(_entry(en=en, zh="中"), 25)
    assert cues[0]["text_en"] == en
    _assert_gate_metrics(cues)


@pytest.mark.parametrize("en", [
    "word" + " " * 39, " " * 39 + "word", "!" * 43, "1" * 43, "Ａ" * 43, "😀" * 43,
])
def test_unicode_whitespace_is_not_trimmed_folded_or_counted_as_utf16(en):
    assert len(en) == 43
    with pytest.raises(c.CompressError):
        c.split_cue_entry(_entry(en=en, zh="中"), 25)


def test_unicode_boundary_whitespace_may_move_only_without_changing_words():
    source = "a" + " " * 41 + "b"
    cues = c.split_cue_entry(_entry(en=source, zh="中"), 25)
    candidate = "".join(cue["text_en"] for cue in cues)
    assert _nonwhite(candidate) == "ab"
    assert _words(candidate, "en") == ["a", "b"]
    assert " " * 41 not in candidate
    _assert_gate_metrics(cues)


def test_unicode_combining_characters_are_not_normalized():
    decomposed = "e\u0301" * 21
    assert len(decomposed) == 42
    cues = c.split_cue_entry(_entry(en=decomposed, zh="中"), 25)
    assert cues[0]["text_en"] == decomposed
    assert _nonwhite(cues[0]["text_en"]) == decomposed
    with pytest.raises(c.CompressError):
        c.split_cue_entry(_entry(en=decomposed + "x", zh="中"), 25)


@pytest.mark.parametrize("newline", ["\r\n", "\r"])
def test_unicode_crlf_and_cr_normalize_to_lf_without_counting_newlines(newline):
    en = "a" * 21 + newline + "b" * 21
    zh = "中" * 10 + newline + "文" * 10
    cues = c.split_cue_entry(_entry(en=en, zh=zh), 25)
    assert "\r" not in cues[0]["text_en"] and "\r" not in cues[0]["text_zh"]
    assert [len(line) for line in cues[0]["text_en"].split("\n")] == [21, 21]
    assert [len(line) for line in cues[0]["text_zh"].split("\n")] == [10, 10]
    _assert_gate_metrics(cues)


@pytest.mark.parametrize("en,zh", [
    ("ok\n\nsure", "中文"), ("ok", "中\r\n\r\n文"),
    ("", "中文"), ("English", ""), ("   ", "中文"),
])
def test_unicode_blank_lines_and_missing_languages_fail(en, zh):
    with pytest.raises(c.CompressError) as caught:
        c.split_cue_entry(_entry(en=en, zh=zh), 25)
    assert any(v["reason"] == "blank_line_not_folded_or_trimmed"
               for v in caught.value.violations)


PAIRED_EN = (
    "The first sentence explains paired subtitle timing clearly. "
    "The second sentence preserves every original word."
)
PAIRED_ZH = "第一句解释配对字幕计时。第二句保留每个原始词。"


def test_pairing_sentence_boundaries_and_bilingual_zh_srt_stay_synchronized(tmp_path):
    row = _row(en=PAIRED_EN, zh=PAIRED_ZH)
    cues, audit = c.finalize_subtitles([row], final_duration=4.0, fps=25)
    assert len(cues) == 2
    _assert_gate_metrics(cues)
    assert _nonwhite(cues[0]["text_en"]) == _nonwhite(
        "The first sentence explains paired subtitle timing clearly.")
    assert _nonwhite(cues[1]["text_en"]) == _nonwhite(
        "The second sentence preserves every original word.")
    assert _nonwhite(cues[0]["text_zh"]) == "第一句解释配对字幕计时。"
    assert _nonwhite(cues[1]["text_zh"]) == "第二句保留每个原始词。"
    assert [cue["unit_id"] for cue in cues] == ["unit_0001", "unit_0001"]

    zh_path, bi_path = tmp_path / "zh.srt", tmp_path / "bilingual.srt"
    c.write_srt(str(zh_path), cues)
    c.write_srt(str(bi_path), cues, bilingual=True)
    zh_srt, bi_srt = _parse_srt(zh_path), _parse_srt(bi_path)
    assert len(zh_srt) == len(bi_srt) == len(cues)
    for index, (zh_cue, bi_cue) in enumerate(zip(zh_srt, bi_srt)):
        assert (zh_cue["start"], zh_cue["end"]) == (bi_cue["start"], bi_cue["end"])
        assert zh_cue["lines"] == cues[index]["text_zh"].split("\n")
        assert bi_cue["lines"] == (cues[index]["text_en"].split("\n")
                                   + cues[index]["text_zh"].split("\n"))
    hard_gate = audit["hard_gate"]
    assert hard_gate["paired"] is True
    assert hard_gate["order_preserved"] is True
    assert hard_gate["unit_spans_preserved"] is True
    assert [item["unit_id"] for item in hard_gate["cues"]] == ["unit_0001"] * 2


def test_pairing_multiunit_spans_are_contiguous_inside_and_keep_cross_unit_gap():
    rows = [
        _row(start=0, end=4, natural_start=0, natural_end=4,
             en=PAIRED_EN, zh=PAIRED_ZH, unit_id="unit_0001"),
        _row(start=5, end=9, natural_start=4, natural_end=8,
             en=PAIRED_EN, zh=PAIRED_ZH, unit_id="unit_0002"),
    ]
    cues, audit = c.finalize_subtitles(rows, final_duration=9.0, fps=25)
    assert [cue["unit_id"] for cue in cues] == ["unit_0001"] * 2 + ["unit_0002"] * 2
    groups = [[cue for cue in cues if cue["unit_id"] == uid]
              for uid in ("unit_0001", "unit_0002")]
    for group, start, end in zip(groups, (0.0, 5.0), (4.0, 9.0)):
        assert c._timestamp_ms(group[0]["start"]) == c._timestamp_ms(start)
        assert c._timestamp_ms(group[-1]["end"]) == c._timestamp_ms(end)
        for left, right in zip(group, group[1:]):
            assert c._timestamp_ms(left["end"]) == c._timestamp_ms(right["start"])
        assert all(c._timestamp_ms(start) <= c._timestamp_ms(cue["start"])
                   < c._timestamp_ms(cue["end"]) <= c._timestamp_ms(end)
                   for cue in group)
    assert c._timestamp_ms(groups[0][-1]["end"]) == 4000
    assert c._timestamp_ms(groups[1][0]["start"]) == 5000
    assert audit["hard_gate"]["order_preserved"] is True
    assert audit["all_ends_le_next_start"] is True


def test_pairing_nonwhitespace_and_word_sequences_are_not_duplicated_dropped_or_rewritten():
    en = (
        "E.g. API 3.5 and Wi-Fi stay intact. "
        "YouTube keeps every ASCII word and all punctuation!"
    )
    zh = "例如 API 3.5 和 Wi-Fi 保持完整。YouTube 保留每个 ASCII 词与标点！"
    row = _row(en=en, zh=zh)
    cues, audit = c.finalize_subtitles([row], final_duration=4.0, fps=25)
    assert len(cues) >= 2
    for lang, source in (("en", en), ("zh", zh)):
        candidate = "".join(cue["text_" + lang] for cue in cues)
        assert _nonwhite(candidate) == _nonwhite(source)
        source_words, candidate_words = [], []
        for cue in cues:
            candidate_words.extend(_words(cue["text_" + lang], lang))
        source_words = _words(source, lang)
        assert candidate_words == source_words
    joined_en = " ".join(cue["text_en"].replace("\n", " ") for cue in cues)
    assert "..." not in joined_en and "…" not in joined_en
    assert audit["hard_gate"]["text_preserved"] is True
    assert audit["hard_gate"]["violations"] == []


def test_invariants_success_audit_records_every_cue_and_empty_violations():
    cues, audit = c.finalize_subtitles(
        [_row(en=PAIRED_EN, zh=PAIRED_ZH)], final_duration=4.0, fps=25)
    hard_gate = audit["hard_gate"]
    required = {
        "status", "counting", "rules", "violations", "paired", "order_preserved",
        "text_preserved", "unit_spans_preserved", "audio_unchanged", "map_unchanged",
        "total_duration_unchanged",
    }
    assert required <= set(hard_gate)
    assert hard_gate["status"] == "passed"
    assert hard_gate["rules"] == RULES
    assert hard_gate["violations"] == []
    assert audit["readability"]["over_limit_cues"] == []
    assert all(hard_gate[key] is True for key in (
        "paired", "order_preserved", "text_preserved", "unit_spans_preserved",
        "audio_unchanged", "map_unchanged", "total_duration_unchanged"))
    counting = hard_gate["counting"]
    assert counting["unit"] == "unicode_code_points"
    assert counting["method"] == "python_len"
    assert counting["newline_normalization"] == "CRLF/CR -> LF"
    assert counting["duration"] == "integer_milliseconds"
    assert len(hard_gate["cues"]) == len(cues)
    for index, item in enumerate(hard_gate["cues"]):
        assert {"unit_id", "sub_cue_index", "start", "end", "duration_ms",
                "en_lines", "zh_lines", "en_line_lengths", "zh_line_lengths"} <= set(item)
        assert item["sub_cue_index"] == index
        assert item["duration_ms"] >= 800
        assert len(item["en_line_lengths"]) == item["en_lines"]
        assert len(item["zh_line_lengths"]) == item["zh_lines"]


def _timeline_projection(payload):
    return {
        "segments": payload["map"]["segments"],
        "units": [{key: row[key] for key in (
            "unit_id", "source_start", "source_end", "natural_start", "natural_end",
            "output_start", "output_end")} for row in payload["map"]["units"]],
        "total_output_duration": payload["map"]["total_output_duration"],
    }


def test_invariants_audio_map_spans_and_total_duration_match_pre_gate_baseline(tmp_path):
    inputs = make_inputs(tmp_path / "inputs", c.FFMPEG)
    video, manifest, vad_path, audio = inputs
    manifest_data = json.loads(manifest.read_text(encoding="utf-8"))
    manifest_data["units"][0].update(text_en=PAIRED_EN, text_zh=PAIRED_ZH)
    manifest.write_text(json.dumps(manifest_data, ensure_ascii=False), encoding="utf-8")
    cfg = c.load_compress_config()

    # Independent pre-gate baseline: this is exactly the map/audio work Compress
    # performs before finalize_subtitles, without disabling or relaxing the gate.
    probe = c.probe_media(video)
    fps = probe["video"]["fps"]
    man = c.load_manifest(manifest, probe["video"]["duration"])
    vad = c.load_vad(vad_path)
    motion = c.analyze_motion(video, cfg, fps=fps)
    baseline_map = c.build_compression_map(
        man["units"], probe["video"]["duration"], fps,
        vad["speech"], motion["motion_intervals"], cfg)
    assert baseline_map["pauses"] == []
    baseline_end = baseline_map["total_output_duration"]
    baseline_units = [{key: row[key] for key in (
        "unit_id", "src_start", "src_end", "natural_start", "natural_end",
        "out_start", "out_end")} for row in baseline_map["unit_rows"]]

    out = tmp_path / "compress"
    payload = c.compress(*inputs, out)
    projection = _timeline_projection(payload)
    assert projection["segments"] == baseline_map["segments"]
    assert projection["units"] == [{
        "unit_id": row["unit_id"], "source_start": row["src_start"],
        "source_end": row["src_end"], "natural_start": row["natural_start"],
        "natural_end": row["natural_end"], "output_start": row["out_start"],
        "output_end": row["out_end"],
    } for row in baseline_units]
    assert projection["total_output_duration"] == baseline_end
    assert payload["durations"]["map_end"] == pytest.approx(baseline_end, abs=1e-6)
    assert payload["durations"]["final_wav"] == pytest.approx(baseline_end, abs=1e-6)
    assert _sha256(audio) == _sha256(out / "final.wav")
    assert json.loads((out / "compress_map.json").read_text(encoding="utf-8")) == payload

    hard_gate = payload["checks"]["subtitles"]["hard_gate"]
    assert all(hard_gate[key] is True for key in (
        "paired", "order_preserved", "text_preserved", "unit_spans_preserved",
        "audio_unchanged", "map_unchanged", "total_duration_unchanged"))
    assert hard_gate["violations"] == []
    assert payload["checks"]["subtitles"]["readability"]["over_limit_cues"] == []
    assert payload["checks"]["subtitles"]["count"] == len(
        payload["checks"]["subtitles"]["hard_gate"]["cues"]) == 2

    rendered = r.render_video(
        str(out / "compressed_silent.mp4"), str(out / "final.wav"),
        str(out / "bilingual.srt"), str(tmp_path / "render" / "final.mp4"),
        compress_map=str(out / "compress_map.json"),
        work_dir=str(tmp_path / "render_work"))
    assert rendered["ok"] is True
    endpoints = [
        baseline_end, rendered["durations"]["final_wav_duration"],
        rendered["durations"]["output_durations"]["video"],
        rendered["durations"]["output_durations"]["audio"],
        rendered["durations"]["output_durations"]["container"],
    ]
    assert max(endpoints) - min(endpoints) <= payload["durations"]["output_frame_seconds"] + 1e-6
    assert all(value == pytest.approx(baseline_end, abs=0.04) for value in endpoints)


# ---------------------------------------------------------------------------
# Failure audit and CLI markers
# ---------------------------------------------------------------------------


def _short_inputs(root):
    return make_inputs(root, c.FFMPEG, duration=1.0, audio_duration=0.6,
                       natural_duration=0.6)


def test_failure_short_span_and_insufficient_time_capacity_raise_compress_error():
    with pytest.raises(c.CompressError) as short:
        c.split_cue_entry(_entry(end=0.799), 25)
    assert short.value.code == "subtitle_gate_failed"
    assert any(v["reason"] == "duration_too_short" and v["actual"] == 799
               for v in short.value.violations)

    long_en = ("The first complete sentence is deliberately over one cue capacity. "
               "The second complete sentence also cannot be discarded.")
    long_zh = "第一句故意超过单条容量。第二句也不能省略。"
    with pytest.raises(c.CompressError) as capacity:
        c.split_cue_entry(_entry(en=long_en, zh=long_zh, end=1.599), 25)
    assert capacity.value.code == "subtitle_gate_failed"
    assert any(v["reason"] == "text_capacity_exceeds_time_capacity"
               for v in capacity.value.violations)
    # Exact integer-millisecond capacity remains legal when two cues fit.
    cues = c.split_cue_entry(_entry(en=long_en, zh=long_zh, end=1.6), 25)
    assert len(cues) == 2
    _assert_gate_metrics(cues)


@pytest.mark.parametrize("en,zh,lang", [
    ("A" * 43, "中文", "en"),
    ("English", "ABCDEFGHIJKLMNOPQRSTU", "zh"),
])
def test_failure_unsplittable_words_are_not_split_or_shortened(en, zh, lang):
    with pytest.raises(c.CompressError) as caught:
        c.split_cue_entry(_entry(en=en, zh=zh, end=10), 25)
    assert caught.value.code == "subtitle_gate_failed"
    assert any(v["language"] == lang and v["reason"] == "line_too_long"
               for v in caught.value.violations)
    assert caught.value.candidate_cues
    assert _nonwhite(caught.value.candidate_cues[0]["text_" + lang]) == _nonwhite(
        en if lang == "en" else zh)


def test_failure_audit_is_complete_atomic_and_writes_no_final_outputs(tmp_path):
    inputs = _short_inputs(tmp_path / "inputs")
    out = tmp_path / "compress"
    with pytest.raises(c.CompressError) as caught:
        c.compress(*inputs, out)
    exc = caught.value
    assert exc.code == "subtitle_gate_failed"
    audit_path = Path(exc.audit_path)
    assert audit_path.is_absolute()
    assert audit_path == out.resolve() / "subtitle_gate_failure.json"
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    assert {"schema_version", "status", "stage", "error", "inputs", "rules",
            "frozen_units", "candidate_cues", "violations", "invariants"} <= set(audit)
    assert audit["schema_version"] == 1
    assert audit["status"] == "failed" and audit["stage"] == "compress"
    assert audit["error"]["code"] == "subtitle_gate_failed"
    assert audit["rules"] == RULES
    assert set(audit["inputs"]) == {"video", "manifest", "vad_intervals", "audio"}
    for key, path in zip(("video", "manifest", "vad_intervals", "audio"), inputs):
        assert Path(audit["inputs"][key]["path"]).resolve() == Path(path).resolve()
        assert audit["inputs"][key]["sha256"] == _sha256(path)
    assert len(audit["frozen_units"]) == 1
    frozen = audit["frozen_units"][0]
    assert frozen["span_ms"] == 600
    assert frozen["text_en"] == "English subtitle"
    assert frozen["text_zh"] == "这是中文字幕"
    assert audit["candidate_cues"]
    assert audit["violations"] == exc.violations
    for violation in audit["violations"]:
        assert {"unit_id", "language", "actual", "limit", "reason"} <= set(violation)
    assert all(audit["invariants"][key] is True for key in (
        "paired", "order_preserved", "text_preserved", "unit_spans_preserved",
        "audio_unchanged", "map_unchanged", "total_duration_unchanged"))
    for name in ("zh.srt", "bilingual.srt", "final.wav", "compressed_silent.mp4",
                 "compress_map.json"):
        assert not (out / name).exists(), name
    assert not list(out.rglob("*.tmp"))


def test_failure_invalid_config_is_audited_without_falling_back(tmp_path):
    inputs = make_inputs(tmp_path / "inputs", c.FFMPEG)
    cfg = c.load_compress_config()
    del cfg["subtitle_gate"]["max_lines"]
    out = tmp_path / "compress"
    with pytest.raises(c.CompressError) as caught:
        c.compress(*inputs, out, config=cfg)
    assert caught.value.code == "subtitle_gate_failed"
    audit = json.loads((out / "subtitle_gate_failure.json").read_text(encoding="utf-8"))
    assert "max_lines" not in audit["rules"]
    assert any(v.get("key") == "max_lines" and v["reason"] == "missing_key"
               for v in audit["violations"])
    assert not (out / "bilingual.srt").exists()


def test_cli_failure_stderr_first_json_middle_last_audit_and_nonzero(tmp_path):
    inputs = _short_inputs(tmp_path / "inputs")
    out = tmp_path / "compress"
    command = [
        sys.executable, str(ROOT / "pipeline" / "stage3_compress.py"),
        "--video", str(inputs[0]), "--manifest", str(inputs[1]),
        "--vad-intervals", str(inputs[2]), "--audio", str(inputs[3]),
        "--out-dir", str(out), "--config", str(ROOT / "pipeline" / "config.yaml"),
    ]
    result = subprocess.run(
        command, cwd=str(ROOT), capture_output=True, text=True, timeout=30,
        env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8"))
    assert result.returncode != 0
    assert result.stdout == ""
    lines = result.stderr.splitlines()
    assert lines[0] == "SUBTITLE_GATE_FAILED"
    assert lines[-1].startswith("SUBTITLE_GATE_FAILED audit=")
    audit_path = Path(lines[-1].split("audit=", 1)[1])
    assert audit_path.is_absolute()
    assert audit_path == out.resolve() / "subtitle_gate_failure.json"
    violations = json.loads(lines[1])
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    assert violations == audit["violations"]
    assert any(v["reason"] == "unit_span_below_min_duration" for v in violations)
    assert not (out / "zh.srt").exists()
    assert not (out / "bilingual.srt").exists()
    assert not (out / "final.wav").exists()
    assert not (out / "compressed_silent.mp4").exists()
