"""T-023 5000-cue rendering, interaction and session restore contract."""

from __future__ import annotations


def test_5000_cue_limit_search_highlight_seek_follow_keys_and_restore(run_frontend_checks):
    assert "PASS" in run_frontend_checks("subtitles")
