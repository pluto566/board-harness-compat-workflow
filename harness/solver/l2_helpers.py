"""Helper routines for L2 dual-end block decomposition, signal bounds, and crimp-aware assignment."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import replace

from ..contracts import (
    BoardConnectorV2,
    ConductorV2,
    HarnessTopologyV2,
    TerminalRef,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from .common import _compatible_across_targets, move_cost_for_conductor
from .electrical import _is_nc


def _apply_dual_end_assignment(
    stock: HarnessTopologyV2,
    host_end: str,
    target_end: str,
    host_connector_ref: str,
    target_connector_ref: str,
    wire_assignments: dict[str, tuple[str | None, str | None] | None],
    added_wires: list[tuple[str, str, int, int | None]],
) -> HarnessTopologyV2:
    """Build updated HarnessTopologyV2 for dual-end moves, parked wires and added wires."""
    new_conductors: list[ConductorV2] = []
    any_changed = bool(added_wires)
    for cond in stock.conductors:
        cid = cond.conductor_id
        if cid not in wire_assignments:
            new_conductors.append(cond)
            continue
        assigned = wire_assignments[cid]
        cond_changed = False
        new_terms: list[TerminalRef] = []
        for term in cond.terminals:
            eid = term.end_id
            if assigned is None:
                want_parked = eid == target_end
                if term.parked == want_parked:
                    new_terms.append(term)
                else:
                    cond_changed = True
                    new_terms.append(TerminalRef(eid, term.cavity_id, term.connector_ref, term.crimp_part, want_parked))
            elif eid == host_end:
                dst = assigned[0]
                if dst is None:
                    if term.parked:
                        new_terms.append(term)
                    else:
                        cond_changed = True
                        new_terms.append(TerminalRef(eid, term.cavity_id, term.connector_ref, term.crimp_part, True))
                elif not term.parked and term.cavity_id == dst:
                    new_terms.append(term)
                else:
                    cond_changed = True
                    new_terms.append(TerminalRef(eid, dst, term.connector_ref, term.crimp_part, False))
            elif eid == target_end:
                dst = assigned[1]
                if dst is None:
                    if term.parked:
                        new_terms.append(term)
                    else:
                        cond_changed = True
                        new_terms.append(TerminalRef(eid, term.cavity_id, term.connector_ref, term.crimp_part, True))
                elif not term.parked and term.cavity_id == dst:
                    new_terms.append(term)
                else:
                    cond_changed = True
                    new_terms.append(TerminalRef(eid, dst, term.connector_ref, term.crimp_part, False))
            else:
                new_terms.append(term)
        if cond_changed:
            any_changed = True
            new_conductors.append(cond.with_terminals(tuple(new_terms)))
        else:
            new_conductors.append(cond)

    if added_wires:
        existing_ids = {c.conductor_id for c in new_conductors}
        add_seq = 1
        default_len = stock.conductors[0].length_mm if stock.conductors else 200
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
                    length_mm=default_len,
                    repin_cost_weight=100,
                    signal_hint="added_wire",
                )
            )

    return stock.with_conductors(tuple(new_conductors)) if any_changed else stock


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
        comp_a_set = set(comp_a)
        comp_b_set = set(comp_b)
        a_order = [a for a in avail_a if a in comp_a_set]
        b_order = [b for b in avail_b if b in comp_b_set]
        if sum(len(adj_a[a]) for a in a_order) != len(a_order) * len(b_order):
            all_complete = False
        blocks.append((a_order, b_order))

    return blocks, all_complete


def _connector_non_nc_net_counts(conn: BoardConnectorV2) -> dict[str, int]:
    """Count non-NC pins per board-internal net_name on a connector."""
    counts: dict[str, int] = defaultdict(int)
    for pin in conn.pins:
        if not _is_nc(pin):
            counts[pin.net_name] += 1
    return counts


def _block_signal_lower_bound(
    host_conn: BoardConnectorV2,
    target_conns: Sequence[BoardConnectorV2],
    a_grp: Sequence[str],
    b_grp: Sequence[str],
    host_net_counts: Mapping[str, int],
    target_net_counts_list: Sequence[Mapping[str, int]],
) -> tuple[int, bool]:
    """Compute distinct-net signal lower bound for one block and flag board-internal multi-pin nets."""
    has_multi_pin_net = False
    for a in a_grp:
        hp = host_conn.pin_by_cavity(a)
        if hp is not None and not _is_nc(hp) and host_net_counts.get(hp.net_name, 0) > 1:
            has_multi_pin_net = True

    max_target_nets = 0
    for tc, tc_counts in zip(target_conns, target_net_counts_list):
        t_nets: set[str] = set()
        for b in b_grp:
            tp = tc.pin_by_cavity(b)
            if tp is not None and not _is_nc(tp):
                t_nets.add(tp.net_name)
                if tc_counts.get(tp.net_name, 0) > 1:
                    has_multi_pin_net = True
        if len(t_nets) > max_target_nets:
            max_target_nets = len(t_nets)

    return max_target_nets, has_multi_pin_net


def _reconstruct_l2_block_assignments(
    *,
    order: WorkOrderV2,
    host_end: str,
    target_end: str,
    move_a: bool,
    move_b: bool,
    locked_a: set[str],
    locked_b: set[str],
    forbidden_a: set[str],
    forbidden_b: set[str],
    add_forb_a: set[str],
    add_forb_b: set[str],
    orig_a: Mapping[str, str],
    orig_b: Mapping[str, str],
    max_crimps_a: Mapping[str, int],
    max_crimps_b: Mapping[str, int],
    a_grp: Sequence[str],
    b_grp: Sequence[str],
    assigned_conds: Sequence[ConductorV2],
    n_add: int,
    rep_cond: ConductorV2,
) -> tuple[dict[str, tuple[str, str]], list[tuple[str, str, int, int | None]]] | None:
    """Assign concrete (a_cav, b_cav) inside one L2 block respecting locks and max_crimps.

    Returns None when L2 cannot place all conductors legally inside the block (caller escalates to L3).
    """
    a_set, b_set = set(a_grp), set(b_grp)
    chosen_a: dict[str, str] = {}
    chosen_b: dict[str, str] = {}
    used_a: dict[str, int] = defaultdict(int)
    used_b: dict[str, int] = defaultdict(int)

    # Phase 1: Pin locked / fixed-end conductors to their original cavities first.
    for c in assigned_conds:
        cid = c.conductor_id
        a0, b0 = orig_a[cid], orig_b[cid]
        if (not move_a) or (cid in locked_a):
            if a0 not in a_set or used_a[a0] >= max_crimps_a.get(a0, 1):
                return None
            chosen_a[cid] = a0
            used_a[a0] += 1
        if (not move_b) or (cid in locked_b):
            if b0 not in b_set or used_b[b0] >= max_crimps_b.get(b0, 1):
                return None
            chosen_b[cid] = b0
            used_b[b0] += 1

    # Phase 2: Keep unlocked conductors already inside a_grp / b_grp at zero cost (heaviest move cost first).
    by_cost_a = sorted(
        assigned_conds,
        key=lambda c: (-move_cost_for_conductor(order.cost_model, c, host_end), c.conductor_id),
    )
    for c in by_cost_a:
        cid = c.conductor_id
        a0 = orig_a[cid]
        if cid not in chosen_a and a0 in a_set and used_a[a0] < max_crimps_a.get(a0, 1):
            chosen_a[cid] = a0
            used_a[a0] += 1

    by_cost_b = sorted(
        assigned_conds,
        key=lambda c: (-move_cost_for_conductor(order.cost_model, c, target_end), c.conductor_id),
    )
    for c in by_cost_b:
        cid = c.conductor_id
        b0 = orig_b[cid]
        if cid not in chosen_b and b0 in b_set and used_b[b0] < max_crimps_b.get(b0, 1):
            chosen_b[cid] = b0
            used_b[b0] += 1

    # Phase 3: Assign remaining unlocked conductors to free cavity slots respecting max_crimps and forbidden.
    free_a: list[str] = []
    for a in a_grp:
        if a not in forbidden_a:
            rem = max_crimps_a.get(a, 1) - used_a[a]
            if rem > 0:
                free_a.extend([a] * rem)

    free_b: list[str] = []
    for b in b_grp:
        if b not in forbidden_b:
            rem = max_crimps_b.get(b, 1) - used_b[b]
            if rem > 0:
                free_b.extend([b] * rem)

    block_assign: dict[str, tuple[str, str]] = {}
    for c in assigned_conds:
        cid = c.conductor_id
        if cid not in chosen_a:
            if (not move_a) or (cid in locked_a) or not free_a:
                return None
            cav_a = free_a.pop(0)
            chosen_a[cid] = cav_a
            used_a[cav_a] += 1
        if cid not in chosen_b:
            if (not move_b) or (cid in locked_b) or not free_b:
                return None
            cav_b = free_b.pop(0)
            chosen_b[cid] = cav_b
            used_b[cav_b] += 1
        block_assign[cid] = (chosen_a[cid], chosen_b[cid])

    # Phase 4: Assign added wires to remaining non-add-forbidden slots respecting max_crimps.
    added_here: list[tuple[str, str, int, int | None]] = []
    if n_add > 0:
        free_add_a: list[str] = []
        for a in a_grp:
            if a not in add_forb_a:
                rem = max_crimps_a.get(a, 1) - used_a[a]
                if rem > 0:
                    free_add_a.extend([a] * rem)
        free_add_b: list[str] = []
        for b in b_grp:
            if b not in add_forb_b:
                rem = max_crimps_b.get(b, 1) - used_b[b]
                if rem > 0:
                    free_add_b.extend([b] * rem)
        for _ in range(n_add):
            if not free_add_a or not free_add_b:
                return None
            added_here.append((free_add_a.pop(0), free_add_b.pop(0), rep_cond.awg, rep_cond.rated_current_ma))

    return block_assign, added_here
