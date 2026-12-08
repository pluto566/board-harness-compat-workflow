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
from .joint_policy import Y_JOINT_COMBO_LIMIT, Y_JOINT_GLOBAL_CODES
from .protocols import hazard_class_from_severity, max_severity


def _joint_y_branch_hazard_findings(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    harness: HarnessTopologyV2,
    slots: list[tuple[str, str, str, str, str]],
) -> tuple[CompatibilityFinding, ...]:
    """Evaluate multi-end Y branches as bounded simultaneous assemblies, not branch-by-branch."""
    by_end: dict[str, list[tuple[str, str]]] = {}
    for _host_b, _host_c, board_id, conn_ref, end_id in slots:
        by_end.setdefault(end_id, []).append((board_id, conn_ref))
    if sum(len(group) for group in by_end.values()) <= 1:
        return ()
    groups = list(by_end.values())
    total = 1
    for group in groups:
        total *= len(group)
    catalog = workspace.connector_catalog_map()
    host_conn = workspace.get_board(slots[0][0]).get_connector(slots[0][1])
    findings: list[CompatibilityFinding] = []
    seen: set[tuple[str, str, str]] = set()
    for combo in islice(product(*groups), Y_JOINT_COMBO_LIMIT):
        combo_ends = dict(zip(by_end, combo))
        conns = {eid: workspace.get_board(b).get_connector(c) for eid, (b, c) in combo_ends.items()}
        label = "+".join(f"{eid}:{b}.{c}" for eid, (b, c) in combo_ends.items())
        for finding in evaluate_assembly_rules(
            host_connector=host_conn, target_connectors=conns, harness=harness,
            host_end_id=order.host_end_id, catalog=catalog, board_id=label,
        ):
            key = (finding.severity, finding.code, finding.message)
            if finding.code in Y_JOINT_GLOBAL_CODES and key not in seen:
                seen.add(key)
                findings.append(finding)
    if total > Y_JOINT_COMBO_LIMIT:
        findings.append(
            CompatibilityFinding(
                "S2", "Y_BRANCH_COMBO_LIMIT_EXCEEDED",
                f"Y 分支组合 {total} 超过上限 {Y_JOINT_COMBO_LIMIT}，已截断评估",
                board_id="+".join(sorted(by_end)),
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
