"""V2 multi-revision board-harness compatibility platform."""

from __future__ import annotations

import importlib
from typing import Any

_CONTRACTS_EXPORTS = (
    "ACTION_TIER_ADAPTER_BOARD", "ACTION_TIER_ADD_OR_PARK_WIRE", "ACTION_TIER_NEW_HARNESS",
    "ACTION_TIER_REHOUSE", "ACTION_TIER_REPIN_BOTH", "ACTION_TIER_REPIN_SINGLE_END",
    "ACTION_TIER_REUSE", "ACTION_TIER_SELECT_STOCK", "SCHEMA_BOARD_ARTIFACT_V2",
    "SCHEMA_BOARD_EXPORT_V2", "SCHEMA_CANDIDATE_WIRING_V2", "SCHEMA_CONNECTOR_CATALOG",
    "SCHEMA_HARNESS_INVENTORY_V2", "SCHEMA_RECHECK_PROOF_V2", "SCHEMA_SOLVE_RESULT_V2",
    "SCHEMA_VERSION", "SCHEMA_WORK_ORDER_V2", "SCHEMA_WORKSPACE_V2",
    "BoardArtifactV2", "BoardConnectorV2", "BoardPinV2", "CandidateWiringV2", "CavitySpec",
    "CompatibilityFinding", "ConductorV2", "ConnectorSpec", "ContinuityMeasurement",
    "CostModel", "DualCertificate", "ElectricalAttr", "FleetCoverResultV2", "HallWitness",
    "HarnessEndV2", "HarnessTopologyV2", "HazardAssessment", "KeyingSpec", "LockConstraint",
    "MatrixCellV2", "MoveOperation", "RecheckProofV2", "RelaxationSuggestion", "SolveResultV2",
    "SolveSolutionV2", "TargetSpec", "TerminalRef", "UnsatCertificate", "ViewTransform",
    "WorkOrderV2", "WorkspaceEvidenceV2", "to_plain_data",
)
_IO_EXPORTS = (
    "ConfirmationRequiredV2", "IssueV2", "LockError", "ReadOnceStore", "atomic_write_bytes",
    "atomic_write_json", "canonical_json_str", "directory_lock", "file_entry", "is_exact_int",
    "is_pid_alive", "json_bytes", "manifest_id", "require", "sha256_bytes", "sha256_text",
    "strict_json_loads", "strict_json_object", "utc_now_iso", "write_new_bytes",
)
_RECHECK_EXPORTS = ("RecheckErrorV2", "recheck_v2", "write_candidate_v2")

_LAZY_MOD: dict[str, str] = {
    **{name: ".contracts" for name in _CONTRACTS_EXPORTS},
    **{name: ".io_utils" for name in _IO_EXPORTS},
    **{name: ".recheck" for name in _RECHECK_EXPORTS},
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
