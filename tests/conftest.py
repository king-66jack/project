import sys

# Verification must not create __pycache__ inside read-only source directories.
sys.dont_write_bytecode = True


def pytest_configure(config):
    # T-048: read-only replay against real job artifacts (tests/asr).
    config.addinivalue_line(
        "markers",
        "replay: read-only replay against real job artifacts (skipped when absent)")
