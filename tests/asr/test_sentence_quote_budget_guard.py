"""pysbd 未配对引号断句兜底与仲裁上下文/细分步长护栏。"""
from __future__ import annotations

from pipeline import arbitrate
from pipeline.config import load_config
from pipeline.nlp_b import (
    _punctuation_fallback_spans,
    segment_sentences,
)


def test_unmatched_double_quote_does_not_swallow_boundaries():
    """ASR 未配对 say, "Hey 不得让 pysbd 吞掉后续正常句界。"""
    cfg = load_config()
    sentences = [f"Router {i} sends the packet to the border node." for i in range(30)]
    text = sentences[0] + ' Then she might say, "Hey, everybody, listen to me. '
    text += " ".join(sentences[1:])
    spans = segment_sentences(text, cfg)
    assert len(spans) >= 30
    assert all(text[a:b].strip() for a, b in spans)
    assert max(len(text[a:b].split()) for a, b in spans) <= 20


def test_punctuation_fallback_splits_extreme_long_span():
    text = ("First clause with a few words. " * 12)
    spans = _punctuation_fallback_spans(text, 0, len(text), 3)
    assert len(spans) >= 10
    assert spans[0][0] == 0 and spans[-1][1] == len(text)
    assert all(a < b for a, b in spans)


def test_build_task_truncates_neighbor_context():
    from tests.asr.test_arbitrate_protocol import (
        CFG, TEXTS, boundary_flag, make_annotations, make_words,
    )
    texts = ["word"] * 300 + ["target"] * 20 + ["tail"] * 300
    words = make_words(texts)
    anns = make_annotations(texts, [0] * 300 + [1] * 20 + [2] * 300)
    flag = boundary_flag((300, 319), evidence="run-on 20 words")
    task = arbitrate.build_task(flag, words, anns, None, cfg=CFG)
    assert len(task["context_before"]) == 60
    assert len(task["context_after"]) == 60
    assert task["payload"]["context_truncated"] is True


def test_subdivide_never_shrinks_to_one_word_windows(monkeypatch):
    from tests.asr.test_arbitrate_protocol import (
        CFG, boundary_flag, make_annotations, make_words,
    )
    texts = ["word"] * 200
    words = make_words(texts)
    anns = make_annotations(texts, [0] * 200)
    flag = boundary_flag((0, 199), evidence="run-on 200 words")
    monkeypatch.setattr(arbitrate, "_boundary_task_estimate", lambda *a, **kw: 9999)
    parts = arbitrate._subdivide_long_flag(
        flag, words=words, annotations=anns, glossary=None,
        cfg=CFG, atomic_spans=set())
    assert parts == []
