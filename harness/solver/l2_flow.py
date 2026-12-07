"""L2 dual-end repinning, add-wire, and parallel power sharing solver via exact MCMF."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace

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
    _check_move_limits,
    _compatible_across_targets,
    _compute_end_locks,
    _connector_cavities,
    _make_solution,
    build_moves_and_cycles,
    move_cost_for_conductor,
)
from .electrical import _is_nc, _norm_protocol, _norm_role, check_cavity_mechanical
from .flow import min_cost_max_flow


def _apply_dual_end_assignment(
    stock: HarnessTopologyV2,
    host_end: str,
    target_end: str,
    host_connector_ref: str,
    target_connector_ref: str,
    wire_assignments: dict[str, tuple[str, str] | None],
    added_wires: list[tuple[str, str, int, int]],
) -> HarnessTopologyV2:
    """Build updated HarnessTopologyV2 for dual-end moves, parked wires and added wires."""
    new_conductors: list[ConductorV2] = []
    for cond in stock.conductors:
        if cond.conductor_id not in wire_assignments:
            new_conductors.append(cond)
            continue
        assigned = wire_assignments[cond.conductor_id]
        new_terms: list[TerminalRef] = []
        for term in cond.terminals:
            if assigned is None:
                new_terms.append(replace(term, parked=(term.end_id == target_end)))
            elif term.end_id == host_end:
                new_terms.append(replace(term, cavity_id=assigned[0], parked=False))
            elif term.end_id == target_end:
                new_terms.append(replace(term, cavity_id=assigned[1], parked=False))
            else:
                new_terms.append(term)
        new_conductors.append(replace(cond, terminals=tuple(new_terms)))

    existing_ids = {c.conductor_id for c in new_conductors}
    add_seq = 1
    for a_cav, b_cav, awg, rated_ma in added_wires:
        cid = f"{stock.harness_id}-ADD{add_seq}"
        while cid in existing_ids:
            add_seq += 1
            cid = f"{stock.harness_id}-ADD{add_seq}"
        existing_ids.add(cid)
        add_seq += 1
        new_conductors.append(
            ConductorV2(
                conductor_id=cid,
                terminals=(
                    TerminalRef(end_id=host_end, cavity_id=a_cav, connector_ref=host_connector_ref),
                    TerminalRef(end_id=target_end, cavity_id=b_cav, connector_ref=target_connector_ref),
                ),
                awg=awg,
                rated_current_ma=rated_ma,
                length_mm=stock.conductors[0].length_mm if stock.conductors else 200,
                repin_cost_weight=100,
                signal_hint="added_wire",
            )
        )

    return replace(stock, conductors=tuple(new_conductors))


def _decompose_compat_blocks(
    workspace: WorkspaceEvidenceV2,
    host_conn: BoardConnectorV2,
    target_conns: Sequence[BoardConnectorV2],
    avail_a: Sequence[str],
    avail_b: Sequence[str],
    rep_conductor: ConductorV2,
) -> tuple[list[tuple[list[str], list[str]]], bool]:
    """Decompose compatible (a_cav, b_cav) pairs into connected components.

    Returns (blocks, all_complete_bipartite).
    """
    catalog = workspace.connector_catalog_map()
    host_spec = catalog.get(host_conn.part_number)
    compat_pairs: set[tuple[str, str]] = set()
    adj_a: dict[str, set[str]] = defaultdict(set)
    adj_b: dict[str, set[str]] = defaultdict(set)

    for a in avail_a:
        hp = host_conn.pin_by_cavity(a)
        if hp is None:
            continue
        for b in avail_b:
            if _compatible_across_targets(hp, target_conns, b, rep_conductor, host_spec, catalog):
                compat_pairs.add((a, b))
                adj_a[a].add(b)
                adj_b[b].add(a)

    seen_a: set[str] = set()
    seen_b: set[str] = set()
    blocks: list[tuple[list[str], list[str]]] = []
    all_complete = True

    for a0 in avail_a:
        if a0 in seen_a or a0 not in adj_a:
            continue
        comp_a: list[str] = []
        comp_b: list[str] = []
        stack: list[tuple[str, str]] = [("A", a0)]
        seen_a.add(a0)
        while stack:
            side, node = stack.pop()
            if side == "A":
                comp_a.append(node)
                for nb in sorted(adj_a[node]):
                    if nb not in seen_b:
                        seen_b.add(nb)
                        stack.append(("B", nb))
            else:
                comp_b.append(node)
                for na in sorted(adj_b[node]):
                    if na not in seen_a:
                        seen_a.add(na)
                        stack.append(("A", na))
        # Preserve connector cavity ordering deterministically.
        a_order = [a for a in avail_a if a in set(comp_a)]
        b_order = [b for b in avail_b if b in set(comp_b)]
        if sum(1 for a in a_order for b in b_order if (a, b) in compat_pairs) != len(a_order) * len(b_order):
            all_complete = False
        blocks.append((a_order, b_order))

    return blocks, all_complete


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

    locked_a, forbidden_a = _compute_end_locks(
        order, stock, host_conn, target_conns, host_end, is_host_end=True, catalog=catalog
    )
    locked_b, forbidden_b = _compute_end_locks(
        order, stock, host_conn, target_conns, target_end, is_host_end=False, catalog=catalog
    )

    conductors = [
        c for c in stock.conductors
        if any(t.end_id == host_end and not t.parked for t in c.terminals)
        and any(t.end_id == target_end and not t.parked for t in c.terminals)
    ]
    if not conductors and not order.allow_add_wire:
        return [], False

    orig_a: dict[str, str] = {}
    orig_b: dict[str, str] = {}
    for c in conductors:
        orig_a[c.conductor_id] = next(t.cavity_id for t in c.terminals if t.end_id == host_end and not t.parked)
        orig_b[c.conductor_id] = next(t.cavity_id for t in c.terminals if t.end_id == target_end and not t.parked)

    empty_a = order.empty_locks_for_end(host_end)
    empty_b = order.empty_locks_for_end(target_end)
    all_a = [c for c in _connector_cavities(host_conn, catalog) if c not in empty_a or c in set(orig_a.values())]
    cav_sets_b = [_connector_cavities(tc, catalog) for tc in target_conns]
    common_b = set(cav_sets_b[0])
    for cs in cav_sets_b[1:]:
        common_b &= set(cs)
    all_b = [c for c in cav_sets_b[0] if c in common_b and (c not in empty_b or c in set(orig_b.values()))]

    if len({c.awg for c in conductors}) > 1 or len({c.rated_current_ma for c in conductors}) > 1:
        return [], True

    rep_cond = conductors[0] if conductors else ConductorV2(
        conductor_id="REP",
        terminals=(TerminalRef(host_end, all_a[0]), TerminalRef(target_end, all_b[0])),
        awg=22,
        rated_current_ma=3000,
    )
    blocks, all_complete = _decompose_compat_blocks(workspace, host_conn, target_conns, all_a, all_b, rep_cond)
    if not all_complete:
        return [], True

    # Compute per-block capacity & lower-bound (including parallel power current sharing!).
    host_spec = catalog.get(host_conn.part_number)
    host_cav_specs = host_spec.cavity_map() if host_spec is not None else {}
    target_cav_specs_list = [
        (catalog[tc.part_number].cavity_map() if tc.part_number in catalog else {})
        for tc in target_conns
    ]
    default_wire_ma = rep_cond.rated_current_ma
    active_sig_domains: set[str] = set()
    for a_grp, _ in blocks:
        hp0 = host_conn.pin_by_cavity(a_grp[0])
        if hp0 is not None and _norm_protocol(hp0) not in ("PWR", "GND", "SHIELD", "NC"):
            active_sig_domains.add(hp0.electrical.isolation_domain)

    block_caps: list[int] = []
    block_lbs: list[int] = []
    phys_a = order.physical_locks_for_end(host_end)
    phys_b = order.physical_locks_for_end(target_end)
    add_forb_a = empty_a | phys_a
    add_forb_b = empty_b | phys_b
    occ_a = set(orig_a.values())
    occ_b = set(orig_b.values())
    eff_forb_a = add_forb_a if order.allow_add_wire else forbidden_a
    eff_forb_b = add_forb_b if order.allow_add_wire else forbidden_b

    for a_grp, b_grp in blocks:
        usable_a = [a for a in a_grp if a in occ_a or a not in eff_forb_a]
        usable_b = [b for b in b_grp if b in occ_b or b not in eff_forb_b]
        cap_g = min(len(usable_a), len(usable_b))
        hp0 = host_conn.pin_by_cavity(a_grp[0])
        if hp0 is None or _is_nc(hp0):
            lb_g = 0
        elif _norm_protocol(hp0) == "PWR":
            max_sink_ma = 0
            for tc in target_conns:
                s_ma = sum(
                    tp.electrical.current_ma or 0
                    for tp in tc.pins
                    if tp.cavity_id in set(b_grp) and _norm_role(tp) == "sink"
                )
                if s_ma > max_sink_ma:
                    max_sink_ma = s_ma
            if max_sink_ma > 0:
                a_rates = {host_cav_specs[a].rated_current_ma for a in a_grp if a in host_cav_specs}
                b_rates = {tmap[b].rated_current_ma for tmap in target_cav_specs_list for b in b_grp if b in tmap}
                if len(a_rates) > 1 or len(b_rates) > 1:
                    return [], True
                per_wire_ma = min((default_wire_ma, *a_rates, *b_rates))
                lb_g = math.ceil(max_sink_ma / max(1, per_wire_ma))
            else:
                lb_g = 1
        elif _norm_protocol(hp0) == "GND":
            lb_g = 1 if hp0.electrical.isolation_domain in active_sig_domains else 0
        elif _norm_protocol(hp0) == "SHIELD":
            lb_g = 0
        else:
            lb_g = min(len(a_grp), len(b_grp))

        if lb_g > cap_g:
            return [], False
        block_caps.append(cap_g)
        block_lbs.append(lb_g)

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
            # Zero-cost bypass so MCMF only creates the exact minimum number of added wires.
            flow_edges.append((add_node, snk, max_add, 0))
            flow_lbs.append(0)
            for g in range(num_g):
                add_to_g_idx[g] = len(flow_edges)
                flow_edges.append((add_node, g_off + g, block_caps[g], order.cost_model.add_wire_cost))
                flow_lbs.append(0)

    for i, cond in enumerate(conductors):
        a0 = orig_a[cond.conductor_id]
        b0 = orig_b[cond.conductor_id]
        lock_a_w = (not move_a) or (cond.conductor_id in locked_a)
        lock_b_w = (not move_b) or (cond.conductor_id in locked_b)
        cost_a = move_cost_for_conductor(order.cost_model, cond, host_end)
        cost_b = move_cost_for_conductor(order.cost_model, cond, target_end)

        for g, (a_grp, b_grp) in enumerate(blocks):
            in_a = a0 in set(a_grp)
            in_b = b0 in set(b_grp)
            if (lock_a_w and not in_a) or (lock_b_w and not in_b):
                continue
            if not in_a and not any(a not in forbidden_a for a in a_grp):
                continue
            if not in_b and not any(b not in forbidden_b for b in b_grp):
                continue
            if any(a in host_cav_specs and check_cavity_mechanical(cond, host_cav_specs[a]) for a in a_grp):
                continue
            if any(b in tmap and check_cavity_mechanical(cond, tmap[b]) for tmap in target_cav_specs_list for b in b_grp):
                continue
            edge_cost = (0 if in_a else cost_a) + (0 if in_b else cost_b)
            w_to_g_idx[(i, g)] = len(flow_edges)
            flow_edges.append((w_off + i, g_off + g, 1, edge_cost))
            flow_lbs.append(0)

        if order.allow_park_wire and not lock_b_w:
            w_to_park_idx[i] = len(flow_edges)
            flow_edges.append((w_off + i, park_node, 1, order.cost_model.park_wire_cost))
            flow_lbs.append(0)

    for g in range(num_g):
        flow_edges.append((g_off + g, snk, block_caps[g], 0))
        flow_lbs.append(block_lbs[g])

    if order.allow_park_wire:
        flow_edges.append((park_node, snk, num_w, 0))
        flow_lbs.append(0)

    fres = min_cost_max_flow(num_nodes, flow_edges, src, snk, lower_bounds=flow_lbs)
    if not fres.feasible:
        return [], False

    # Reconstruct exact concrete (a_cav, b_cav) inside each equivalence block.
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

    added_wires: list[tuple[str, str, int, int]] = []
    for g, (a_grp, b_grp) in enumerate(blocks):
        assigned_conds = wires_in_g.get(g, [])
        n_add = fres.edge_flows[add_to_g_idx[g]] if g in add_to_g_idx else 0
        if not assigned_conds and n_add == 0:
            continue

        a_set, b_set = set(a_grp), set(b_grp)
        chosen_a: dict[str, str] = {}
        chosen_b: dict[str, str] = {}
        used_a: set[str] = set()
        used_b: set[str] = set()

        # First keep all conductors already sitting inside a_grp / b_grp at zero cost!
        for c in assigned_conds:
            a0, b0 = orig_a[c.conductor_id], orig_b[c.conductor_id]
            if a0 in a_set and a0 not in used_a:
                chosen_a[c.conductor_id] = a0
                used_a.add(a0)
            if b0 in b_set and b0 not in used_b:
                chosen_b[c.conductor_id] = b0
                used_b.add(b0)

        free_a = [a for a in a_grp if a not in used_a and a not in forbidden_a]
        free_b = [b for b in b_grp if b not in used_b and b not in forbidden_b]

        for c in assigned_conds:
            if c.conductor_id not in chosen_a:
                if not free_a:
                    return [], True
                chosen_a[c.conductor_id] = free_a.pop(0)
            if c.conductor_id not in chosen_b:
                if not free_b:
                    return [], True
                chosen_b[c.conductor_id] = free_b.pop(0)
            wire_assign[c.conductor_id] = (chosen_a[c.conductor_id], chosen_b[c.conductor_id])

        used_a.update(chosen_a.values())
        used_b.update(chosen_b.values())
        free_add_a = [a for a in a_grp if a not in used_a and a not in add_forb_a]
        free_add_b = [b for b in b_grp if b not in used_b and b not in add_forb_b]
        for _ in range(n_add):
            if not free_add_a or not free_add_b:
                return [], True
            added_wires.append((free_add_a.pop(0), free_add_b.pop(0), rep_cond.awg, rep_cond.rated_current_ma))

    target_conn_ref = required_targets[0].connector_ref
    new_topo = _apply_dual_end_assignment(
        stock, host_end, target_end, order.host_connector_ref, target_conn_ref, wire_assign, added_wires
    )
    moves, cyc, total_cost = build_moves_and_cycles(stock, new_topo, order)
    if not _check_move_limits(order, moves):
        return [], True
    asm_findings = _assembly_findings_for_targets(workspace, order, new_topo, required_targets)
    if asm_findings:
        if any(f.code in ("DIFF_PAIR_TWISTED_MISMATCH", "CURRENT_CAPACITY_EXCEEDED") for f in asm_findings):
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
