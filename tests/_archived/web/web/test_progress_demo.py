"""T-018 six-stage progress, ARIA-only percent and read-only demo data."""

from __future__ import annotations


def test_progress_aria_stage_states_and_demo_artifacts(run_frontend_checks):
    assert "PASS" in run_frontend_checks("progress")
