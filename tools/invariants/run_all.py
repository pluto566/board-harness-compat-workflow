"""Unified runner for Track 4 implicit-invariant formal proofs and counterexamples.

Modes:
  - ``--stdlib-only``: runs ``proof_exact_algos``, ``proof_catalog_evidence``,
    and ``counterexamples`` under pure Python 3.12 stdlib (zero external deps).
  - default (full): also runs ``proof_z3_graph``, ``proof_z3_electrical_geo``,
    and ``proof_z3_contracts_order`` when ``z3`` is importable (e.g. via
    ``uv run --no-project --with z3-solver python tools/invariants/run_all.py``).

Exits 0 iff every proof holds and every counterexample reproduces.
"""

from __future__ import annotations

import argparse
import importlib
import json
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

from _helpers import CheckOutcome, ensure_repo_on_path

ensure_repo_on_path()

_STDLIB_MODULES: tuple[str, ...] = (
    "proof_exact_algos",
    "proof_catalog_evidence",
    "counterexamples",
)

_Z3_MODULES: tuple[str, ...] = (
    "proof_z3_graph",
    "proof_z3_electrical_geo",
    "proof_z3_contracts_order",
)


def _z3_available() -> bool:
    try:
        importlib.import_module("z3")
        return True
    except ImportError:
        return False


def _run_module(mod_name: str, *, fast_z3: bool = False) -> dict[str, Any]:
    t0 = time.perf_counter()
    mod = importlib.import_module(mod_name)
    if fast_z3 and mod_name == "proof_z3_graph":
        outcomes: list[CheckOutcome] = [
            mod.prove_inv01_bipartite_duality_and_johnson(),
            mod.prove_inv02_hall_witness_soundness(),
            mod.prove_inv04_mcmf_potentials_and_twophase(),
            mod.prove_inv05_set_cover_reductions_and_bounds(),
            mod.prove_inv06_quickxplain_split_lemma(),
        ]
    else:
        outcomes = list(mod.run_all())
    elapsed = round(time.perf_counter() - t0, 3)
    return {
        "module": mod_name,
        "elapsed_s": elapsed,
        "total": len(outcomes),
        "passed": sum(1 for o in outcomes if o.ok),
        "failed": sum(1 for o in outcomes if not o.ok),
        "outcomes": [asdict(o) for o in outcomes],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run implicit-invariant proofs and counterexamples.")
    parser.add_argument("--stdlib-only", action="store_true", help="Run only pure-stdlib modules (skip Z3).")
    parser.add_argument(
        "--fast-z3",
        action="store_true",
        help="Run all Z3 proofs except the slow INV-03 tight-subgraph SMT check (covered exhaustively in proof_exact_algos).",
    )
    parser.add_argument("--quiet", action="store_true", help="Print only the final JSON summary.")
    args = parser.parse_args(argv)

    modules: list[str] = list(_STDLIB_MODULES)
    z3_included = False
    if not args.stdlib_only:
        if _z3_available():
            modules = [*_Z3_MODULES, *_STDLIB_MODULES]
            z3_included = True
        else:
            print("ERROR: z3 is not importable. Run with --stdlib-only or via uv --with z3-solver.", file=sys.stderr)
            return 2

    t_all = time.perf_counter()
    results = [_run_module(m, fast_z3=args.fast_z3) for m in modules]
    total_elapsed = round(time.perf_counter() - t_all, 3)

    all_outcomes = [o for r in results for o in r["outcomes"]]
    by_kind: dict[str, int] = {}
    for o in all_outcomes:
        by_kind[o["kind"]] = by_kind.get(o["kind"], 0) + 1

    mode = "stdlib-only" if not z3_included else ("fast-z3" if args.fast_z3 else "full")
    summary = {
        "mode": mode,
        "elapsed_s": total_elapsed,
        "total": len(all_outcomes),
        "passed": sum(1 for o in all_outcomes if o["ok"]),
        "failed": sum(1 for o in all_outcomes if not o["ok"]),
        "by_kind": by_kind,
        "modules": [
            {k: r[k] for k in ("module", "elapsed_s", "total", "passed", "failed")}
            for r in results
        ],
    }
    if not args.quiet:
        for r in results:
            for o in r["outcomes"]:
                tag = "PASS" if o["ok"] else "FAIL"
                print(f"[{o['inv_id']}] {o['kind']} ({tag}): {o['summary']}")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
