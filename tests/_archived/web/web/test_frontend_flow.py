"""T-005 item 1/2: build plus upload/SSE/SRT/preview/download logic."""

from __future__ import annotations


def test_typecheck_and_vite_build(frontend_build):
    assert "built in" in frontend_build


def test_main_flow_srt_and_artifact_logic(run_frontend_checks):
    assert "PASS" in run_frontend_checks("flow")


def test_production_sse_client_order_progress_and_terminal(run_frontend_checks):
    assert "PASS" in run_frontend_checks("api")
