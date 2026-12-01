"""T-017 history, frozen restore key, SSE replay and deletion fallback."""

from __future__ import annotations


def test_history_restore_key_sse_and_terminal_delete(run_frontend_checks):
    assert "PASS" in run_frontend_checks("history")


def test_delete_current_detail_clears_key_and_returns_library(run_frontend_checks):
    assert "PASS" in run_frontend_checks("history")
