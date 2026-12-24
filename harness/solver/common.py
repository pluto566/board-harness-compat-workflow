"""Shared solver backend registry, lock computation, move/cycle builder, and solution helpers."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace
from typing import Protocol

from ..contracts import (
    ACTION_TIER_ADD_OR_PARK_WIRE,
    ACTION_TIER_REPIN_BOTH,
    ACTION_TIER_REPIN_SINGLE_END,
    ACTION_TIER_REUSE,
    ACTION_TIER_SELECT_STOCK,
    BoardConnectorV2,
    BoardPinV2,
    CandidateWiringV2,
    ConductorV2,
    ConnectorSpec,
    CostModel,
    DualCertificate,
    HarnessTopologyV2,
    MoveOperation,
    SolveResultV2,
    SolveSolutionV2,
    TargetSpec,
    TerminalRef,
    WorkOrderV2,
    WorkspaceEvidenceV2,
    signal_lock_hits,
)
from .assembly_check import (
    DEFAULT_MAX_Y_BRANCH_COMBOS,
    YBranchComboLimitExceeded,
    _assembly_findings_for_targets,
    _cavity_max_crimps_multi,
    _cavity_max_crimps_single,
)
from .net_eval import _pins_compatible_bool

# Shared by L1 (single-end Murty probe) and L2 (block flow) so their escalation
# decisions never drift apart when one tier sees a bulk redline.
BULK_REDLINE_FINDING_CODES = frozenset(
    {
        "DIFF_PAIR_TWISTED_MISMATCH",
        "CURRENT_CAPACITY_EXCEEDED",
        "RETURN_CAPACITY_EXCEEDED",
        "WIRE_RATING_UNKNOWN",
        "POWER_SOURCE_CURRENT_INSUFFICIENT",
        "POWER_SOURCE_CONTENTION",
        "PUSH_PULL_CONTENTION",
        "OVERVOLTAGE_INJECTION",
        "UNWIRED_SIGNAL_PIN",
        "UNWIRED_POWER_RAIL",
        "MISSING_COMMON_GROUND",
    }
)


class SolverBackend(Protocol):
    """Pluggable deterministic solver backend hook (default: stdlib_exact)."""

    name: str

    def solve(self, workspace: WorkspaceEvidenceV2, order: WorkOrderV2) -> SolveResultV2: ...


_BACKENDS: dict[str, SolverBackend] = {}


def register_backend(backend: SolverBackend) -> None:
    _BACKENDS[backend.name] = backend


def get_backend(name: str = "stdlib_exact") -> SolverBackend:
    if name not in _BACKENDS:
        raise ValueError(f"未注册的求解后端: {name!r}，可用: {sorted(_BACKENDS)}")
    return _BACKENDS[name]


def move_cost_for_conductor(cost_model: CostModel, conductor: ConductorV2, end_id: str) -> int:
    """Exact integer repinning cost for moving one terminal of `conductor` on `end_id`."""
    base = cost_model.weight_for_end(end_id)
    weight = conductor.repin_cost_weight
    if base == 0 or weight == 0:
        return 0
    if weight == 100:
        return base
    return max(1, (base * weight + 50) // 100)


def _pin_matches_signals(pin: BoardPinV2, signals: frozenset[str]) -> bool:
    if not signals:
        return False
    upper = {s.upper() for s in signals}
    return (
        pin.electrical.protocol.upper() in upper
        or (bool(pin.electrical.signal_name) and pin.electrical.signal_name.upper() in upper)
        or pin.electrical.bus_group.upper() in upper
    )


def _connector_cavities(conn: BoardConnectorV2, catalog: dict[str, ConnectorSpec]) -> tuple[str, ...]:
    spec = catalog.get(conn.part_number)
    if spec is not None and spec.cavities:
        base: tuple[str, ...] = spec._non_mech_cavity_ids  # type: ignore[attr-defined]
        base_set = set(base)
        extras = [pin.cavity_id for pin in conn.pins if pin.cavity_id not in base_set]
        if not extras:
            return base
        return base + tuple(dict.fromkeys(extras))
    return tuple(pin.cavity_id for pin in conn.pins)


def _compatible_across_targets(
    host_pin: BoardPinV2,
    target_conns: Sequence[BoardConnectorV2],
    target_cavity: str,
    conductor: ConductorV2,
    host_spec: ConnectorSpec | None,
    catalog: dict[str, ConnectorSpec],
) -> bool:
    """True iff `host_pin` mated to `target_cavity` on EVERY target board has 0 S0..S3 findings."""
    h_cspec = host_spec.cavity_by_id(host_pin.cavity_id) if host_spec is not None else None
    awg = conductor.awg
    if h_cspec is not None and (
        h_cspec.max_crimps < 1
        or (h_cspec.min_awg <= h_cspec.max_awg and not (h_cspec.min_awg <= awg <= h_cspec.max_awg))
    ):
        return False
    h_elec = host_pin.electrical
    h_nc = h_elec._proto_u == "NC" or h_elec._role_l == "nc"  # type: ignore[attr-defined]
    for t_conn in target_conns:
        tp = t_conn.pin_by_cavity(target_cavity)
        if tp is None:
            if not h_nc:
                return False
            continue
        t_spec = catalog.get(t_conn.part_number)
        t_cspec = t_spec.cavity_by_id(target_cavity) if t_spec is not None else None
        if not _pins_compatible_bool(host_pin, tp, awg=awg, h_cspec=None, t_cspec=t_cspec):
            return False
    return True


def _compute_end_locks(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    harness: HarnessTopologyV2,
    host_conn: BoardConnectorV2,
    target_conns: Sequence[BoardConnectorV2],
    end_id: str,
    *,
    is_host_end: bool,
    catalog: dict[str, ConnectorSpec],
) -> tuple[set[str], set[str]]:
    """Compute (locked_conductor_ids, forbidden_destination_cavities) on `end_id`."""
    locked_conds: set[str] = set()
    forbidden_dest: set[str] = set()

    occupant_on_end: dict[str, list[ConductorV2]] = defaultdict(list)
    host_cav_of: dict[str, str] = {}
    end_cav_of: dict[str, str] = {}
    for cond in harness.conductors:
        for term in cond.terminals:
            if term.parked:
                continue
            if term.end_id == end_id:
                occupant_on_end[term.cavity_id].append(cond)
                end_cav_of[cond.conductor_id] = term.cavity_id
            if term.end_id == order.host_end_id:
                host_cav_of[cond.conductor_id] = term.cavity_id

    for cav in order.physical_locks_for_end(end_id):
        forbidden_dest.add(cav)
        for cond in occupant_on_end.get(cav, ()):
            locked_conds.add(cond.conductor_id)

    for cav in order.empty_locks_for_end(end_id):
        forbidden_dest.add(cav)

    for lock in order.locks:
        if lock.kind != "signal":
            continue
        for cid in signal_lock_hits(workspace, order, harness, lock):
            locked_conds.add(cid)
            if cid in end_cav_of:
                forbidden_dest.add(end_cav_of[cid])

    if order.protected_signals:
        host_spec = catalog.get(host_conn.part_number)

        def _is_cond_correctly_wired(cond: ConductorV2) -> bool:
            hc = host_cav_of.get(cond.conductor_id)
            ec = end_cav_of.get(cond.conductor_id)
            if hc is None or ec is None:
                return False
            hp = host_conn.pin_by_cavity(hc)
            if hp is None:
                return False
            if is_host_end:
                t_terms = [t for t in cond.terminals if t.end_id != order.host_end_id and not t.parked]
                if not t_terms:
                    return False
                return all(
                    _compatible_across_targets(hp, target_conns, t.cavity_id, cond, host_spec, catalog)
                    for t in t_terms
                )
            return _compatible_across_targets(hp, target_conns, ec, cond, host_spec, catalog)

        for cond in harness.conductors:
            hc = host_cav_of.get(cond.conductor_id)
            ec = end_cav_of.get(cond.conductor_id)
            hp = host_conn.pin_by_cavity(hc) if hc is not None else None
            if hp is not None and _pin_matches_signals(hp, order.protected_signals):
                if not order.allow_fix_miswired_protected or _is_cond_correctly_wired(cond):
                    locked_conds.add(cond.conductor_id)
                    if ec is not None:
                        forbidden_dest.add(ec)

        check_conns = (host_conn,) if is_host_end else tuple(target_conns)
        for conn in check_conns:
            for pin in conn.pins:
                if not _pin_matches_signals(pin, order.protected_signals):
                    continue
                occ = occupant_on_end.get(pin.cavity_id, [])
                if not order.allow_fix_miswired_protected:
                    forbidden_dest.add(pin.cavity_id)
                    for cond in occ:
                        locked_conds.add(cond.conductor_id)
                elif occ and all(_is_cond_correctly_wired(c) for c in occ):
                    forbidden_dest.add(pin.cavity_id)
                    for cond in occ:
                        locked_conds.add(cond.conductor_id)

    return locked_conds, forbidden_dest


def build_moves_and_cycles(
    stock: HarnessTopologyV2,
    new_topology: HarnessTopologyV2,
    order: WorkOrderV2,
) -> tuple[tuple[MoveOperation, ...], int, int]:
    """Compute ordered MoveOperations, cycle_complexity and total_cost from stock -> new_topology."""
    old_map = stock._cond_index  # type: ignore[attr-defined]
    new_map = new_topology._cond_index  # type: ignore[attr-defined]

    raw_moves: list[tuple[str, str, str, str | None, str | None, int]] = []
    # Track displacement graphs per end: conductor -> (source, destination)
    per_end_disp: dict[str, dict[str, tuple[str, str | None]]] = defaultdict(dict)

    for cid in sorted(new_map):
        new_c = new_map[cid]
        if cid not in old_map:
            for t_idx, term in enumerate(new_c.terminals):
                term_cost = order.cost_model.add_wire_cost if t_idx == 0 else 0
                raw_moves.append((cid, term.end_id, "add", None, term.cavity_id, term_cost))
            continue
        old_c = old_map[cid]
        if old_c is new_c or old_c.terminals == new_c.terminals:
            continue
        old_by_end = {t.end_id: t for t in old_c.terminals}
        new_by_end = {t.end_id: t for t in new_c.terminals}
        for end_id in sorted(set(old_by_end) | set(new_by_end)):
            ot = old_by_end.get(end_id)
            nt = new_by_end.get(end_id)
            if ot is None and nt is not None:
                raw_moves.append((cid, end_id, "add", None, nt.cavity_id, order.cost_model.add_wire_cost))
            elif ot is not None and nt is None:
                raw_moves.append((cid, end_id, "remove", ot.cavity_id, None, order.cost_model.park_wire_cost))
            elif ot is not None and nt is not None:
                if nt.parked and not ot.parked:
                    raw_moves.append((cid, end_id, "park", ot.cavity_id, None, order.cost_model.park_wire_cost))
                elif ot.cavity_id != nt.cavity_id:
                    cost = move_cost_for_conductor(order.cost_model, old_c, end_id)
                    raw_moves.append((cid, end_id, "move", ot.cavity_id, nt.cavity_id, cost))
                    if not ot.parked and not nt.parked:
                        per_end_disp[end_id][cid] = (ot.cavity_id, nt.cavity_id)

    # Decompose displacement graphs per end into chains (execute first) and permutation cycles.
    cycle_notes: dict[tuple[str, str], str] = {}
    cycle_complexity = 0
    step_priority: dict[tuple[str, str], int] = {}

    # Consume edge-disjoint cycles by conductor ID, shortest return path first.
    # Multiple conductors at the same cavity must retain distinct edges.
    for end_id, disp in sorted(per_end_disp.items()):
        outgoing = defaultdict(list)
        for cid, (src, dst) in disp.items():
            outgoing[src].append((cid, dst))
        consumed = set()
        for cid, (src, dst) in disp.items():
            if cid in consumed:
                continue
            queue = [(dst, [cid])]
            seen = {dst}
            for cavity, path in queue:
                if cavity == src:
                    consumed.update(path)
                    cycle_complexity += 1
                    note = f"{len(path)}-cycle 互换（先退至暂存位再依次回插防错）"
                    for wire in path:
                        cycle_notes[wire, end_id] = note
                        step_priority[wire, end_id] = 1
                    break
                for wire, nxt in outgoing[cavity]:
                    if wire not in consumed and nxt not in seen:
                        seen.add(nxt)
                        queue.append((nxt, path + [wire]))

    raw_moves.sort(key=lambda item: (step_priority.get((item[0], item[1]), 0), item[1], item[0]))
    moves: list[MoveOperation] = []
    total_cost = 0
    for step_idx, (cid, end_id, action, frm, to, cost) in enumerate(raw_moves, 1):
        moves.append(MoveOperation(
            conductor_id=cid, end_id=end_id, action=action, from_cavity=frm, to_cavity=to,
            cost=cost, step_order=step_idx, note=cycle_notes.get((cid, end_id), ""),
        ))
        total_cost += cost

    return tuple(moves), cycle_complexity, total_cost


def _apply_single_end_assignment(
    stock: HarnessTopologyV2,
    end_id: str,
    cav_by_conductor: dict[str, str | None],
) -> HarnessTopologyV2:
    """Return a new HarnessTopologyV2 with `end_id` terminals updated per conductor."""
    new_conductors: list[ConductorV2] = []
    any_changed = False
    for cond in stock.conductors:
        cid = cond.conductor_id
        if cid not in cav_by_conductor:
            new_conductors.append(cond)
            continue
        target_cav = cav_by_conductor[cid]
        cond_changed = False
        new_terms: list[TerminalRef] = []
        for term in cond.terminals:
            if term.end_id != end_id:
                new_terms.append(term)
            elif target_cav is None:
                if term.parked:
                    new_terms.append(term)
                else:
                    cond_changed = True
                    new_terms.append(TerminalRef(term.end_id, term.cavity_id, term.connector_ref, term.crimp_part, True))
            elif not term.parked and term.cavity_id == target_cav:
                new_terms.append(term)
            else:
                cond_changed = True
                new_terms.append(TerminalRef(term.end_id, target_cav, term.connector_ref, term.crimp_part, False))
        if cond_changed:
            any_changed = True
            new_conductors.append(cond.with_terminals(tuple(new_terms)))
        else:
            new_conductors.append(cond)
    return stock.with_conductors(tuple(new_conductors)) if any_changed else stock


def _action_tier_for_solution(
    stock: HarnessTopologyV2,
    moves: tuple[MoveOperation, ...],
    *,
    is_primary_requested: bool,
) -> int:
    if any(m.action in ("add", "park", "remove") for m in moves):
        return ACTION_TIER_ADD_OR_PARK_WIRE
    if not moves:
        return ACTION_TIER_REUSE if is_primary_requested else ACTION_TIER_SELECT_STOCK
    moved_ends = {m.end_id for m in moves if m.action == "move"}
    return ACTION_TIER_REPIN_SINGLE_END if len(moved_ends) <= 1 else ACTION_TIER_REPIN_BOTH


def _check_move_limits(order: WorkOrderV2, moves: tuple[MoveOperation, ...]) -> bool:
    moved_count = sum(1 for m in moves if m.action == "move")
    if order.max_moved is not None and moved_count > order.max_moved:
        return False
    if order.max_moved_by_end:
        by_end: dict[str, int] = defaultdict(int)
        for m in moves:
            if m.action == "move":
                by_end[m.end_id] += 1
        for end_id, limit in order.max_moved_by_end:
            if by_end.get(end_id, 0) > limit:
                return False
    return True


def _make_solution(
    *,
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    new_topo: HarnessTopologyV2,
    moves: tuple[MoveOperation, ...],
    cycle_complexity: int,
    total_cost: int,
    required_targets: Sequence[TargetSpec],
    is_primary_requested: bool,
    rank: int = 1,
    dual_certificate: DualCertificate | None = None,
) -> SolveSolutionV2:
    moved_terminals = sum(1 for mv in moves if mv.action == "move")
    verdict = "REPIN" if (moved_terminals > 0 or any(mv.action != "move" for mv in moves)) else "PASS"
    tier = _action_tier_for_solution(stock, moves, is_primary_requested=is_primary_requested)
    if new_topo.conductors != stock.conductors or new_topo.ends != stock.ends:
        new_topo = HarnessTopologyV2(
            new_topo.harness_id, new_topo.ends, new_topo.conductors, new_topo.source,
            "unmeasured", new_topo.stock_qty, new_topo.unit_cost_cents, new_topo.schema,
        )
    cand = CandidateWiringV2(
        snapshot_id=workspace.snapshot_id, harness_id=stock.harness_id,
        topology=new_topo, moves=moves, source_order_id=order.order_id,
    )
    return SolveSolutionV2(
        rank=rank, harness_id=stock.harness_id, verdict=verdict, action_tier=tier,
        total_cost=total_cost, moved_terminals=moved_terminals, cycle_complexity=cycle_complexity,
        candidate=cand, moves=moves, dual_certificate=dual_certificate,
        compatible_boards=tuple(t.board_id for t in required_targets),
    )


__all__ = [
    "BULK_REDLINE_FINDING_CODES",
    "DEFAULT_MAX_Y_BRANCH_COMBOS",
    "SolverBackend",
    "YBranchComboLimitExceeded",
    "_action_tier_for_solution",
    "_apply_single_end_assignment",
    "_assembly_findings_for_targets",
    "_cavity_max_crimps_multi",
    "_cavity_max_crimps_single",
    "_check_move_limits",
    "_compatible_across_targets",
    "_compute_end_locks",
    "_connector_cavities",
    "_make_solution",
    "build_moves_and_cycles",
    "get_backend",
    "move_cost_for_conductor",
    "register_backend",
]
