"""T-016 voice upload/list/delete and local prevalidation contract."""

from __future__ import annotations


def test_voice_prevalidation_kind_delete_confirmation_and_errors(run_frontend_checks):
    assert "PASS" in run_frontend_checks("voices")
