"""Lightweight pure-stdlib CLI exit codes and JSON/error emitters."""

from __future__ import annotations

import json
import sys
from typing import Any

EXIT_OK = 0
EXIT_BENCHMARK_FAIL = 1
EXIT_ERROR = 2
EXIT_UNSAT = 3
EXIT_NEEDS_CONFIRMATION = 4

VERDICT_EXIT_CODES: dict[str, int] = {
    "PASS": EXIT_OK,
    "REPIN": EXIT_OK,
    "UNSAT": EXIT_UNSAT,
    "NEEDS_CONFIRMATION": EXIT_NEEDS_CONFIRMATION,
}


def _emit_json(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False))


def _emit_error(message: str, *, as_json: bool = False, code: str = "CLI_ERROR") -> int:
    if as_json:
        _emit_json({"ok": False, "error_code": code, "error": message})
    else:
        print(f"[ERROR:{code}] {message}", file=sys.stderr)
    return EXIT_ERROR
