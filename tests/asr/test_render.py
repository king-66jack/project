"""pipeline.render 单测（M4a）：切片渲染（ARCHITECTURE §9.5）。

覆盖：切片恢复撇号/连字符/大小写、punct_after 追加到单元末尾、
间隙含空白断开 / 不含空白合并、fallback 词单独成单元（对齐器原文）、
replace 原子单元文本与时间继承 / delete 不产出 / 编辑边界不与两侧合并、
零时长词保留文本 + 全零时长单元继承相邻边界（+警告）、跨 chunk 拼接、
词流与 full.json 一致性校验与编辑覆盖防御（R12）。

全部 tmp_path 离线 fixture；不依赖网络/GPU/真实视频。
"""

import json
from pathlib import Path

import pytest

from pipeline.render import render_units


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_render_fixtures(alignment_dir: Path, refine_dir: Path, video: str,
                          chunks_spec, edits=None):
    """构造 render_units 的全部只读输入（full.json / chunk json /
    逐块标注 / edits.json），与 M2/M3 真实产物同构。

    chunks_spec: [{"words": [(token, punct_after), ...],
                   "matches": [...],        # 可选，默认全 exact
                   "seps": [...],           # 可选，词后分隔符，默认全 " "
                   "times": [(gs, ge), ...] # 可选，显式 global 时间
                  }]
    transcription = 连接 (token + punct_after + sep)；span 取 token 区间。
    """
    video_alignment = alignment_dir / video
    video_refine = refine_dir / video
    video_alignment.mkdir(parents=True)
    (video_refine / "chunks").mkdir(parents=True)

    all_words = []
    t = 0.0
    for k, spec in enumerate(chunks_spec, start=1):
        chunk_name = f"chunk_{k:04d}"
        n = len(spec["words"])
        chunk_matches = spec.get("matches") or ["exact"] * n
        chunk_seps = spec.get("seps") or [" "] * n
        chunk_times = spec.get("times")
        annotations = []
        chunk_words = []
        parts = []
        cursor = 0
        for wi, (token, punct) in enumerate(spec["words"]):
            if chunk_times is not None:
                gs, ge = chunk_times[wi]
                t = ge + 0.5
            else:
                gs, ge = t, t + 0.5
                t = ge + 0.5
            span = None if chunk_matches[wi] == "fallback" \
                else [cursor, cursor + len(token)]
            annotations.append({
                "idx": wi,
                "text": token,
                "asr_span": span,
                "punct_after": "" if chunk_matches[wi] == "fallback" else punct,
                "match": chunk_matches[wi],
                "sentence_id": None,
            })
            parts.append(token + punct)
            cursor += len(token) + len(punct) + len(chunk_seps[wi])
            chunk_words.append({
                "text": token,
                "start_time": gs,
                "end_time": ge,
                "global_start_time": gs,
                "global_end_time": ge,
            })
        transcription = "".join(
            part + sep for part, sep in zip(parts, chunk_seps))

        (video_alignment / f"{chunk_name}.json").write_text(json.dumps({
            "video_name": video,
            "chunk_name": chunk_name,
            "language": "en",
            "transcription": transcription,
            "chunk_start_seconds": 0.0,
            "words": chunk_words,
        }, ensure_ascii=False), encoding="utf-8")
        (video_refine / "chunks" / f"{chunk_name}.json").write_text(
            json.dumps({
                "video_name": video,
                "chunk_name": chunk_name,
                "annotations": annotations,
                "stats": {},
            }, ensure_ascii=False), encoding="utf-8")
        all_words.extend(chunk_words)

    (video_alignment / "full.json").write_text(json.dumps({
        "video_name": video,
        "language": "en",
        "words": all_words,
    }, ensure_ascii=False), encoding="utf-8")
    (video_refine / "edits.json").write_text(
        json.dumps(edits or [], ensure_ascii=False), encoding="utf-8")


def make_edit(op, span, text=None, source="llm", reason="test"):
    payload = {"op": op, "span": list(span), "source": source, "reason": reason}
    if text is not None:
        payload["text"] = text
    return payload


# ---------------------------------------------------------------------------
# 切片恢复与间隙规则（§9.5）
# ---------------------------------------------------------------------------


def test_slice_restores_punctuation_and_case(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    write_render_fixtures(alignment_dir, refine_dir, "vid", [{
        "words": [("We're", ""), ("using", ""), ("state-of-the-art", ""),
                  ("chips", ""), ("today", "."), ("Nice", ""), ("day", ".")],
    }])

    units = render_units("vid", alignment_dir=alignment_dir,
                         refine_dir=refine_dir)
    # 撇号 / 连字符 / 大小写由切片天然恢复；punct_after 追加到单元末尾
    assert [u.text for u in units] == [
        "We're", "using", "state-of-the-art", "chips", "today.", "Nice", "day."]
    assert [u.word_span for u in units] == [(k, k) for k in range(7)]
    assert all(not u.atomic for u in units)
    assert [u.start for u in units] == [float(k) for k in range(7)]
    assert [u.end for u in units] == [k + 0.5 for k in range(7)]


def test_gap_without_whitespace_merges(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    write_render_fixtures(alignment_dir, refine_dir, "vid", [{
        "words": [("hello", ","), ("world", ""), ("now", "")],
        "seps": ["", " ", " "],  # hello 与 world 之间无空白 -> 合并
    }])

    units = render_units("vid", alignment_dir=alignment_dir,
                         refine_dir=refine_dir)
    # 合并单元 text = transcription[首词 s : 末词 e]；组内词 punct_after
    # 已在切片内，不重复追加（hello 的 "," 只出现一次）
    assert [u.text for u in units] == ["hello,world", "now"]
    assert [u.word_span for u in units] == [(0, 1), (2, 2)]


def test_fallback_word_standalone_uses_aligner_text(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    write_render_fixtures(alignment_dir, refine_dir, "vid", [{
        "words": [("Verify", ""), ("the", ""), ("wibble", ""), ("now", ".")],
        "matches": ["exact", "exact", "fallback", "exact"],
    }])

    units = render_units("vid", alignment_dir=alignment_dir,
                         refine_dir=refine_dir)
    # fallback 词单独成单元：text = 对齐器原文（R5），不参与合并
    assert [u.text for u in units] == ["Verify", "the", "wibble", "now."]
    assert units[2].word_span == (2, 2)
    assert units[2].atomic is False
    assert (units[2].start, units[2].end) == (2.0, 2.5)


# ---------------------------------------------------------------------------
# 编辑处理（语义与 apply_edits 一致）
# ---------------------------------------------------------------------------


def test_replace_atomic_and_delete_span(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    write_render_fixtures(alignment_dir, refine_dir, "vid", [{
        "words": [("Okay", "."), ("um", ""), ("M", ""), ("T", ""),
                  ("U", ""), ("rocks", ".")],
    }], edits=[make_edit("delete", (1, 1), source="nlp"),
               make_edit("replace", (2, 4), text="MTU")])

    units = render_units("vid", alignment_dir=alignment_dir,
                         refine_dir=refine_dir)
    # delete 不产出；replace -> 原子单元（text=edit.text，时间继承首末词）
    assert [u.text for u in units] == ["Okay.", "MTU", "rocks."]
    assert [u.word_span for u in units] == [(0, 0), (2, 4), (5, 5)]
    assert [u.atomic for u in units] == [False, True, False]
    assert (units[1].start, units[1].end) == (2.0, 4.5)


def test_edit_boundary_not_gap_merged(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    write_render_fixtures(alignment_dir, refine_dir, "vid", [{
        "words": [("ab", ""), ("cd", ""), ("ef", "")],
        "seps": ["", "", ""],  # span 相邻无空白：无编辑时三者会合并
    }], edits=[make_edit("replace", (1, 1), text="CD")])

    units = render_units("vid", alignment_dir=alignment_dir,
                         refine_dir=refine_dir)
    # 原子单元不与两侧做间隙合并
    assert [u.text for u in units] == ["ab", "CD", "ef"]
    assert [u.word_span for u in units] == [(0, 0), (1, 1), (2, 2)]
    assert [u.atomic for u in units] == [False, True, False]


# ---------------------------------------------------------------------------
# 零时长（§9.5：min/max 自然跳过；全零时长继承相邻边界 + 警告）
# ---------------------------------------------------------------------------


def test_zero_duration_word_keeps_text_and_inherits(tmp_path, capsys):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    write_render_fixtures(alignment_dir, refine_dir, "vid", [{
        "words": [("alpha", ""), ("theta", ""), ("beta", "")],
        "times": [(10.0, 11.0), (11.0, 11.0), (11.5, 12.5)],
    }])

    units = render_units("vid", alignment_dir=alignment_dir,
                         refine_dir=refine_dir)
    # 零时长词文本保留在切片内；全零时长单元继承相邻边界 + 警告
    assert units[1].text == "theta"
    assert (units[1].start, units[1].end) == (11.0, 11.5)
    assert (units[0].start, units[0].end) == (10.0, 11.0)
    assert (units[2].start, units[2].end) == (11.5, 12.5)
    assert "全零时长" in capsys.readouterr().out


def test_zero_duration_fallback_inherits_neighbors(tmp_path, capsys):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    write_render_fixtures(alignment_dir, refine_dir, "vid", [{
        "words": [("alpha", ""), ("wibble", ""), ("beta", ".")],
        "matches": ["exact", "fallback", "exact"],
        "times": [(10.0, 11.0), (12.0, 12.0), (13.0, 14.0)],
    }])

    units = render_units("vid", alignment_dir=alignment_dir,
                         refine_dir=refine_dir)
    assert units[1].text == "wibble"  # fallback 单独成单元（对齐器原文）
    assert (units[1].start, units[1].end) == (11.0, 13.0)
    assert "全零时长" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# 跨 chunk 拼接与 R12 防御
# ---------------------------------------------------------------------------


def test_cross_chunk_concatenation(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    write_render_fixtures(alignment_dir, refine_dir, "vid", [
        {"words": [("Okay", "."), ("um", ""), ("Next", ".")]},
        {"words": [("Then", ""), ("we", ""), ("start", ".")]},
    ])

    units = render_units("vid", alignment_dir=alignment_dir,
                         refine_dir=refine_dir)
    assert [u.text for u in units] == [
        "Okay.", "um", "Next.", "Then", "we", "start."]
    # 全局词序连续：跨 chunk 拼接，word_span 连续编号
    assert [u.word_span for u in units] == [(k, k) for k in range(6)]
    assert (units[3].start, units[3].end) == (3.0, 3.5)


def test_misaligned_chunk_word_stream_raises(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    write_render_fixtures(alignment_dir, refine_dir, "vid", [
        {"words": [("a", ""), ("b", ""), ("c", "")]},
        {"words": [("d", ""), ("e", ""), ("f", "")]},
    ])
    # 破坏逐块标注对应的词流：与 full.json 全局词序不一致 -> 报错（R12）
    chunk_path = alignment_dir / "vid" / "chunk_0002.json"
    data = load_json(chunk_path)
    data["words"][0]["text"] = "corrupted"
    chunk_path.write_text(json.dumps(data, ensure_ascii=False),
                          encoding="utf-8")

    with pytest.raises(ValueError, match="全局词序不一致"):
        render_units("vid", alignment_dir=alignment_dir, refine_dir=refine_dir)


def test_missing_chunk_annotations_raises(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    write_render_fixtures(alignment_dir, refine_dir, "vid",
                          [{"words": [("a", ""), ("b", "")]}])
    (refine_dir / "vid" / "chunks" / "chunk_0001.json").unlink()

    with pytest.raises(FileNotFoundError, match="mapping"):
        render_units("vid", alignment_dir=alignment_dir, refine_dir=refine_dir)


def test_missing_edits_raises(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    write_render_fixtures(alignment_dir, refine_dir, "vid",
                          [{"words": [("a", ""), ("b", "")]}])
    (refine_dir / "vid" / "edits.json").unlink()

    with pytest.raises(FileNotFoundError):
        render_units("vid", alignment_dir=alignment_dir, refine_dir=refine_dir)


def test_overlapping_edits_raise(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    write_render_fixtures(alignment_dir, refine_dir, "vid",
                          [{"words": [("a", ""), ("b", ""), ("c", "")]}],
                          edits=[make_edit("delete", (0, 1), source="nlp"),
                                 make_edit("delete", (1, 2), source="nlp")])

    with pytest.raises(ValueError, match="重叠"):
        render_units("vid", alignment_dir=alignment_dir, refine_dir=refine_dir)


def test_out_of_range_edit_raises(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    write_render_fixtures(alignment_dir, refine_dir, "vid",
                          [{"words": [("a", ""), ("b", ""), ("c", "")]}],
                          edits=[make_edit("replace", (0, 3), text="X")])

    with pytest.raises(ValueError, match="越界"):
        render_units("vid", alignment_dir=alignment_dir, refine_dir=refine_dir)


def test_cross_chunk_edit_span_raises(tmp_path):
    alignment_dir = tmp_path / "alignment"
    refine_dir = tmp_path / "refine"
    write_render_fixtures(alignment_dir, refine_dir, "vid", [
        {"words": [("a", ""), ("b", ""), ("c", "")]},
        {"words": [("d", ""), ("e", ""), ("f", "")]},
    ], edits=[make_edit("replace", (1, 4), text="X")])

    with pytest.raises(ValueError, match="跨越 chunk 边界"):
        render_units("vid", alignment_dir=alignment_dir, refine_dir=refine_dir)
