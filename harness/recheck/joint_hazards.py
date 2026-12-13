"""Independent bounded joint Y-branch hazard simulation for the recheck subpackage."""

from __future__ import annotations

from itertools import islice, product

from ..contracts import (
    CompatibilityFinding,
    HarnessTopologyV2,
    HazardAssessment,
    TargetSpec,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from .circuit import _rc_simulate_assembly
from .rules import _rc_hazard_class, _rc_max_sev

_RC_JOINT_COMBO_LIMIT = 256
_RC_JOINT_GLOBAL_CODES = frozenset(
    {
        "CURRENT_CAPACITY_EXCEEDED",
        "RETURN_CAPACITY_EXCEEDED",
        "WIRE_RATING_UNKNOWN",
        "LOGIC_TOLERANCE_UNKNOWN",
        "POWER_SOURCE_CURRENT_INSUFFICIENT",
        "POWER_SOURCE_CONTENTION",
        "MISSING_COMMON_GROUND",
        "DIFF_PAIR_TWISTED_MISMATCH",
        "UNWIRED_POWER_RAIL",
        "LOGIC_LEVEL_MISMATCH",
        "OVERVOLTAGE_INJECTION",
    }
)


def _rc_joint_y_hazard_findings(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    topology: HarnessTopologyV2,
) -> list[CompatibilityFinding]:
    """Simulate Y-branch ends together over a bounded Cartesian product instead of one branch at a time."""
    by_end: dict[str, list[TargetSpec]] = {}
    for t in order.targets:
        if t.requirement == "required":
            by_end.setdefault(t.end_id, []).append(t)
    if len(by_end) <= 1:
        return []
    groups = list(by_end.values())
    total = 1
    for group in groups:
        total *= len(group)
    first = order.targets[0]
    host_board = first.host_board_id or order.host_board_id
    host_conn_ref = first.host_connector_ref or order.host_connector_ref
    findings: list[CompatibilityFinding] = []
    seen: set[tuple[str, str, str]] = set()
    for combo in islice(product(*groups), _RC_JOINT_COMBO_LIMIT):
        combo_ends = dict(zip(by_end, combo))
        conns = {eid: workspace.get_board(t.board_id).get_connector(t.connector_ref) for eid, t in combo_ends.items()}
        label = "+".join(f"{eid}:{t.board_id}.{t.connector_ref}" for eid, t in combo_ends.items())
        _, sub = _rc_simulate_assembly(
            workspace, host_board, host_conn_ref, order.host_end_id, conns, topology, report_board_id=label,
        )
        for f in sub:
            key = (f.severity, f.code, f.message)
            if f.code in _RC_JOINT_GLOBAL_CODES and key not in seen:
                seen.add(key)
                findings.append(f)
    if total > _RC_JOINT_COMBO_LIMIT:
        findings.append(
            CompatibilityFinding(
                "S2", "Y_BRANCH_COMBO_LIMIT_EXCEEDED",
                f"Y 分支组合 {total} 超过上限 {_RC_JOINT_COMBO_LIMIT}，已截断评估",
                board_id="+".join(sorted(by_end)),
            )
        )
    return findings


def _rc_merge_joint_hazards(
    assessments: list[HazardAssessment],
    joint_findings: list[CompatibilityFinding],
) -> list[HazardAssessment]:
    """Attach cross-branch joint findings to every per-target hazard record and recompute severity."""
    if not joint_findings:
        return list(assessments)
    merged: list[HazardAssessment] = []
    for a in assessments:
        findings = tuple(a.findings) + tuple(f for f in joint_findings if f not in a.findings)
        sev = _rc_max_sev(findings)
        merged.append(
            HazardAssessment(
                a.board_id, a.connector_ref, a.harness_id, a.state,
                False, sev, _rc_hazard_class(sev), findings,
            )
        )
    return merged
