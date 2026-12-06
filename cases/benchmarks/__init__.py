"""Complex realistic engineering benchmark scenario factory for V2 testing and CLI demos.

All scenarios returned by this package explicitly carry `evidence_tier="synthetic_benchmark"`
to strictly distinguish synthetic stress benchmarks from real JLCEDA verified exports
(M1/M2 `eda_verified`).
"""

from __future__ import annotations

from collections.abc import Callable

from harness_v2.contracts import WorkOrderV2, WorkspaceEvidenceV2

from .both_end_weighted import both_end_weighted_repin
from .builders import SYNTHETIC_TIER
from .fleet_set_cover import fleet_set_cover_matrix
from .high_density_40pin import high_density_40pin_benchmark
from .industrial_16pin import industrial_16pin_mixed
from .y_branch_dual import y_branch_dual_daughter

SCENARIO_BUILDERS: dict[str, Callable[[], tuple[WorkspaceEvidenceV2, WorkOrderV2]]] = {
    "industrial_16pin_mixed": industrial_16pin_mixed,
    "y_branch_dual_daughter": y_branch_dual_daughter,
    "both_end_weighted_repin": both_end_weighted_repin,
    "high_density_40pin_benchmark": high_density_40pin_benchmark,
    "fleet_set_cover_matrix": fleet_set_cover_matrix,
}


def list_scenarios() -> tuple[str, ...]:
    """Return canonical tuple of available synthetic benchmark scenario names."""
    return tuple(SCENARIO_BUILDERS.keys())


def load_scenario(name: str) -> tuple[WorkspaceEvidenceV2, WorkOrderV2]:
    """Build and return `(WorkspaceEvidenceV2, WorkOrderV2)` for a named benchmark scenario."""
    if name not in SCENARIO_BUILDERS:
        valid = ", ".join(sorted(SCENARIO_BUILDERS))
        raise KeyError(f"未知场景 {name!r}，可选场景：{valid}")
    return SCENARIO_BUILDERS[name]()


__all__ = [
    "SCENARIO_BUILDERS",
    "SYNTHETIC_TIER",
    "both_end_weighted_repin",
    "fleet_set_cover_matrix",
    "high_density_40pin_benchmark",
    "industrial_16pin_mixed",
    "list_scenarios",
    "load_scenario",
    "y_branch_dual_daughter",
]
