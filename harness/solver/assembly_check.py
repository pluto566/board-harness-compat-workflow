"""Assembly-level Cartesian-product verification and cavity crimp-capacity helpers."""

from __future__ import annotations

import itertools
import math
from collections import defaultdict
from collections.abc import Mapping, Sequence

from ..contracts import (
    BoardConnectorV2,
    CavitySpec,
    CompatibilityFinding,
    ConnectorSpec,
    HarnessTopologyV2,
    TargetSpec,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from .electrical import evaluate_assembly_rules
from .mechanical import check_cavity_mechanical

DEFAULT_MAX_Y_BRANCH_COMBOS = 256


class YBranchComboLimitExceeded(RuntimeError):
    """Raised when Y-branch multi-end Cartesian product exceeds verification cap."""

    def __init__(self, combo_count: int, max_combos: int) -> None:
        self.combo_count = combo_count
        self.max_combos = max_combos
        super().__init__(
            f"Y 分支多端必选目标笛卡尔积组合数 {combo_count} 超过上限 {max_combos}，"
            "已显式降级为 NEEDS_CONFIRMATION（未静默跳过跨分支验证）"
        )


def _cavity_max_crimps_single(
    cavity_id: str,
    cav_specs: Mapping[str, CavitySpec],
) -> int:
    """Return effective max_crimps for one cavity on a single connector."""
    if cavity_id in cav_specs:
        return cav_specs[cavity_id].max_crimps
    if cav_specs:
        return 0
    return 1


def _cavity_max_crimps_multi(
    cavity_id: str,
    cav_specs_list: Sequence[Mapping[str, CavitySpec]],
) -> int:
    """Return effective max_crimps for one cavity across all target connectors."""
    limits: list[int] = []
    for tmap in cav_specs_list:
        if cavity_id in tmap:
            limits.append(tmap[cavity_id].max_crimps)
        elif tmap:
            limits.append(0)
    return min(limits) if limits else 1


def _cavity_mech_findings_for_combo(
    host_conn: BoardConnectorV2,
    target_conns_by_end: Mapping[str, BoardConnectorV2],
    topology: HarnessTopologyV2,
    host_end_id: str,
    catalog: Mapping[str, ConnectorSpec],
) -> list[CompatibilityFinding]:
    """Check per-cavity max_crimps, AWG range, and known cavity IDs across all active ends."""
    end_to_conn: dict[str, BoardConnectorV2] = {host_end_id: host_conn, **target_conns_by_end}
    spec_by_end = {eid: catalog.get(bconn.part_number) for eid, bconn in end_to_conn.items()}
    crimp_counts: dict[tuple[str, str], int] = defaultdict(int)
    for cond in topology.conductors:
        for term in cond.terminals:
            if not term.parked and term.end_id in end_to_conn:
                crimp_counts[(term.end_id, term.cavity_id)] += 1

    out: list[CompatibilityFinding] = []
    for cond in topology.conductors:
        for term in cond.terminals:
            if term.parked or term.end_id not in end_to_conn:
                continue
            spec = spec_by_end[term.end_id]
            if spec is None or not spec.cavities:
                continue
            cspec = spec.cavity_by_id(term.cavity_id)
            if cspec is not None:
                mf = check_cavity_mechanical(
                    cond,
                    cspec,
                    crimp_counts[(term.end_id, term.cavity_id)],
                    board_id=end_to_conn[term.end_id].board_id,
                    connector_ref=end_to_conn[term.end_id].connector_ref,
                    cavity_id=term.cavity_id,
                )
                if mf:
                    out.extend(mf)
            else:
                bconn = end_to_conn[term.end_id]
                out.append(
                    CompatibilityFinding(
                        severity="S3",
                        code="UNKNOWN_CAVITY",
                        message=f"板端 {bconn.board_id}.{bconn.connector_ref} 不存在物理孔号 {term.cavity_id}",
                        board_id=bconn.board_id,
                        connector_ref=bconn.connector_ref,
                        cavity_ids=(term.cavity_id,),
                        conductor_ids=(cond.conductor_id,),
                    )
                )
    return out


def _assembly_findings_for_targets(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    topology: HarnessTopologyV2,
    required_targets: Sequence[TargetSpec],
    *,
    max_y_branch_combos: int = DEFAULT_MAX_Y_BRANCH_COMBOS,
) -> tuple[CompatibilityFinding, ...]:
    """Evaluate assembly rules across single-end targets or full Y-branch Cartesian product."""
    catalog = workspace.connector_catalog_map()
    host_conn = workspace.get_board(order.host_board_id).get_connector(order.host_connector_ref)
    findings: list[CompatibilityFinding] = []
    by_end: dict[str, list[TargetSpec]] = defaultdict(list)
    for t in required_targets:
        by_end[t.end_id].append(t)

    if len(by_end) <= 1:
        for t in required_targets:
            t_host_b = t.host_board_id or order.host_board_id
            t_host_c = t.host_connector_ref or order.host_connector_ref
            t_host_conn = workspace.get_board(t_host_b).get_connector(t_host_c)
            t_conn = workspace.get_board(t.board_id).get_connector(t.connector_ref)
            target_map = {t.end_id: t_conn}
            findings.extend(
                _cavity_mech_findings_for_combo(t_host_conn, target_map, topology, order.host_end_id, catalog)
            )
            findings.extend(
                evaluate_assembly_rules(
                    host_connector=t_host_conn,
                    target_connectors=target_map,
                    harness=topology,
                    host_end_id=order.host_end_id,
                    catalog=catalog,
                    board_id=t.board_id,
                )
            )
    else:
        if (
            not isinstance(max_y_branch_combos, int)
            or isinstance(max_y_branch_combos, bool)
            or max_y_branch_combos < 1
        ):
            raise ValueError(
                f"max_y_branch_combos 必须为 >= 1 的整数，收到 {max_y_branch_combos!r}"
            )
        sorted_ends = sorted(by_end)
        end_lists = [by_end[eid] for eid in sorted_ends]
        combo_count = math.prod(len(tl) for tl in end_lists)
        if combo_count > max_y_branch_combos:
            raise YBranchComboLimitExceeded(combo_count, max_y_branch_combos)

        # Every required branch must stand on its own. In particular a
        # different daughter must never supply its only connection to A.
        for target in required_targets:
            findings.extend(_assembly_findings_for_targets(workspace, order, topology, [target]))

        for combo_targets in itertools.product(*end_lists):
            combo_conns = {
                t.end_id: workspace.get_board(t.board_id).get_connector(t.connector_ref)
                for t in combo_targets
            }
            combo_label = "+".join(
                f"{t.end_id}:{t.board_id}.{t.connector_ref}" for t in combo_targets
            )
            findings.extend(
                _cavity_mech_findings_for_combo(host_conn, combo_conns, topology, order.host_end_id, catalog)
            )
            findings.extend(
                evaluate_assembly_rules(
                    host_connector=host_conn,
                    target_connectors=combo_conns,
                    harness=topology,
                    host_end_id=order.host_end_id,
                    catalog=catalog,
                    board_id=combo_label,
                )
            )
    return tuple(findings)
