"""Standalone entrypoint running all implicit-invariant counterexample reproducers.

Executes directly against unmodified ``harness/`` under pure Python 3.12 stdlib
and exits 0 iff every listed counterexample genuinely reproduces.
"""

from __future__ import annotations

import json
import sys
import time
from dataclasses import asdict
from pathlib import Path

_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

from _helpers import CheckOutcome, ensure_repo_on_path

ensure_repo_on_path()

import counterexamples_other
import counterexamples_solver


def run_all() -> list[CheckOutcome]:
    return [
        *counterexamples_solver.run_all(),
        *counterexamples_other.run_all(),
    ]


def main() -> int:
    t0 = time.perf_counter()
    outcomes = run_all()
    elapsed = round(time.perf_counter() - t0, 3)
    for o in outcomes:
        status = "REPRODUCED" if o.ok else "FAILED"
        print(f"[{o.inv_id}] {o.kind}: {status} - {o.summary}")
    if "--json" in sys.argv:
        print(json.dumps({"elapsed_s": elapsed, "outcomes": [asdict(o) for o in outcomes]}, ensure_ascii=False, indent=2))
    return 0 if all(o.ok for o in outcomes) else 1


if __name__ == "__main__":
    raise SystemExit(main())
