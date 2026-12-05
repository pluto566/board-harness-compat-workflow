#!/usr/bin/env python3
"""Run the original structured cases through the shared solve entry point."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from harness.legacy import solve_main


if __name__ == "__main__":
    raise SystemExit(solve_main())
