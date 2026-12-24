"""Bounded joint Y-branch hazard evaluation for the solver subpackage."""

from __future__ import annotations

from itertools import islice, product

from ..contracts import (
    CompatibilityFinding,
    HarnessTopologyV2,
    HazardAssessment,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from dataclasses import replace

from .electrical import evaluate_assembly_rules
from .protocols import hazard_class_from_severity, max_severity

# Bounded product across Y-branch ends to avoid combinatorial explosion.
Y_JOINT_COMBO_LIMIT = 256

# Assembly-wide codes meaningful across branches; branch-local codes stay per-target.
Y_JOINT_GLOBAL_CODES = frozenset(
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


def _joint_group_findings(
    workspace: WorkspaceEvidenceV2,
    harness: HarnessTopologyV2,
    host_board_id: str,
    host_connector_ref: str,
    host_end_id: str,
    end_targets: list[tuple[str, str, str]],
    *,
    global_only: bool = True,
) -> tuple[CompatibilityFinding, ...]:
    """Evaluate simultaneous multi-end combinations on one host connector in canonical end order."""
    by_end: dict[str, list[tuple[str, str]]] = {}
    for board_id, conn_ref, end_id in end_targets:
        by_end.setdefault(end_id, []).append((board_id, conn_ref))
    if len(by_end) <= 1:
        return ()
    end_keys = sorted(by_end)
    groups = [sorted(set(by_end[k])) for k in end_keys]
    total = 1
    for group in groups:
        total *= len(group)
    catalog = workspace.connector_catalog_map()
    host_conn = workspace.get_board(host_board_id).get_connector(host_connector_ref)
    findings: list[CompatibilityFinding] = []
    seen: set[tuple[str, str, str]] = set()
    for combo in islice(product(*groups), Y_JOINT_COMBO_LIMIT):
        combo_ends = dict(zip(end_keys, combo))
        conns = {eid: workspace.get_board(b).get_connector(c) for eid, (b, c) in combo_ends.items()}
        label = "+".join(f"{eid}:{b}.{c}" for eid, (b, c) in combo_ends.items())
        for finding in evaluate_assembly_rules(
            host_connector=host_conn, target_connectors=conns, harness=harness,
            host_end_id=host_end_id, catalog=catalog, board_id=label,
        ):
            key = (finding.severity, finding.code, finding.message)
            if (not global_only or finding.code in Y_JOINT_GLOBAL_CODES) and key not in seen:
                seen.add(key)
                findings.append(finding)
    if total > Y_JOINT_COMBO_LIMIT:
        findings.append(
            CompatibilityFinding(
                "S2", "Y_BRANCH_COMBO_LIMIT_EXCEEDED",
                f"Y 分支组合 {total} 超过上限 {Y_JOINT_COMBO_LIMIT}，已截断评估",
                board_id="+".join(end_keys),
            )
        )
    return tuple(findings)


def _joint_y_branch_hazard_findings(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    harness: HarnessTopologyV2,
    slots: list[tuple[str, str, str, str, str]],
) -> tuple[CompatibilityFinding, ...]:
    """Evaluate multi-end Y branches as bounded simultaneous assemblies, not branch-by-branch."""
    if not slots:
        return ()
    by_host: dict[tuple[str, str], list[tuple[str, str, str]]] = {}
    for host_b, host_c, board_id, conn_ref, end_id in slots:
        by_host.setdefault((host_b, host_c), []).append((board_id, conn_ref, end_id))
    findings: list[CompatibilityFinding] = []
    for (host_b, host_c), end_targets in sorted(by_host.items()):
        findings.extend(
            _joint_group_findings(
                workspace, harness, host_b, host_c, order.host_end_id, end_targets, global_only=True,
            )
        )
    return tuple(findings)


def _with_joint_hazard_findings(
    assessment: HazardAssessment,
    joint_findings: tuple[CompatibilityFinding, ...],
) -> HazardAssessment:
    """Merge assembly-wide Y-branch findings into one per-target hazard assessment."""
    extra = tuple(f for f in joint_findings if f not in assessment.findings)
    if not extra:
        return assessment
    findings = assessment.findings + extra
    sev = max_severity(findings)
    return replace(
        assessment,
        compatible=False,
        max_severity=sev,
        hazard_class=hazard_class_from_severity(sev),
        findings=findings,
    )
