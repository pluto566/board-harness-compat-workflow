"""Deterministic V2 combinatorial solver, electrical algebra, diagnostics, recheck & matrix."""

from .diagnostics import diagnose_unsat, quickxplain
from .electrical import (
    check_cavity_mechanical,
    check_mechanical_mating,
    evaluate_assembly_rules,
    evaluate_board_pair_hazard,
    evaluate_net_compatibility,
    evaluate_wiring_hazards,
    hazard_class_from_severity,
    max_severity,
    pins_compatible,
)
from .engine import (
    SolverBackend,
    StdlibExactBackend,
    build_moves_and_cycles,
    get_backend,
    move_cost_for_conductor,
    register_backend,
    solve_v2,
)
from .flow import (
    FlowResult,
    MatchingResult,
    SetCoverResult,
    exact_set_cover,
    min_cost_bipartite_matching,
    min_cost_max_flow,
    murty_top_k_matching,
)
from .matrix import compute_compat_matrix, solve_fleet_cover
from ..recheck import RecheckErrorV2, recheck_v2, write_candidate_v2

__all__ = [
    "FlowResult",
    "MatchingResult",
    "RecheckErrorV2",
    "SetCoverResult",
    "SolverBackend",
    "StdlibExactBackend",
    "build_moves_and_cycles",
    "check_cavity_mechanical",
    "check_mechanical_mating",
    "compute_compat_matrix",
    "diagnose_unsat",
    "evaluate_assembly_rules",
    "evaluate_board_pair_hazard",
    "evaluate_net_compatibility",
    "evaluate_wiring_hazards",
    "exact_set_cover",
    "get_backend",
    "hazard_class_from_severity",
    "max_severity",
    "min_cost_bipartite_matching",
    "min_cost_max_flow",
    "move_cost_for_conductor",
    "murty_top_k_matching",
    "pins_compatible",
    "quickxplain",
    "recheck_v2",
    "register_backend",
    "solve_fleet_cover",
    "solve_v2",
    "write_candidate_v2",
]
