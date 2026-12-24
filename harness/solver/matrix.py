"""L4 multi-version M x N compatibility/hazard matrix and exact minimum SKU fleet Set Cover."""

from __future__ import annotations

from collections import defaultdict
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
from .set_cover import exact_set_cover
from .joint_hazards import _joint_group_findings

FleetSlot = tuple[str, str, str, str, str, str]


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
                        after_h = res.after_hazards[0] if res.after_hazards else evaluate_board_pair_hazard(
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
                            host_connector_ref=host_connector_ref,
                            target_connector_ref=target_connector_ref,
                            target_end_id=target_end_id,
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
                            verdict=before_h.direct_verdict,
                            moved_terminals=0 if before_h.compatible else None,
                            total_cost=0 if before_h.compatible else None,
                            before_hazard=before_h,
                            after_hazard=before_h,
                            regression_risk=False,
                            host_connector_ref=host_connector_ref,
                            target_connector_ref=target_connector_ref,
                            target_end_id=target_end_id,
                        )
                    )
    return tuple(cells)


def _slot_pair_labels(slots: Sequence[FleetSlot]) -> tuple[tuple[str, str], ...]:
    """Return display `(host_label, target_label)` per slot without collapsing distinct connectors/ends."""
    pair_slots: dict[tuple[str, str], list[FleetSlot]] = defaultdict(list)
    for slot in slots:
        pair_slots[(slot[0], slot[2])].append(slot)
    labels: list[tuple[str, str]] = []
    for slot in slots:
        host_b, host_c, target_b, target_c, host_e, target_e = slot
        siblings = pair_slots[(host_b, target_b)]
        if len(siblings) == 1:
            labels.append((host_b, target_b))
        else:
            host_variants = {(s[1], s[4]) for s in siblings}
            h_lbl = f"{host_b}.{host_c}[{host_e}]" if len(host_variants) > 1 else host_b
            t_lbl = f"{target_b}.{target_c}[{target_e}]"
            labels.append((h_lbl, t_lbl))
    return tuple(labels)


def solve_fleet_cover(
    workspace: WorkspaceEvidenceV2,
    required_pairs: Sequence[tuple[str, str]],
    *,
    target_slots: Sequence[FleetSlot] | None = None,
    mandatory_slots: Sequence[FleetSlot] | None = None,
    candidate_harnesses: Sequence[str] | None = None,
    harness_costs: Mapping[str, int] | None = None,
    avoid_s0_mismating: bool = False,
    all_boards_for_mismating: Sequence[str] | None = None,
    host_connector_ref: str = "J1",
    target_connector_ref: str = "J1",
    host_end_id: str = "A",
    target_end_id: str = "B",
) -> FleetCoverResultV2:
    """Solve exact minimum-cost / minimum-SKU harness family cover over canonical target slots."""
    raw_slots: list[FleetSlot] = (
        list(target_slots)
        if target_slots is not None
        else [
            (h, host_connector_ref, t, target_connector_ref, host_end_id, target_end_id)
            for h, t in required_pairs
        ]
    )
    slots: tuple[FleetSlot, ...] = tuple(sorted(set(raw_slots)))
    if not slots:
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

    pair_labels = _slot_pair_labels(slots)
    mandatory_set: set[FleetSlot] = set(mandatory_slots) if mandatory_slots is not None else set(slots)
    groups_by_host: dict[tuple[str, str, str], list[int]] = defaultdict(list)
    for idx, slot in enumerate(slots):
        groups_by_host[(slot[0], slot[1], slot[4])].append(idx)

    if candidate_harnesses is None:
        harness_objs = list(workspace.inventory)
    else:
        harness_objs = [workspace.get_harness(hid) for hid in candidate_harnesses]

    all_hosts = tuple(sorted({s[0] for s in slots}))
    if all_boards_for_mismating is not None:
        mismate_targets = tuple(all_boards_for_mismating)
    else:
        host_set = set(all_hosts)
        mismate_targets = tuple(b.board_id for b in workspace.boards if b.board_id not in host_set)

    board_map = workspace.board_map()
    host_triples = tuple(sorted({(s[0], s[1], s[4]) for s in slots}))
    target_ce_pairs = tuple(sorted({(s[3], s[5]) for s in slots}))

    eligible: list[tuple[HarnessTopologyV2, list[int], int, list[tuple[str, str, str]]]] = []
    filtered_for_s0: list[str] = []
    joint_notes: list[str] = []

    for h_obj in harness_objs:
        indiv_ok: set[int] = set()
        h_haz_cache: dict[tuple[str, str, str, str, str, str], HazardAssessment] = {}
        for idx, (host_b, host_c, target_b, target_c, host_e, target_e) in enumerate(slots):
            hkey = (host_b, host_c, target_b, target_c, host_e, target_e)
            haz = h_haz_cache.get(hkey)
            if haz is None:
                haz = evaluate_board_pair_hazard(
                    workspace,
                    host_b,
                    target_b,
                    h_obj,
                    host_connector_ref=host_c,
                    target_connector_ref=target_c,
                    host_end_id=host_e,
                    target_end_id=target_e,
                    state="before",
                )
                h_haz_cache[hkey] = haz
            if haz.compatible:
                indiv_ok.add(idx)

        covered_set = set(indiv_ok)
        for (host_b, host_c, host_e), group_idxs in sorted(groups_by_host.items()):
            if len({slots[i][5] for i in group_idxs}) <= 1:
                continue
            req_idxs = [i for i in group_idxs if slots[i] in mandatory_set]
            if len({slots[i][5] for i in req_idxs}) > 1:
                if not all(i in indiv_ok for i in req_idxs):
                    covered_set.difference_update(group_idxs)
                    joint_notes.append(f"{h_obj.harness_id} 未同时满足全部必选分支")
                    continue
                req_end_targets = [(slots[i][2], slots[i][3], slots[i][5]) for i in req_idxs]
                req_joint = _joint_group_findings(
                    workspace, h_obj, host_b, host_c, host_e, req_end_targets, global_only=False,
                )
                if req_joint:
                    covered_set.difference_update(group_idxs)
                    joint_notes.append(f"{h_obj.harness_id} 触发多分支联立红线({req_joint[0].code})")
                    continue
            cov_group = [i for i in group_idxs if i in covered_set]
            if len({slots[i][5] for i in cov_group}) > 1:
                cov_end_targets = [(slots[i][2], slots[i][3], slots[i][5]) for i in cov_group]
                cov_joint = _joint_group_findings(
                    workspace, h_obj, host_b, host_c, host_e, cov_end_targets, global_only=False,
                )
                if cov_joint:
                    opt_cov = [i for i in cov_group if slots[i] not in mandatory_set]
                    covered_set.difference_update(opt_cov if opt_cov else cov_group)
                    joint_notes.append(f"{h_obj.harness_id} 触发多分支联立红线({cov_joint[0].code})")
        covered_indices = sorted(covered_set)

        # Evaluate physical cross-plugging S0 mismating hazards (only when mechanically pluggable!).
        h_ends = h_obj.end_map()
        s0_seen: set[tuple[str, str, str]] = set()
        for host_id, host_c, host_e in host_triples:
            if host_e not in h_ends or host_id not in board_map or host_c not in board_map[host_id].connector_map():
                continue
            for target_id in mismate_targets:
                if target_id not in board_map:
                    continue
                t_conns = board_map[target_id].connector_map()
                for target_c, target_e in target_ce_pairs:
                    if target_e not in h_ends or target_c not in t_conns:
                        continue
                    hkey = (host_id, host_c, target_id, target_c, host_e, target_e)
                    haz = h_haz_cache.get(hkey)
                    if haz is None:
                        haz = evaluate_board_pair_hazard(
                            workspace,
                            host_id,
                            target_id,
                            h_obj,
                            host_connector_ref=host_c,
                            target_connector_ref=target_c,
                            host_end_id=host_e,
                            target_end_id=target_e,
                            state="before",
                        )
                        h_haz_cache[hkey] = haz
                    pluggable = not any(f.severity == "S3" for f in haz.findings)
                    if pluggable and haz.max_severity == "S0":
                        s0_seen.add((h_obj.harness_id, host_id, target_id))
        s0_hazards = sorted(s0_seen)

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
    sc_res = exact_set_cover(len(slots), subsets_with_costs)

    if not sc_res.feasible or sc_res.selected_indices is None or sc_res.total_cost is None:
        uncovered_set = set(sc_res.uncovered_elements)
        uncovered = tuple(pair_labels[i] for i in sc_res.uncovered_elements)
        covered = tuple(pair_labels[i] for i in range(len(slots)) if i not in uncovered_set)
        uncovered_slots = tuple(slots[i] for i in sc_res.uncovered_elements)
        covered_slots = tuple(slots[i] for i in range(len(slots)) if i not in uncovered_set)
        reason = f"存在 {len(uncovered)} 组板卡配对无满足条件的线束覆盖"
        if joint_notes:
            reason += f"（{'；'.join(dict.fromkeys(joint_notes))}）"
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
            covered_slots=covered_slots,
            uncovered_slots=uncovered_slots,
            slot_assignments=(),
        )

    selected_items = [eligible[idx] for idx in sc_res.selected_indices]
    selected_ids = tuple(item[0].harness_id for item in selected_items)
    fleet_s0 = tuple(
        sorted({entry for item in selected_items for entry in item[3]})
    )

    assignments: list[tuple[str, str, str]] = []
    slot_assignments: list[tuple[str, str, str, str, str, str, str]] = []
    for p_idx, slot in enumerate(slots):
        chosen_hid = next(item[0].harness_id for item in selected_items if p_idx in item[1])
        h_lbl, t_lbl = pair_labels[p_idx]
        assignments.append((h_lbl, t_lbl, chosen_hid))
        slot_assignments.append((*slot, chosen_hid))

    return FleetCoverResultV2(
        covered_pairs=pair_labels,
        uncovered_pairs=(),
        selected_harnesses=selected_ids,
        assignments=tuple(assignments),
        total_sku_count=len(selected_ids),
        total_cost=sc_res.total_cost,
        s0_mismating_pairs=fleet_s0,
        feasible=True,
        reason=f"已用 {len(selected_ids)} 种线束 SKU 精确覆盖全部 {len(slots)} 组板卡配对",
        covered_slots=slots,
        uncovered_slots=(),
        slot_assignments=tuple(slot_assignments),
    )
