"""Compatibility façade re-exporting deterministic matching, MCMF, and set-cover primitives."""

from .matching import MatchingResult, min_cost_bipartite_matching, murty_top_k_matching
from .mcmf import FlowResult, min_cost_max_flow
from .set_cover import SetCoverResult, exact_set_cover

__all__ = [
    "FlowResult",
    "MatchingResult",
    "SetCoverResult",
    "exact_set_cover",
    "min_cost_bipartite_matching",
    "min_cost_max_flow",
    "murty_top_k_matching",
]
