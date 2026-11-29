"""T-005 item 4: independent clients and local read-only demo assets."""

from __future__ import annotations


def test_api_demo_namespace_and_side_effect_isolation(run_frontend_checks):
    assert "PASS" in run_frontend_checks("isolation")
