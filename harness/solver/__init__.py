"""Deterministic V2 combinatorial solver, electrical algebra, diagnostics & matrix."""

from __future__ import annotations

import importlib
from typing import Any

_LAZY_MOD: dict[str, str] = {
    "diff_board_revisions": ".board_diff",
    "finalize_board_diff_report": ".board_diff",
    "diagnose_unsat": ".diagnostics",
    "quickxplain": ".diagnostics",
    "check_cavity_mechanical": ".electrical",
    "check_mechanical_mating": ".electrical",
    "evaluate_assembly_rules": ".electrical",
    "evaluate_board_pair_hazard": ".electrical",
    "evaluate_net_compatibility": ".electrical",
    "evaluate_wiring_hazards": ".electrical",
    "hazard_class_from_severity": ".electrical",
    "max_severity": ".electrical",
    "pins_compatible": ".electrical",
    "SolverBackend": ".engine",
    "StdlibExactBackend": ".engine",
    "build_moves_and_cycles": ".engine",
    "get_backend": ".engine",
    "move_cost_for_conductor": ".engine",
    "register_backend": ".engine",
    "solve_v2": ".engine",
    "FlowResult": ".mcmf",
    "MatchingResult": ".matching",
    "SetCoverResult": ".set_cover",
    "exact_set_cover": ".set_cover",
    "min_cost_bipartite_matching": ".matching",
    "min_cost_max_flow": ".mcmf",
    "murty_top_k_matching": ".matching",
    "compute_compat_matrix": ".matrix",
    "solve_fleet_cover": ".matrix",
}

__all__ = sorted(_LAZY_MOD)


def __getattr__(name: str) -> Any:
    mod_name = _LAZY_MOD.get(name)
    if mod_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    val = getattr(importlib.import_module(mod_name, __name__), name)
    globals()[name] = val
    return val


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
