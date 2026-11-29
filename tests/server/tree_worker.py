"""Real dummy process tree used only by the Windows cancellation acceptance test."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--depth", type=int, required=True)
    parser.add_argument("--pid-dir", type=Path, required=True)
    args = parser.parse_args()
    args.pid_dir.mkdir(parents=True, exist_ok=True)
    (args.pid_dir / "pid-{0}.txt".format(args.depth)).write_text(str(os.getpid()), encoding="ascii")
    if args.depth:
        subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--depth", str(args.depth - 1),
             "--pid-dir", str(args.pid_dir)],
            stdin=subprocess.DEVNULL,
        )
    while True:
        time.sleep(0.2)


if __name__ == "__main__":
    main()
