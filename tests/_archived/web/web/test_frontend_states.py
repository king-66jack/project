"""T-005 item 3: distinguishable states and server-owned cancellation."""

from __future__ import annotations


def test_cancel_confirmation_and_terminal_states(run_frontend_checks):
    assert "PASS" in run_frontend_checks("states")


def test_demo_success_cancel_and_failure_flows(run_frontend_checks):
    assert "PASS" in run_frontend_checks("demo")
