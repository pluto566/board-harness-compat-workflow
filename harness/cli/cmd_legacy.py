"""CLI subcommand handler forwarding `harness legacy ...` to frozen M1-M4 CLI."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from .common import EXIT_ERROR


def run_legacy_cli(argv: Sequence[str]) -> int:
    """Forward remaining arguments to `harness.legacy.__main__.main`."""
    from ..legacy.__main__ import main as legacy_main

    try:
        rc = legacy_main(list(argv))
    except SystemExit as exc:
        if exc.code is None:
            return 0
        return int(exc.code) if isinstance(exc.code, int) else EXIT_ERROR
    return int(rc) if rc is not None else 0


def _cmd_legacy(args: argparse.Namespace) -> int:
    return run_legacy_cli(getattr(args, "legacy_args", ()))
