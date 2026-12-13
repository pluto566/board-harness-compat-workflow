"""Bounded physical search after a failed per-end Y matching heuristic."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from math import prod

from ..contracts import BoardConnectorV2, HarnessTopologyV2, SolveSolutionV2, TargetSpec, WorkOrderV2, WorkspaceEvidenceV2
from .assembly_check import YBranchComboLimitExceeded
from .cavity_span import cavity_within_span, effective_cavity_span_limit
from .common import (
    _apply_single_end_assignment, _assembly_findings_for_targets, _cavity_max_crimps_multi, _check_move_limits,
    _compute_end_locks, _connector_cavities, _make_solution, build_moves_and_cycles,
)
from .mechanical import check_mechanical_mating


@dataclass(frozen=True)
class _Slot:
    end: str
    wire: str
    original: str
    choices: tuple[str | None, ...]


def _domains(workspace, order, stock, host, by_end):
    catalog = workspace.connector_catalog_map()
    targets = [conn for group in by_end.values() for conn in group]
    slots: list[_Slot] = []
    capacities: dict[tuple[str, str], int] = {}
    ends = stock.end_map()
    for end, conns in {order.host_end_id: [host], **by_end}.items():
        if end not in ends or any(check_mechanical_mating(ends[end], c, catalog) for c in conns):
            return None
        is_host = end == order.host_end_id
        locked, forbidden = _compute_end_locks(
            workspace, order, stock, host, targets if is_host else conns, end, is_host_end=is_host, catalog=catalog,
        )
        specs = [catalog.get(c.part_number) for c in conns]
        maps = [spec.cavity_map() if spec else {} for spec in specs]
        cavities = list(dict.fromkeys(cav for c in conns for cav in _connector_cavities(c, catalog)))
        for wire in stock.conductors:
            for term in wire.terminals_on_end(end):
                if term.parked:
                    continue
                orig = term.cavity_id
                options: list[str | None] = [] if orig in order.empty_locks_for_end(end) else [orig]
                if end in order.movable_ends and wire.conductor_id not in locked:
                    limit = effective_cavity_span_limit(wire, order)
                    options.extend(c for c in cavities if c != orig and c not in forbidden
                                   and cavity_within_span(orig, c, specs, cavities, limit))
                    if order.allow_park_wire:
                        options.append(None)
                for dest in options:
                    if dest is not None:
                        capacities[end, dest] = _cavity_max_crimps_multi(dest, maps)
                slots.append(_Slot(end, wire.conductor_id, orig, tuple(options)))
    return sorted(slots, key=lambda s: len(s.choices)), capacities


def search_y_witness(
    workspace: WorkspaceEvidenceV2, order: WorkOrderV2, stock: HarnessTopologyV2,
    host: BoardConnectorV2, required: Sequence[TargetSpec], *,
    is_primary: bool, budget: int, max_combos: int,
) -> tuple[list[SolveSolutionV2], bool]:
    """Visit legal end assignments, including host moves. Stop at first safe witness.

    Returns (solutions, exhausted). A cutoff is never an infeasibility proof.
    """
    by_end = defaultdict(list)
    for target in required:
        by_end[target.end_id].append(workspace.get_board(target.board_id).get_connector(target.connector_ref))
    count = prod(map(len, by_end.values()))
    if count > max_combos:
        raise YBranchComboLimitExceeded(count, max_combos)
    domains = _domains(workspace, order, stock, host, by_end)
    if domains is None:
        return [], False
    slots, capacities = domains
    taken = defaultdict(int)
    assigned = defaultdict(dict)
    nodes = 0
    solutions = []

    def _visit(i):
        nonlocal nodes
        nodes += 1
        if nodes > budget:
            return
        if i == len(slots):
            topology = stock
            for end, values in assigned.items():
                topology = _apply_single_end_assignment(topology, end, values)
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
        for dest in slot.choices:
            key = (slot.end, dest)
            if dest is not None and taken[key] >= capacities[key]:
                continue
            taken[key] += 1
            assigned[slot.end][slot.wire] = dest
            _visit(i + 1)
            taken[key] -= 1
            if solutions or nodes > budget:
                return

    _visit(0)
    return solutions, nodes > budget
