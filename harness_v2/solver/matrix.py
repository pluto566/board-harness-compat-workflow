"""L4 multi-version M x N compatibility/hazard matrix and exact minimum SKU fleet Set Cover."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace

from ..contracts import (
    FleetCoverResultV2,
    HarnessTopologyV2,
    HazardAssessment,
    MatrixCellV2,
    TargetSpec,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from .electrical import evaluate_board_pair_hazard
from .engine import solve_v2
from .flow import exact_set_cover


def compute_compat_matrix(
    workspace: WorkspaceEvidenceV2,
    *,
    host_boards: Sequence[str] | None = None,
    target_boards: Sequence[str] | None = None,
    harnesses: Sequence[str] | None = None,
    required_pairs: Sequence[tuple[str, str]] | None = None,
    host_connector_ref: str = "J1",
    target_connector_ref: str = "J1",
    host_end_id: str = "A",
    target_end_id: str = "B",
    repin_order_template: WorkOrderV2 | None = None,
) -> tuple[MatrixCellV2, ...]:
    """Compute K x M x N compatibility and cross-plugging hazard matrix."""
    board_map = workspace.board_map()
    if host_boards is None:
        hosts = [b.board_id for b in workspace.boards if b.role == "host"]
        if not hosts and workspace.boards:
            hosts = [workspace.boards[0].board_id]
    else:
        hosts = list(host_boards)

    host_set = set(hosts)
    if target_boards is None:
        targets = [b.board_id for b in workspace.boards if b.board_id not in host_set]
    else:
        targets = list(target_boards)

    if harnesses is None:
        harness_objs: list[HarnessTopologyV2] = list(workspace.inventory)
    else:
        harness_objs = [workspace.get_harness(hid) for hid in harnesses]

    req_set = set(required_pairs) if required_pairs is not None else set()
    cells: list[MatrixCellV2] = []

    for h_obj in harness_objs:
        for host_id in hosts:
            if host_id not in board_map or host_connector_ref not in board_map[host_id].connector_map():
                continue
            for target_id in targets:
                if target_id not in board_map or target_connector_ref not in board_map[target_id].connector_map():
                    continue
                before_h = evaluate_board_pair_hazard(
                    workspace,
                    host_id,
                    target_id,
                    h_obj,
                    host_connector_ref=host_connector_ref,
                    target_connector_ref=target_connector_ref,
                    host_end_id=host_end_id,
                    target_end_id=target_end_id,
                    state="before",
                )
                is_req = (host_id, target_id) in req_set
                if repin_order_template is not None:
                    pair_order = replace(
                        repin_order_template,
                        order_id=f"{repin_order_template.order_id}:{h_obj.harness_id}:{host_id}:{target_id}",
                        host_board_id=host_id,
                        host_connector_ref=host_connector_ref,
                        host_end_id=host_end_id,
                        targets=(
                            TargetSpec(
                                board_id=target_id,
                                connector_ref=target_connector_ref,
                                end_id=target_end_id,
                                requirement="required",
                            ),
                        ),
                        inventory_mode="specific",
                        candidate_harnesses=(h_obj.harness_id,),
                        top_k=1,
                    )
                    res = solve_v2(workspace, pair_order)
                    prim = res.primary_solution
                    after_h: HazardAssessment | None = None
                    after_compat: bool | None = None
                    if prim is not None:
                        after_h = evaluate_board_pair_hazard(
                            workspace,
                            host_id,
                            target_id,
                            prim.candidate.topology,
                            host_connector_ref=host_connector_ref,
                            target_connector_ref=target_connector_ref,
                            host_end_id=host_end_id,
                            target_end_id=target_end_id,
                            state="after",
                        )
                        after_compat = after_h.compatible
                    cells.append(
                        MatrixCellV2(
                            host_board_id=host_id,
                            target_board_id=target_id,
                            harness_id=h_obj.harness_id,
                            required=is_req,
                            before_compatible=before_h.compatible,
                            after_compatible=after_compat,
                            verdict=res.verdict,
                            moved_terminals=prim.moved_terminals if prim is not None else None,
                            total_cost=prim.total_cost if prim is not None else None,
                            before_hazard=before_h,
                            after_hazard=after_h,
                            regression_risk=bool(before_h.compatible and after_compat is False),
                        )
                    )
                else:
                    cells.append(
                        MatrixCellV2(
                            host_board_id=host_id,
                            target_board_id=target_id,
                            harness_id=h_obj.harness_id,
                            required=is_req,
                            before_compatible=before_h.compatible,
                            after_compatible=before_h.compatible,
                            verdict="PASS" if before_h.compatible else "UNSAT",
                            moved_terminals=0 if before_h.compatible else None,
                            total_cost=0 if before_h.compatible else None,
                            before_hazard=before_h,
                            after_hazard=before_h,
                            regression_risk=False,
                        )
                    )
    return tuple(cells)


def solve_fleet_cover(
    workspace: WorkspaceEvidenceV2,
    required_pairs: Sequence[tuple[str, str]],
    *,
    candidate_harnesses: Sequence[str] | None = None,
    harness_costs: Mapping[str, int] | None = None,
    avoid_s0_mismating: bool = False,
    all_boards_for_mismating: Sequence[str] | None = None,
    host_connector_ref: str = "J1",
    target_connector_ref: str = "J1",
    host_end_id: str = "A",
    target_end_id: str = "B",
) -> FleetCoverResultV2:
    """Solve exact minimum-cost / minimum-SKU harness family cover over required (host, target) pairs."""
    pairs = tuple(dict.fromkeys(required_pairs))
    if not pairs:
        return FleetCoverResultV2(
            covered_pairs=(),
            uncovered_pairs=(),
            selected_harnesses=(),
            assignments=(),
            total_sku_count=0,
            total_cost=0,
            feasible=True,
            reason="无待覆盖板卡组合",
        )

    if candidate_harnesses is None:
        harness_objs = list(workspace.inventory)
    else:
        harness_objs = [workspace.get_harness(hid) for hid in candidate_harnesses]

    all_hosts = tuple(dict.fromkeys(h for h, _ in pairs))
    if all_boards_for_mismating is not None:
        mismate_targets = tuple(all_boards_for_mismating)
    else:
        host_set = set(all_hosts)
        mismate_targets = tuple(b.board_id for b in workspace.boards if b.board_id not in host_set)

    eligible: list[tuple[HarnessTopologyV2, list[int], int, list[tuple[str, str, str]]]] = []
    filtered_for_s0: list[str] = []

    for h_obj in harness_objs:
        covered_indices: list[int] = []
        for idx, (host_id, target_id) in enumerate(pairs):
            haz = evaluate_board_pair_hazard(
                workspace,
                host_id,
                target_id,
                h_obj,
                host_connector_ref=host_connector_ref,
                target_connector_ref=target_connector_ref,
                host_end_id=host_end_id,
                target_end_id=target_end_id,
                state="before",
            )
            if haz.compatible:
                covered_indices.append(idx)

        # Evaluate physical cross-plugging S0 mismating hazards (only when mechanically pluggable!).
        s0_hazards: list[tuple[str, str, str]] = []
        for host_id in all_hosts:
            for target_id in mismate_targets:
                haz = evaluate_board_pair_hazard(
                    workspace,
                    host_id,
                    target_id,
                    h_obj,
                    host_connector_ref=host_connector_ref,
                    target_connector_ref=target_connector_ref,
                    host_end_id=host_end_id,
                    target_end_id=target_end_id,
                    state="before",
                )
                pluggable = not any(f.severity == "S3" for f in haz.findings)
                if pluggable and haz.max_severity == "S0":
                    s0_hazards.append((h_obj.harness_id, host_id, target_id))

        if avoid_s0_mismating and s0_hazards:
            filtered_for_s0.append(h_obj.harness_id)
            continue

        if harness_costs is not None and h_obj.harness_id in harness_costs:
            cost = harness_costs[h_obj.harness_id]
        elif h_obj.unit_cost_cents is not None:
            cost = h_obj.unit_cost_cents
        else:
            cost = 100
        eligible.append((h_obj, covered_indices, cost, s0_hazards))

    subsets_with_costs = [(cov, cost) for _, cov, cost, _ in eligible]
    sc_res = exact_set_cover(len(pairs), subsets_with_costs)

    if not sc_res.feasible or sc_res.selected_indices is None or sc_res.total_cost is None:
        uncovered = tuple(pairs[i] for i in sc_res.uncovered_elements)
        covered = tuple(p for i, p in enumerate(pairs) if i not in set(sc_res.uncovered_elements))
        reason = f"存在 {len(uncovered)} 组板卡配对无满足条件的线束覆盖"
        if filtered_for_s0:
            reason += f"（因启用防 S0 误插过滤剔除了线束 {filtered_for_s0}）"
        return FleetCoverResultV2(
            covered_pairs=covered,
            uncovered_pairs=uncovered,
            selected_harnesses=(),
            assignments=(),
            total_sku_count=0,
            total_cost=0,
            feasible=False,
            reason=reason,
        )

    selected_items = [eligible[idx] for idx in sc_res.selected_indices]
    selected_ids = tuple(item[0].harness_id for item in selected_items)
    fleet_s0 = tuple(
        sorted({entry for item in selected_items for entry in item[3]})
    )

    assignments: list[tuple[str, str, str]] = []
    for p_idx, (host_id, target_id) in enumerate(pairs):
        chosen_hid = next(item[0].harness_id for item in selected_items if p_idx in item[1])
        assignments.append((host_id, target_id, chosen_hid))

    return FleetCoverResultV2(
        covered_pairs=pairs,
        uncovered_pairs=(),
        selected_harnesses=selected_ids,
        assignments=tuple(assignments),
        total_sku_count=len(selected_ids),
        total_cost=sc_res.total_cost,
        s0_mismating_pairs=fleet_s0,
        feasible=True,
        reason=f"已用 {len(selected_ids)} 种线束 SKU 精确覆盖全部 {len(pairs)} 组板卡配对",
    )
