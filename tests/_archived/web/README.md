# Archived T-005..T-024 web-frontend tests

These files are the historical Web-frontend acceptance tests from the T-005..T-024 era.
They are **not** part of the default pytest run: `pytest.ini` sets
`norecursedirs = _archived`, so `pytest --collect-only` no longer collects them.

## Provenance (original paths)

`web/` (restore to `tests/web/`):
- `test_phase2_chrome.py`, `test_frontend_flow.py`, `test_frontend_states.py`,
  `test_demo_isolation.py`, `test_voice_manager.py`, `test_history_restore.py`,
  `test_progress_demo.py`, `test_long_subtitle_conversation.py`, `test_demo_build.py`
- `frontend_checks.mjs`, `conftest.py`

`e2e/` (restore to `tests/e2e/`):
- `chrome_phase2.mjs`, `seed_phase2_browser.py`, `browser_proxy.py`

`conftest.py` moved with these tests because its `frontend_build` /
`run_frontend_checks` fixtures are used only by the archived `tests/web/*` files;
the retained `tests/web/test_ipv4_dev_server.py` and T-028 scripts do not use them.

## Restore method

1. Copy/move each file back to its original path listed above.
2. To collect the archived files during a normal run, remove
   `norecursedirs = _archived` from the repository-root `pytest.ini`. A file can
   also be run by explicit path (e.g. `python -m pytest -q tests/web/test_frontend_flow.py`)
   without changing `pytest.ini`.
3. To run the real-Chrome test, also set `STUDYHACK_RUN_CHROME=1`; the test carries
   a `pytest.mark.skipif` gate so it cannot fire by accident.

Note: several archived files reference helper paths by their original location
(e.g. `tests/web/test_phase2_chrome.py` launches `tests/e2e/seed_phase2_browser.py`,
`tests/e2e/chrome_phase2.mjs`, and `tests/e2e/browser_proxy.py`). Running them
directly from the archive will not work; restore to original paths first.

Docs that still point at the original paths (not updated here) are listed in the
hand-off report.
