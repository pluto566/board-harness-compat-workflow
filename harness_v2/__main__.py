"""Executable module entry point (`python -B -m harness_v2 ...`)."""

from __future__ import annotations

import sys

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
