#!/usr/bin/env python3
"""Check the original board bundle through M1's shared evidence gate."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from harness.legacy import evidence_main


if __name__ == "__main__":
    raise SystemExit(evidence_main())
