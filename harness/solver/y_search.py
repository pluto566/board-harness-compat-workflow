"""Bounded physical search after a failed per-end Y matching heuristic."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from math import prod

from ..contracts import (
    BoardConnectorV2,
    ConductorV2,
    ConnectorSpec,
    HarnessTopologyV2,
    SolveSolutionV2,
    TargetSpec,
    TerminalRef,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from .assembly_check import YBranchComboLimitExceeded
from .cavity_span import cavity_within_span, effective_cavity_span_limit
from .common import (
    _assembly_findings_for_targets,
    _cavity_max_crimps_multi,
    _check_move_limits,
    _compute_end_locks,
    _connector_cavities,
    _make_solution,
    build_moves_and_cycles,
)
from .mechanical import check_mechanical_mating
from .net_eval import _pins_compatible_bool, _pins_monotonic_conflict
from .protocols import _is_nc, _norm_protocol, _norm_role


@dataclass(frozen=True)
class _Slot:
    end: str
    wire: str
    original: str
    choices: tuple[str | None, ...]


def _cav_mech_fits(awg: int, cavity: str, specs: Sequence[ConnectorSpec | None]) -> bool:
    for spec in specs:
        if spec is None or not spec.cavities:
            continue
        cs = spec.cavity_by_id(cavity)
        if cs is None or cs.max_crimps < 1:
            return False
        if cs.min_awg <= cs.max_awg and not (cs.min_awg <= awg <= cs.max_awg):
            return False
    return True


def _apply_multi_end_assignment(
    stock: HarnessTopologyV2,
    assigned: dict[tuple[str, str], str | None],
) -> HarnessTopologyV2:
    """Apply (wire_id, end_id) -> dest_cav_or_None in a single pass without dataclasses.replace."""
    new_conds: list[ConductorV2] = []
    any_changed = False
    for cond in stock.conductors:
        cid = cond.conductor_id
        cond_changed = False
        new_terms: list[TerminalRef] = []
        for term in cond.terminals:
            key = (cid, term.end_id)
            if key not in assigned:
                new_terms.append(term)
                continue
            dst = assigned[key]
            if dst is None:
                if term.parked:
                    new_terms.append(term)
                else:
                    cond_changed = True
                    new_terms.append(TerminalRef(term.end_id, term.cavity_id, term.connector_ref, term.crimp_part, True))
            elif not term.parked and term.cavity_id == dst:
                new_terms.append(term)
            else:
                cond_changed = True
                new_terms.append(TerminalRef(term.end_id, dst, term.connector_ref, term.crimp_part, False))
        if cond_changed:
            any_changed = True
            new_conds.append(cond.with_terminals(tuple(new_terms)))
        else:
            new_conds.append(cond)
    return stock.with_conductors(tuple(new_conds)) if any_changed else stock


def _domains(workspace, order, stock, host, by_end):
    catalog = workspace.connector_catalog_map()
    targets = [conn for group in by_end.values() for conn in group]
    slots: list[_Slot] = []
    capacities: dict[tuple[str, str], int] = {}
    ends = stock.end_map()
    host_end = order.host_end_id
    for end, conns in {host_end: [host], **by_end}.items():
        if end not in ends or any(check_mechanical_mating(ends[end], c, catalog) for c in conns):
            return None
        is_host = end == host_end
        locked, forbidden = _compute_end_locks(
            workspace, order, stock, host, targets if is_host else conns, end, is_host_end=is_host, catalog=catalog,
        )
        specs = [catalog.get(c.part_number) for c in conns]
        maps = [spec.cavity_map() if spec else {} for spec in specs]
        cavities = list(dict.fromkeys(cav for c in conns for cav in _connector_cavities(c, catalog)))
        empty_locks = order.empty_locks_for_end(end)
        end_movable = end in order.movable_ends
        for wire in stock.conductors:
            awg = wire.awg
            for term in wire.terminals:
                if term.end_id != end or term.parked:
                    continue
                orig = term.cavity_id
                options: list[str | None] = []
                if orig not in empty_locks and _cav_mech_fits(awg, orig, specs):
                    options.append(orig)
                if end_movable and wire.conductor_id not in locked:
                    limit = effective_cavity_span_limit(wire, order)
                    for c in cavities:
                        if (
                            c != orig
                            and c not in forbidden
                            and c not in empty_locks
                            and (limit is None or cavity_within_span(orig, c, specs, cavities, limit))
                            and _cav_mech_fits(awg, c, specs)
                        ):
                            options.append(c)
                    if order.allow_park_wire:
                        options.append(None)
                if not options:
                    return None
                for dest in options:
                    if dest is not None:
                        capacities[end, dest] = _cavity_max_crimps_multi(dest, maps)
                slots.append(_Slot(end, wire.conductor_id, orig, tuple(options)))
    # Order by MRV; tie-break host end first so pairwise electrical pruning fires immediately on branch ends.
    return sorted(slots, key=lambda s: (len(s.choices), 0 if s.end == host_end else 1, s.wire, s.end)), capacities


def search_y_witness(
    workspace: WorkspaceEvidenceV2, order: WorkOrderV2, stock: HarnessTopologyV2,
    host: BoardConnectorV2, required: Sequence[TargetSpec], *,
    is_primary: bool, budget: int, max_combos: int,
) -> tuple[list[SolveSolutionV2], bool]:
    """Visit legal end assignments, including host moves. Stop at first safe witness.

    Returns (solutions, exhausted). A cutoff is never an infeasibility proof.
    """
    by_end: dict[str, list[BoardConnectorV2]] = defaultdict(list)
    for target in required:
        by_end[target.end_id].append(workspace.get_board(target.board_id).get_connector(target.connector_ref))
    count = prod(map(len, by_end.values()))
    if count > max_combos:
        raise YBranchComboLimitExceeded(count, max_combos)
    domains = _domains(workspace, order, stock, host, by_end)
    if domains is None:
        return [], False
    slots, capacities = domains
    host_end = order.host_end_id
    num_slots = len(slots)

    # Precompute strictly monotonic pairwise electrical conflicts between host and each branch end.
    bad_pair: dict[str, set[tuple[str, str]]] = {}
    host_cav_pins = {p.cavity_id: p for p in host.pins}
    for b_end, conns in by_end.items():
        bp: set[tuple[str, str]] = set()
        for hc, hp in host_cav_pins.items():
            for tc in conns:
                for tp in tc.pins:
                    if _pins_monotonic_conflict(hp, tp):
                        bp.add((hc, tp.cavity_id))
        bad_pair[b_end] = bp

    # Precompute required target nets bitmask per (branch_end, cavity_id).
    req_bit: dict[tuple[str, int, str], int] = {}
    cav_req_mask: dict[tuple[str, str], int] = defaultdict(int)
    for b_end, conns in by_end.items():
        for tc_idx, tc in enumerate(conns):
            for tp in tc.pins:
                if _is_nc(tp):
                    continue
                proto = _norm_protocol(tp)
                if proto in ("GND", "SHIELD"):
                    continue
                if proto == "PWR" and _norm_role(tp) != "sink" and not any(
                    _pins_compatible_bool(hp, tp) for hp in host.pins
                ):
                    continue
                rk = (b_end, tc_idx, tp.net_name)
                bit = req_bit.get(rk)
                if bit is None:
                    bit = 1 << len(req_bit)
                    req_bit[rk] = bit
                cav_req_mask[(b_end, tp.cavity_id)] |= bit
    all_req_mask = (1 << len(req_bit)) - 1

    # Suffix mask of required nets still reachable by remaining slots (conservative when host isn't parked).
    rem_req_mask = [0] * (num_slots + 1)
    for idx in range(num_slots - 1, -1, -1):
        sl = slots[idx]
        rm = rem_req_mask[idx + 1]
        if sl.end != host_end:
            for ch in sl.choices:
                if ch is not None:
                    rm |= cav_req_mask.get((sl.end, ch), 0)
        rem_req_mask[idx] = rm

    wire_branch_ends: dict[str, tuple[str, ...]] = defaultdict(tuple)
    tmp_wbe: dict[str, list[str]] = defaultdict(list)
    for sl in slots:
        if sl.end != host_end:
            tmp_wbe[sl.wire].append(sl.end)
    for w, bl in tmp_wbe.items():
        wire_branch_ends[w] = tuple(bl)

    max_moved = order.max_moved
    max_by_end = dict(order.max_moved_by_end)

    taken: dict[tuple[str, str], int] = defaultdict(int)
    assigned: dict[tuple[str, str], str | None] = {}
    end_moves: dict[str, int] = defaultdict(int)
    nodes = 0
    solutions: list[SolveSolutionV2] = []

    def _visit(i: int, cur_moves: int, cov_mask: int) -> None:
        nonlocal nodes
        nodes += 1
        if nodes > budget:
            return
        if (cov_mask | rem_req_mask[i]) != all_req_mask:
            return
        if i == num_slots:
            topology = _apply_multi_end_assignment(stock, assigned)
            moves, cycles, cost = build_moves_and_cycles(stock, topology, order)
            if not _check_move_limits(order, moves):
                return
            if _assembly_findings_for_targets(workspace, order, topology, required, max_y_branch_combos=max_combos):
                return
            solutions.append(_make_solution(
                workspace=workspace, order=order, stock=stock, new_topo=topology, moves=moves,
                cycle_complexity=cycles, total_cost=cost, required_targets=required, is_primary_requested=is_primary,
            ))
            return

        slot = slots[i]
        end = slot.end
        wire = slot.wire
        orig = slot.original
        is_host = end == host_end
        lim_end = max_by_end.get(end)
        cur_end_m = end_moves[end]
        bp_end = None if is_host else bad_pair[end]

        for dest in slot.choices:
            dm = 1 if (dest is not None and dest != orig) else 0
            if dm:
                if max_moved is not None and cur_moves + 1 > max_moved:
                    continue
                if lim_end is not None and cur_end_m + 1 > lim_end:
                    continue
            if dest is not None:
                key = (end, dest)
                if taken[key] >= capacities[key]:
                    continue
                if is_host:
                    conflict = False
                    for b_end in wire_branch_ends.get(wire, ()):
                        bc = assigned.get((wire, b_end))
                        if bc is not None and (dest, bc) in bad_pair[b_end]:
                            conflict = True
                            break
                    if conflict:
                        continue
                else:
                    hc = assigned.get((wire, host_end))
                    if hc is not None and bp_end is not None and (hc, dest) in bp_end:
                        continue
                taken[key] += 1
            else:
                key = None

            assigned[(wire, end)] = dest
            if dm:
                end_moves[end] = cur_end_m + 1
            new_cov = cov_mask
            if not is_host and dest is not None:
                new_cov |= cav_req_mask.get((end, dest), 0)
            _visit(i + 1, cur_moves + dm, new_cov)
            del assigned[(wire, end)]
            if dm:
                end_moves[end] = cur_end_m
            if key is not None:
                taken[key] -= 1
            if solutions or nodes > budget:
                return

    _visit(0, 0, 0)
    return solutions, nodes > budget
