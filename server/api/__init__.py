"""HTTP layer of the local single-user API (T-003).

Every module here is a thin adapter over the frozen contracts only:

  * docs/DESIGN.md §7      -- paths, payload fields, SSE, artifact kinds
  * docs/SPEC.md §8        -- local single user, no database, upload unlimited
  * server/runner/         -- T-004 Runner + JobStore (never modified here)

The API process never imports or loads inference models: all pipeline work is
delegated to Runner child processes (DESIGN §1/§4).
"""

from __future__ import annotations

import sys
from pathlib import Path

# ``server/`` must be importable so ``runner`` (T-004) resolves no matter how
# this app is imported (``import app`` locally, ``import server.app`` in tests).
SERVER_DIR = Path(__file__).resolve().parents[1]
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

__all__ = ["SERVER_DIR"]