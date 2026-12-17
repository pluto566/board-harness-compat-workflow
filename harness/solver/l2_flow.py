"""L2 dual-end repinning, add-wire, and parallel power sharing solver via exact MCMF."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence

from ..contracts import (
    BoardConnectorV2,
    ConductorV2,
    HarnessTopologyV2,
    SolveSolutionV2,
    TargetSpec,
    TerminalRef,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from .common import (
    _assembly_findings_for_targets,
    _cavity_max_crimps_multi,
    _cavity_max_crimps_single,
    _check_move_limits,
    _compute_end_locks,
    _connector_cavities,
    _make_solution,
    build_moves_and_cycles,
    move_cost_for_conductor,
)
from .electrical import _is_nc, _norm_protocol, _norm_role, check_cavity_mechanical
from .escalation import BULK_REDLINE_FINDING_CODES
from .flow import min_cost_max_flow
from .l2_helpers import (
    _apply_dual_end_assignment,
    _block_signal_lower_bound,
    _connector_non_nc_net_counts,
    _decompose_compat_blocks,
    _reconstruct_l2_block_assignments,
)

_L2_ESCALATE_FINDING_CODES = BULK_REDLINE_FINDING_CODES


def _solve_l2_dual_or_flow(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    host_conn: BoardConnectorV2,
    target_conns: Sequence[BoardConnectorV2],
    required_targets: Sequence[TargetSpec],
    target_end: str,
    *,
    is_primary_requested: bool,
) -> tuple[list[SolveSolutionV2], bool]:
    """Solve dual-end (A+B) repinning, add-wire, and parallel-power lower-bound via MCMF.

    Returns (solutions, needs_l3_escalation).
    """
    catalog = workspace.connector_catalog_map()
    host_end = order.host_end_id
    move_a = host_end in order.movable_ends
    move_b = target_end in order.movable_ends
    # L2 can leave a spare in place only if the final assembly still fits.
    # Forced evacuation requires a one-sided assignment, which L3 can represent.
    spares = [c.terminals[0] for c in stock.conductors if c.is_floating and not c.terminals[0].parked]
    if any(t.cavity_id in order.empty_locks_for_end(t.end_id) for t in spares):
        return [], True

    locked_a, forbidden_a = _compute_end_locks(
        workspace, order, stock, host_conn, target_conns, host_end, is_host_end=True, catalog=catalog
    )
    locked_b, forbidden_b = _compute_end_locks(
        workspace, order, stock, host_conn, target_conns, target_end, is_host_end=False, catalog=catalog
    )

    conductors = [
        c for c in stock.conductors
        if any(t.end_id == host_end and not t.parked for t in c.terminals)
        and any(t.end_id == target_end and not t.parked for t in c.terminals)
    ]
    if not conductors and not order.allow_add_wire:
        return [], False
    if order.max_cavity_span is not None or any(c.max_cavity_span is not None for c in conductors):
        return [], True

    orig_a: dict[str, str] = {}
    orig_b: dict[str, str] = {}
    occ_count_a: dict[str, int] = defaultdict(int)
    occ_count_b: dict[str, int] = defaultdict(int)
    for c in conductors:
        ca = next(t.cavity_id for t in c.terminals if t.end_id == host_end and not t.parked)
        cb = next(t.cavity_id for t in c.terminals if t.end_id == target_end and not t.parked)
        orig_a[c.conductor_id] = ca
        orig_b[c.conductor_id] = cb
        occ_count_a[ca] += 1
        occ_count_b[cb] += 1

    empty_a = order.empty_locks_for_end(host_end)
    empty_b = order.empty_locks_for_end(target_end)
    # Occupied empty-locked cavities stay forbidden: the sitting wire must move out
    # (or park) rather than be grandfathered in by its current occupancy.
    all_a = [c for c in _connector_cavities(host_conn, catalog) if c not in empty_a]
    cav_sets_b = [_connector_cavities(tc, catalog) for tc in target_conns]
    common_b = set(cav_sets_b[0])
    for cs in cav_sets_b[1:]:
        common_b &= set(cs)
    all_b = [c for c in cav_sets_b[0] if c in common_b and c not in empty_b]

    if len({c.awg for c in conductors}) > 1 or len({c.rated_current_ma for c in conductors}) > 1:
        return [], True

    host_spec = catalog.get(host_conn.part_number)
    host_cav_specs = host_spec.cavity_map() if host_spec is not None else {}
    target_cav_specs_list = [
        (catalog[tc.part_number].cavity_map() if tc.part_number in catalog else {})
        for tc in target_conns
    ]
    max_crimps_a = {a: _cavity_max_crimps_single(a, host_cav_specs) for a in set(all_a) | set(occ_count_a)}
    max_crimps_b = {b: _cavity_max_crimps_multi(b, target_cav_specs_list) for b in set(all_b) | set(occ_count_b)}

    # If stock itself already overflows a cavity's max_crimps, escalate to L3 for exact min-cost evacuation.
    if not order.allow_add_wire and (
        any(cnt > max_crimps_a.get(a, 1) for a, cnt in occ_count_a.items())
        or any(cnt > max_crimps_b.get(b, 1) for b, cnt in occ_count_b.items())
    ):
        return [], True

    if not all_a or not all_b:
        return [], False
    rep_cond = conductors[0] if conductors else ConductorV2(
        conductor_id="REP",
        terminals=(TerminalRef(host_end, all_a[0]), TerminalRef(target_end, all_b[0])),
        awg=22,
        rated_current_ma=None,
    )
    blocks, all_complete = _decompose_compat_blocks(workspace, host_conn, target_conns, all_a, all_b, rep_cond)
    if not all_complete:
        return [], True

    default_wire_ma = rep_cond.rated_current_ma
    active_sig_domains: set[str] = set()
    for a_grp, _ in blocks:
        hp0 = host_conn.pin_by_cavity(a_grp[0])
        if hp0 is not None and _norm_protocol(hp0) not in ("GND", "SHIELD", "NC"):
            active_sig_domains.add(hp0.electrical.isolation_domain)

    host_net_counts = _connector_non_nc_net_counts(host_conn)
    target_net_counts_list = [_connector_non_nc_net_counts(tc) for tc in target_conns]

    block_caps: list[int] = []
    block_lbs: list[int] = []
    any_same_net_multi_pin = False
    phys_a = order.physical_locks_for_end(host_end)
    phys_b = order.physical_locks_for_end(target_end)
    add_forb_a = empty_a | phys_a
    add_forb_b = empty_b | phys_b
    eff_forb_a = add_forb_a if order.allow_add_wire else forbidden_a
    eff_forb_b = add_forb_b if order.allow_add_wire else forbidden_b

    for a_grp, b_grp in blocks:
        cap_a_g = sum(
            min(occ_count_a.get(a, 0), max_crimps_a.get(a, 1)) if a in eff_forb_a else max_crimps_a.get(a, 1)
            for a in a_grp
        )
        cap_b_g = sum(
            min(occ_count_b.get(b, 0), max_crimps_b.get(b, 1)) if b in eff_forb_b else max_crimps_b.get(b, 1)
            for b in b_grp
        )
        cap_g = min(cap_a_g, cap_b_g)
        hp0 = host_conn.pin_by_cavity(a_grp[0])
        if hp0 is None or _is_nc(hp0):
            lb_g = 0
        elif _norm_protocol(hp0) in ("PWR", "GND"):
            is_return = _norm_protocol(hp0) == "GND"
            dom = hp0.electrical.isolation_domain
            max_sink_ma = 0
            for tc in target_conns:
                s_ma = sum(
                    tp.electrical.current_ma or 0
                    for tp in tc.pins
                    if _norm_protocol(tp) == "PWR" and _norm_role(tp) == "sink"
                    and (tp.electrical.isolation_domain == dom if is_return else tp.cavity_id in b_grp)
                )
                if s_ma > max_sink_ma:
                    max_sink_ma = s_ma
            if max_sink_ma > 0:
                if default_wire_ma is None:
                    return [], True
                a_rates = {host_cav_specs[a].rated_current_ma for a in a_grp if a in host_cav_specs}
                b_rates = {tmap[b].rated_current_ma for tmap in target_cav_specs_list for b in b_grp if b in tmap}
                if None in a_rates or None in b_rates or len(a_rates) > 1 or len(b_rates) > 1:
                    return [], True
                per_wire_ma = min((default_wire_ma, *a_rates, *b_rates))
                lb_g = math.ceil(max_sink_ma / max(1, per_wire_ma))
            else:
                lb_g = int(not is_return or dom in active_sig_domains)
        elif _norm_protocol(hp0) == "SHIELD":
            lb_g = 0
        else:
            lb_g, multi_pin_here = _block_signal_lower_bound(
                host_conn, target_conns, a_grp, b_grp, host_net_counts, target_net_counts_list
            )
            if multi_pin_here:
                any_same_net_multi_pin = True

        if lb_g > cap_g:
            return [], any_same_net_multi_pin
        block_caps.append(cap_g)
        block_lbs.append(lb_g)

    # Lexicographic min_moves weights: each moved end costs BIG, so one extra terminal
    # move dominates every possible weighted cost, including optional added wires.
    big = 0
    if order.cost_model.objective == "min_moves":
        park_enabled = order.allow_park_wire and move_b
        big = 1 + sum(
            max(
                move_cost_for_conductor(order.cost_model, cond, host_end)
                + move_cost_for_conductor(order.cost_model, cond, target_end),
                order.cost_model.park_wire_cost if park_enabled else 0,
            )
            for cond in conductors
        )
        if order.allow_add_wire:
            big += sum(block_caps) * order.cost_model.add_wire_cost

    # Build Min-Cost Max-Flow network.
    num_w = len(conductors)
    num_g = len(blocks)
    src = 0
    w_off = 1
    add_node = w_off + num_w
    g_off = add_node + (1 if order.allow_add_wire else 0)
    park_node = g_off + num_g
    snk = park_node + (1 if order.allow_park_wire else 0)
    num_nodes = snk + 1

    flow_edges: list[tuple[int, int, int, int]] = []
    flow_lbs: list[int] = []
    w_to_g_idx: dict[tuple[int, int], int] = {}
    w_to_park_idx: dict[int, int] = {}
    add_to_g_idx: dict[int, int] = {}

    for i in range(num_w):
        flow_edges.append((src, w_off + i, 1, 0))
        flow_lbs.append(1)

    if order.allow_add_wire:
        max_add = sum(block_caps)
        if max_add > 0:
            flow_edges.append((src, add_node, max_add, 0))
            flow_lbs.append(0)
            flow_edges.append((add_node, snk, max_add, 0))
            flow_lbs.append(0)
            for g in range(num_g):
                add_to_g_idx[g] = len(flow_edges)
                flow_edges.append((add_node, g_off + g, block_caps[g], order.cost_model.add_wire_cost))
                flow_lbs.append(0)

    a_grp_sets = [set(a_grp) for a_grp, _ in blocks]
    b_grp_sets = [set(b_grp) for _, b_grp in blocks]
    grp_has_free_a = [
        any(a not in forbidden_a and max_crimps_a.get(a, 1) > 0 for a in a_grp)
        for a_grp, _ in blocks
    ]
    grp_has_free_b = [
        any(b not in forbidden_b and max_crimps_b.get(b, 1) > 0 for b in b_grp)
        for _, b_grp in blocks
    ]
    # All conductors in L2 share identical AWG, so block mechanical compatibility is uniform across conductors.
    grp_mech_ok = [
        not any(a in host_cav_specs and check_cavity_mechanical(rep_cond, host_cav_specs[a]) for a in a_grp)
        and not any(
            b in tmap and check_cavity_mechanical(rep_cond, tmap[b])
            for tmap in target_cav_specs_list
            for b in b_grp
        )
        for a_grp, b_grp in blocks
    ]

    for i, cond in enumerate(conductors):
        a0 = orig_a[cond.conductor_id]
        b0 = orig_b[cond.conductor_id]
        lock_a_w = (not move_a) or (cond.conductor_id in locked_a)
        lock_b_w = (not move_b) or (cond.conductor_id in locked_b)
        cost_a = move_cost_for_conductor(order.cost_model, cond, host_end)
        cost_b = move_cost_for_conductor(order.cost_model, cond, target_end)

        for g in range(num_g):
            if not grp_mech_ok[g]:
                continue
            in_a = a0 in a_grp_sets[g]
            in_b = b0 in b_grp_sets[g]
            if (lock_a_w and not in_a) or (lock_b_w and not in_b):
                continue
            if not in_a and not grp_has_free_a[g]:
                continue
            if not in_b and not grp_has_free_b[g]:
                continue
            edge_cost = (0 if in_a else big + cost_a) + (0 if in_b else big + cost_b)
            w_to_g_idx[(i, g)] = len(flow_edges)
            flow_edges.append((w_off + i, g_off + g, 1, edge_cost))
            flow_lbs.append(0)

        if order.allow_park_wire and not lock_b_w and a0 not in empty_a:
            w_to_park_idx[i] = len(flow_edges)
            flow_edges.append((w_off + i, park_node, 1, big + order.cost_model.park_wire_cost))
            flow_lbs.append(0)

    for g in range(num_g):
        flow_edges.append((g_off + g, snk, block_caps[g], 0))
        flow_lbs.append(block_lbs[g])

    if order.allow_park_wire:
        flow_edges.append((park_node, snk, num_w, 0))
        flow_lbs.append(0)

    fres = min_cost_max_flow(num_nodes, flow_edges, src, snk, lower_bounds=flow_lbs)
    if not fres.feasible:
        return [], any_same_net_multi_pin

    wires_in_g: dict[int, list[ConductorV2]] = defaultdict(list)
    wire_assign: dict[str, tuple[str, str] | None] = {}
    for i, cond in enumerate(conductors):
        if i in w_to_park_idx and fres.edge_flows[w_to_park_idx[i]] > 0:
            wire_assign[cond.conductor_id] = None
            continue
        for g in range(num_g):
            eidx = w_to_g_idx.get((i, g))
            if eidx is not None and fres.edge_flows[eidx] > 0:
                wires_in_g[g].append(cond)
                break

    added_wires: list[tuple[str, str, int, int | None]] = []
    for g, (a_grp, b_grp) in enumerate(blocks):
        assigned_conds = wires_in_g.get(g, [])
        n_add = fres.edge_flows[add_to_g_idx[g]] if g in add_to_g_idx else 0
        if not assigned_conds and n_add == 0:
            continue
        reconstructed = _reconstruct_l2_block_assignments(
            order=order,
            host_end=host_end,
            target_end=target_end,
            move_a=move_a,
            move_b=move_b,
            locked_a=locked_a,
            locked_b=locked_b,
            forbidden_a=forbidden_a,
            forbidden_b=forbidden_b,
            add_forb_a=add_forb_a,
            add_forb_b=add_forb_b,
            orig_a=orig_a,
            orig_b=orig_b,
            max_crimps_a=max_crimps_a,
            max_crimps_b=max_crimps_b,
            a_grp=a_grp,
            b_grp=b_grp,
            assigned_conds=assigned_conds,
            n_add=n_add,
            rep_cond=rep_cond,
        )
        if reconstructed is None:
            return [], True
        block_assign, added_here = reconstructed
        wire_assign.update(block_assign)
        added_wires.extend(added_here)

    target_conn_ref = required_targets[0].connector_ref
    new_topo = _apply_dual_end_assignment(
        stock, host_end, target_end, order.host_connector_ref, target_conn_ref, wire_assign, added_wires
    )
    moves, cyc, total_cost = build_moves_and_cycles(stock, new_topo, order)
    if not _check_move_limits(order, moves):
        return [], True
    asm_findings = _assembly_findings_for_targets(workspace, order, new_topo, required_targets)
    if asm_findings:
        if spares or any_same_net_multi_pin or any(f.code in _L2_ESCALATE_FINDING_CODES for f in asm_findings):
            return [], True
        return [], False

    sol = _make_solution(
        workspace=workspace,
        order=order,
        stock=stock,
        new_topo=new_topo,
        moves=moves,
        cycle_complexity=cyc,
        total_cost=total_cost,
        required_targets=required_targets,
        is_primary_requested=is_primary_requested,
    )
    return [sol], False


__all__ = [
    "_apply_dual_end_assignment",
    "_decompose_compat_blocks",
    "_solve_l2_dual_or_flow",
]
